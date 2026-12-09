"""已停 verification_command 的受权 effect owner：recover_verification LC、RootGate、归档写与状态恢复。

范围：只做 effect lifecycle——25 键 authorize/consume 归约、当前 Root authority/SourceUse/
grant/controller 证明、当前 archive producer 绑定、exclusive 结果文件写、唯一 stage_state
failed→done 与 work_fact unknown 退历史；历史证据/预期 v2/v1/v2 loader/readback 全部由只读
owner ``verification_capture`` 提供，本模块显式依赖它并兼容导出原公开 API。不重跑执行、
不写 Store 源/原件、不新 claim/pin/attempt/Popen、不当 R 业务接受。来源：Root intake
captured-verification-recovery-intake-20261206 与其 cohesive readonly-owner scope。
"""
import copy
import hashlib
from pathlib import Path

from agent_coop import project_execution_contracts as contracts
from agent_coop import verification_capture as capture
from agent_coop.authority_guard import ConfigError
from agent_coop.store import canonical_digest

OPERATION = contracts.VERIFICATION_RECOVERY_OPERATION
RESULT_SCHEMA = capture.RESULT_SCHEMA
AXIS = 'work_dispatch'
CONSUME_KEY = 'project-execution:recover-verification:consume:'
CAPTURE_CONTRACT_SCHEMA = capture.CAPTURE_CONTRACT_SCHEMA
_FRAME_KEYS = ('schema', 'axis', 'work_ref', 'source', 'parent_work_ref',
               'evidence_refs')


def apply_receipt(store, state, next_revision, request, controller_check):
    """project_execution 轴 recover_verification 的唯一归约；返回 None 或抛错。"""
    normalized = contracts.validate_execution_request(request)
    observation = normalized['observation']
    if observation['operation'] != OPERATION:
        raise ConfigError('type_invalid')
    if state.get('paused'):
        from agent_coop.store import PausedError
        raise PausedError('paused; verification recovery withheld')
    if observation['action'] == 'authorize':
        _authorize(store, state, normalized, observation, controller_check)
    else:
        _consume(store, state, next_revision, normalized, observation,
                 controller_check)
    return None


def _authorize(store, state, request, observation, controller_check):
    _verify_chain(store, state, request, observation)
    _check_no_conflict(state, request['work_ref'])
    _guard_authorize(state, request['work_ref'], observation)
    _verify_gate(store, state, request, observation, controller_check)


def _consume(store, state, next_revision, request, observation, controller_check):
    from agent_coop import project_execution_read as reader, stage_state
    authorize_row = reader.signed_envelope(
        reader.by_digest(state, observation['previous_recovery_digest']))
    authorize_request = capture.reconstruct(authorize_row)
    authorize_obs = authorize_request['observation']
    if (authorize_obs['operation'] != OPERATION
            or authorize_obs['action'] != 'authorize'
            or observation['action'] != 'consume'
            or observation['previous_recovery_digest'] != authorize_row['record_digest']):
        raise ConfigError('verification_consume_mismatch')
    capture.verify_inherited(authorize_obs, observation)
    if observation['verification_result_ref'] is None:
        raise ConfigError('verification_result_missing')
    for key in _FRAME_KEYS:
        if request.get(key) != authorize_request.get(key):
            raise ConfigError('verification_consume_frame')
    key = CONSUME_KEY + authorize_row['record_digest']
    if request['idempotency_key'] != key or request['receipt_id'] != key:
        raise ConfigError('verification_consume_key')
    for row in _rows(state):
        other = _document(row).get('observation') or {}
        if (other.get('operation') == OPERATION and other.get('action') == 'consume'
                and other.get('previous_recovery_digest') == authorize_row['record_digest']):
            raise ConfigError('verification_already_consumed')
    evidence, fact = _verify_chain(store, state, request, observation)
    _check_no_conflict(state, request['work_ref'])
    _verify_gate(store, state, request, observation, controller_check)
    expected = capture.expected_result(
        evidence, authorize_row['record_digest'], observation)
    _verify_result_file(expected, observation)
    _retire_process(state, request['work_ref'], fact, next_revision, observation)
    stage_state.transition(
        state, request['work_ref'][len('step:'):], 'recover_verification')


def _verify_chain(store, state, request, observation):
    from agent_coop import lifecycle_axes
    from agent_coop import project_delivery_recovery as delivery
    from agent_coop import project_execution
    evidence = capture.verify_original_evidence(store, state, observation)
    if evidence['spec']['work_ref'] != request['work_ref']:
        raise ConfigError('verification_work_spec_mismatch')
    group = lifecycle_axes.review_group(state, request['work_ref'])
    if request['parent_work_ref'] != (group['parent'] if group else None):
        raise ConfigError('verification_parent_mismatch')
    fact = delivery._verify_failed_process(state, request, observation)
    delivery._verify_context(store, state, observation)
    project_execution.require_current_mode(store, state, request['work_ref'])
    return evidence, fact


def _current_archive_binding():
    from agent_coop import resource_policy
    return resource_policy.controller_binding(materialize_result)


def _verify_gate(store, state, request, observation, controller_check):
    """当前 effect 门：历史授权结构 + 当次 revision/controller + 当次归档函数绑定。"""
    from agent_coop import resource_policy, work_dispatch
    from agent_coop.paths import canonical_absolute
    if not callable(controller_check):
        raise ConfigError('trusted_controller_required')
    retained = capture.verify_retained_authorization(
        store, request, observation)
    authority, grant = retained['authority'], retained['grant']
    if grant['expected_revision'] != state['revision']:
        raise ConfigError('verification_grant_revision')
    if resource_policy.controller_binding(controller_check) != authority['controller_binding']:
        raise ConfigError('controller_binding_drift')
    if _current_archive_binding() != observation['archive_producer_binding']:
        raise ConfigError('verification_archive_producer_mismatch')
    subject = {
        'axis': AXIS, 'root': canonical_absolute(store.root),
        'project_id': authority['project_id'],
        'binding_digest': authority['binding_digest'], 'operation': OPERATION,
        'revision': grant['expected_revision'],
        'config_digest': state['config_digest'],
        'request_digest': canonical_digest(request),
        'origin_authority_ref': authority['origin_authority_ref'],
        'authority_ref': observation['authority_ref'],
        'source_use_ref': observation['source_use_ref'],
        'grant_ref': observation['grant_ref'],
        'request_preimage': copy.deepcopy(request)}
    subject['request_preimage']['observation'].pop('grant_ref', None)
    work_dispatch._verify_proof(
        controller_check(AXIS, subject), subject, authority,
        observation['source_use_ref'], observation['grant_ref'])


def _result_ref(path):
    from agent_coop.paths import canonical_absolute
    absolute = canonical_absolute(Path(path))
    return {'path': absolute,
            'sha256': hashlib.sha256(Path(absolute).read_bytes()).hexdigest()}


def _verify_result_file(expected, observation):
    from agent_coop import project_execution_read as reader
    from agent_coop.paths import canonical_absolute
    try:
        actual = _result_ref(observation['result_path'])
    except OSError as error:
        raise ConfigError('verification_result_missing') from error
    wanted = contracts._ref(observation['verification_result_ref'])
    if (canonical_absolute(wanted['path']) != actual['path']
            or wanted['sha256'] != actual['sha256']):
        raise ConfigError('verification_result_missing')
    existing = reader.read_json_ref(actual)
    if canonical_digest(existing) != canonical_digest(expected):
        raise ConfigError('verification_result_mismatch')


def materialize_result(store, authorization_record_digest, *, expected_revision):
    """已签 authorize + 历史授权/原证据 + 当次归档函数绑定后独占写既定结果；不写 Store/Popen。"""
    from agent_coop import project_execution_read as reader
    from agent_coop.paths import write_json
    state = store.read()
    if isinstance(expected_revision, bool) or type(expected_revision) is not int:
        raise ConfigError('type_invalid')
    if state.get('revision') != expected_revision:
        raise ConfigError('revision_conflict')
    row = reader.signed_envelope(reader.by_digest(
        state, authorization_record_digest))
    request = capture.reconstruct(row)
    observation = request['observation']
    if observation['operation'] != OPERATION or observation['action'] != 'authorize':
        raise ConfigError('verification_authorize_unproven')
    retained = capture.verify_retained_authorization(
        store, request, observation)
    if retained['grant']['expected_revision'] != row['store_revision'] - 1:
        raise ConfigError('verification_grant_revision')
    if _current_archive_binding() != observation['archive_producer_binding']:
        raise ConfigError('verification_archive_producer_mismatch')
    evidence = capture.verify_original_evidence(store, state, observation)
    expected = capture.expected_result(evidence, row['record_digest'], observation)
    path = Path(observation['result_path'])
    try:
        write_json(path, expected, exclusive=True)
        decision = 'materialized'
    except FileExistsError:
        existing = reader.read_json_ref(_result_ref(path))
        if canonical_digest(existing) != canonical_digest(expected):
            raise ConfigError('verification_result_conflict')
        decision = 'idempotent'
    return {'decision': decision,
            'verification_result_ref': _result_ref(path)}


def _subject(observation):
    return (observation.get('work_spec_ref'), observation.get('attempt_id'),
            observation.get('failed_revision'),
            observation.get('unknown_record_digest'),
            observation.get('permit_record_digest'))


def _guard_authorize(state, work_ref, observation):
    subject = _subject(observation)
    for row in _rows(state):
        document = _document(row)
        other = document.get('observation') or {}
        if (document.get('work_ref') == work_ref
                and other.get('operation') == OPERATION
                and other.get('action') == 'authorize'
                and _subject(other) == subject):
            raise ConfigError('verification_duplicate_authorize')


def _check_no_conflict(state, work_ref):
    from agent_coop import project_delivery_recovery as delivery
    delivery._check_no_conflict(state, work_ref)


def _retire_process(state, work_ref, fact, next_revision, observation):
    from agent_coop import work_fact
    refs = copy.deepcopy(list(fact.get('evidence_refs') or []))
    for ref in (observation['grant_ref'], observation['capture_ref'],
                observation['verification_result_ref']):
        if ref not in refs:
            refs.append(copy.deepcopy(ref))
    work_fact.apply_fact(state, {
        'work_ref': work_ref, 'semantic_key': 'process',
        'disposition': 'withdrawn', 'owner': fact.get('owner') or 'unknown',
        'evidence_refs': refs}, terminal_revision=next_revision)


def _rows(state):
    rows = (state.get('data') or {}).get('lifecycle_receipts') or []
    if not isinstance(rows, list):
        raise ConfigError('verification_receipt_unproven')
    return rows


def _document(row):
    from agent_coop import project_execution_read as reader
    return reader.document(row)


def read_verification_evidence(store, refs, policy, terminal):
    """兼容导出：可信 loader 唯一实现在只读 owner。"""
    return capture.read_verification_evidence(store, refs, policy, terminal)


def readback_current(store, *, policy_ref, verification_refs,
                     acceptance_record_digest):
    """兼容导出：readback 唯一只读实现在只读 owner。"""
    return capture.readback_current(
        store, policy_ref=policy_ref, verification_refs=verification_refs,
        acceptance_record_digest=acceptance_record_digest)


__all__ = ['OPERATION', 'RESULT_SCHEMA', 'AXIS', 'CONSUME_KEY',
           'CAPTURE_CONTRACT_SCHEMA', 'apply_receipt', 'materialize_result',
           'read_verification_evidence', 'readback_current']
