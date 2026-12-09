"""retry_verification 的唯一 effect owner：authorize/consume、当前 Root 门与失败步重开。

范围：27 键闭集已由 project_execution_contracts 校验。原失败 V、已停释放、唯一 unknown、
A144、严格 policy successor 与新 spec/新身份只调用 verification_retry_read，本模块不扫证据。
本模块证明当前 Root authority、SourceUse、grant 完整 preimage 与当前 CAS，并在 consume
把原 unknown fact 退历史、把原 failed 步经 stage_state ``retry_verification`` 改为 pending。
不写 done/PASS，不新 reserve/pin/permit/进程，不改旧证据，不绑定旧 archive producer。
"""
import copy

from agent_coop import project_execution_contracts as contracts
from agent_coop import verification_retry_read as read
from agent_coop.authority_guard import ConfigError
from agent_coop.store import canonical_digest

OPERATION = contracts.RETRY_VERIFICATION_OPERATION
AXIS = 'work_dispatch'
CONSUME_KEY = 'project-execution:retry-verification:consume:'
_FRAME_KEYS = ('schema', 'axis', 'work_ref', 'source', 'parent_work_ref',
               'evidence_refs')
_INHERIT_SKIP = frozenset({'action', 'previous_recovery_digest', 'grant_ref'})
_TRACE_REFS = ('authority_ref', 'source_use_ref', 'grant_ref', 'goal_ref',
               'repair_ref')


def apply_receipt(store, state, next_revision, request, controller_check):
    """project_execution 轴 retry_verification 的唯一归约；返回 None 或抛错。"""
    normalized = contracts.validate_execution_request(request)
    observation = normalized['observation']
    if observation['operation'] != OPERATION:
        raise ConfigError('type_invalid')
    if state.get('paused'):
        from agent_coop.store import PausedError
        raise PausedError('paused; verification retry withheld')
    if observation['action'] == 'authorize':
        _authorize(store, state, normalized, observation, controller_check)
    else:
        _consume(store, state, next_revision, normalized, observation,
                 controller_check)
    return None


def _authorize(store, state, request, observation, controller_check):
    _verified_fact(store, state, request, observation)
    _reject_consumed_subject(state, request['work_ref'], observation)
    _guard_authorize(state, request['work_ref'], observation)
    _verify_gate(store, state, request, observation, controller_check)


def _consume(store, state, next_revision, request, observation, controller_check):
    authorize_row, authorize_request = _linked_authorize(state, observation)
    _same_frame(request, authorize_request, authorize_row)
    _reject_duplicate_consume(state, authorize_row['record_digest'])
    fact = _verified_fact(store, state, request, observation)
    _verify_gate(store, state, request, observation, controller_check)
    _retire_unknown(state, request['work_ref'], fact, next_revision, observation)
    _reopen(state, request['work_ref'])


def _verified_fact(store, state, request, observation):
    """只读复核一次；effect 只核对返回的 work_ref 并接着做当前模式/冲突门。"""
    from agent_coop import project_delivery_recovery as delivery
    from agent_coop import project_execution
    verified = read.verify_subject(store, state, request, observation)
    if verified['work_spec']['work_ref'] != request['work_ref']:
        raise ConfigError('verification_work_spec_mismatch')
    delivery._check_no_conflict(state, request['work_ref'])
    project_execution.require_current_mode(store, state, request['work_ref'])
    return verified['fact']


def _linked_authorize(state, observation):
    from agent_coop import project_execution_read as reader
    located = reader.by_digest(state, observation['previous_recovery_digest'])
    if not located:
        raise ConfigError('verification_consume_mismatch')
    authorize_row = reader.signed_envelope(located)
    authorize_request = _authorize_request(authorize_row)
    authorize_obs = authorize_request['observation']
    if (authorize_obs.get('operation') != OPERATION
            or authorize_obs.get('action') != 'authorize'
            or observation['action'] != 'consume'
            or observation['previous_recovery_digest'] != authorize_row['record_digest']):
        raise ConfigError('verification_consume_mismatch')
    if observation['grant_ref'] == authorize_obs['grant_ref']:
        raise ConfigError('verification_consume_grant_replay')
    for key in contracts.RETRY_VERIFICATION_OBS_KEYS - _INHERIT_SKIP:
        if observation.get(key) != authorize_obs.get(key):
            raise ConfigError('verification_consume_mismatch')
    return authorize_row, authorize_request


def _authorize_request(row):
    from agent_coop import verification_capture
    return verification_capture.reconstruct(row)


def _same_frame(request, authorize_request, authorize_row):
    for key in _FRAME_KEYS:
        if request.get(key) != authorize_request.get(key):
            raise ConfigError('verification_consume_frame')
    key = CONSUME_KEY + authorize_row['record_digest']
    if request['idempotency_key'] != key or request['receipt_id'] != key:
        raise ConfigError('verification_consume_key')


def _subject(observation):
    return (observation.get('work_spec_ref'), observation.get('old_attempt_id'),
            observation.get('failed_revision'),
            observation.get('unknown_record_digest'),
            observation.get('new_attempt_id'))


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


def _reject_consumed_subject(state, work_ref, observation):
    prior = read.consumed_successor(state, work_ref)
    if prior and prior.get('unknown_record_digest') == observation['unknown_record_digest']:
        raise ConfigError('verification_already_consumed')


def _reject_duplicate_consume(state, authorize_digest):
    for row in _rows(state):
        other = _document(row).get('observation') or {}
        if (other.get('operation') == OPERATION and other.get('action') == 'consume'
                and other.get('previous_recovery_digest') == authorize_digest):
            raise ConfigError('verification_already_consumed')


def _verify_gate(store, state, request, observation, controller_check):
    """当前 operation 的 Root 门：authority/SU/grant preimage 与 CAS，无旧 archive 绑定。"""
    from agent_coop import resource_policy, work_dispatch
    from agent_coop.paths import canonical_absolute
    if not callable(controller_check):
        raise ConfigError('trusted_controller_required')
    authority = work_dispatch._load_authority(observation['authority_ref'])
    if canonical_absolute(store.root) != canonical_absolute(authority['root']):
        raise ConfigError('authority_root_mismatch')
    from agent_coop import project_execution_read as reader
    spec = reader.validated(observation['work_spec_ref'],
                            contracts.validate_work_spec, 'work_spec_invalid')
    registration = reader.signed_envelope(reader.by_digest(
        state, observation['registration_record_digest']))
    original = work_dispatch._load_authority(
        reader.document(registration)['observation']['authority_ref'])
    if (authority['project_id'] != spec['project_id']
            or authority['binding_digest'] != spec['execution_root_ref']['binding_digest']
            or authority['origin_authority_ref'] != original['origin_authority_ref']
            or request['source'] != authority['receiver_id']):
        raise ConfigError('verification_authority_subject_mismatch')
    work_dispatch._load_source_use(
        observation['source_use_ref'], observation['authority_ref'], authority,
        OPERATION)
    grant = work_dispatch._load_grant(
        observation['grant_ref'], observation['authority_ref'],
        observation['source_use_ref'], authority)
    preimage = copy.deepcopy(request)
    preimage['observation'].pop('grant_ref', None)
    if grant['request_preimage'] != preimage:
        raise ConfigError('verification_grant_preimage')
    if (grant['expected_revision'] != state['revision']
            or grant['expected_config_digest'] != state['config_digest']):
        raise ConfigError('verification_grant_revision')
    if resource_policy.controller_binding(controller_check) != authority['controller_binding']:
        raise ConfigError('controller_binding_drift')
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


def _load_ref(ref):
    from agent_coop import project_execution_read as reader
    return reader.read_json_ref(ref)


def _retire_unknown(state, work_ref, fact, next_revision, observation):
    from agent_coop import work_fact
    refs = copy.deepcopy(list(fact.get('evidence_refs') or []))
    for name in _TRACE_REFS:
        ref = observation[name]
        if ref not in refs:
            refs.append(copy.deepcopy(ref))
    work_fact.apply_fact(state, {
        'work_ref': work_ref,
        'semantic_key': 'process',
        'disposition': 'withdrawn',
        'owner': fact.get('owner') or 'unknown',
        'evidence_refs': refs}, terminal_revision=next_revision)


def _reopen(state, work_ref):
    from agent_coop import stage_state
    stage_state.transition(state, work_ref[len('step:'):], 'retry_verification')


def _rows(state):
    from agent_coop import store_lifecycle
    rows = store_lifecycle._load_rows(state)[1]
    if any(row['store_revision'] > state['revision'] for row in rows):
        raise ConfigError('verification_receipt_unproven')
    return rows


def _document(row):
    from agent_coop import project_execution_read as reader
    return reader.document(row)


__all__ = ['OPERATION', 'AXIS', 'CONSUME_KEY', 'apply_receipt']
