"""Prestart 恢复唯一 owner：recover_prestart 闭集 DTO、authorize/consume 归约与续跑上下文。

范围：只实现 recover_prestart 的 observation 闭集校验、原 reserve→permit→start→claim/
epoch/attempt 链与当前 mode/C1/Goal 核、Root Gate 证明、归约、唯一恢复链选链、Runner 续跑
上下文与前向候选收集。证明正文/历史 producer/运行时组合的闭集与原件校验归
project_prestart_evidence（单一 owner）；本模块只做兼容重导出别名。
不另开事务、不建 shadow ledger、不伪造 native/capture/exit_code，也不自签 Root 票。
"""
import copy

from agent_coop.authority_guard import ConfigError
from agent_coop import project_prestart_evidence as evidence

OPERATION = 'recover_prestart'
AXIS = 'work_dispatch'
REVIEW_KIND = 'review_control_reserved'
# 原 S 已 typed/opinion、原 Q 已真实 spawn 且 exit1 释放，需后继 Q2/SUP。
PARTIAL_KIND = 'review_control_partial_stopped'
# 全部 content 已 prepared、SUP 真正 fresh；prepared 成员未被 native spawn。
PREPARED_KIND = 'review_control_prepared_unspawned'
_CONSUME_KEY = 'project-execution:recover-prestart:consume:'
_ACTIONS = frozenset({'authorize', 'consume'})
_OBS_KEYS = frozenset({
    'operation', 'action', 'permit_record_digest', 'start_record_digest',
    'claim_id', 'epoch', 'attempt_id', 'failed_revision',
    'unknown_record_digest', 'evidence_ref', 'previous_recovery_digest',
    'goal_context', 'authority_ref', 'source_use_ref', 'grant_ref'})
# review_control 父 prepermit；无 permit/start（连 null 都拒）。
_REVIEW_OBS_KEYS = frozenset({
    'operation', 'action', 'recovery_kind', 'registration_record_digest',
    'reservation_record_digest', 'claim_id', 'epoch', 'attempt_id',
    'failed_revision', 'unknown_record_digest', 'evidence_ref',
    'previous_recovery_digest', 'goal_context', 'authority_ref',
    'source_use_ref', 'grant_ref'})
# S/Q/SUP 选择在 evidence 正文，不在 observation 复写单 claim。
_PARTIAL_OBS_KEYS = frozenset({
    'operation', 'action', 'recovery_kind', 'registration_record_digest',
    'failed_revision', 'unknown_record_digest', 'evidence_ref',
    'previous_recovery_digest', 'goal_context', 'authority_ref',
    'source_use_ref', 'grant_ref'})
# prepared 与 partial 同形，但 kind 独立，绝不伪 partial/reserved。
_PREPARED_OBS_KEYS = _PARTIAL_OBS_KEYS
PROOF_SCHEMA = evidence.PROOF_SCHEMA
PROOF_KINDS = evidence.PROOF_KINDS
REVIEW_SCHEMA = evidence.REVIEW_SCHEMA
REVIEW_DECISION = evidence.REVIEW_DECISION
SUPERVISION_SCHEMA = evidence.SUPERVISION_SCHEMA
SUPERVISION_DECISION = evidence.SUPERVISION_DECISION
COMPOSITION_SCHEMA = evidence.COMPOSITION_SCHEMA
REVIEW_CONTROL_DECISION = evidence.REVIEW_CONTROL_DECISION


def _normalize_observation(value, keys, kind=None):
    """共享字段校验；各分支仍先验证其准确闭集及 kind。"""
    from agent_coop import project_execution_contracts as contracts
    contracts._mapping(value, keys)
    if value['operation'] != OPERATION:
        raise ConfigError('type_invalid')
    if kind is not None and value['recovery_kind'] != kind:
        raise ConfigError('type_invalid')
    action = value['action']
    if action not in _ACTIONS:
        raise ConfigError('type_invalid')
    previous = value['previous_recovery_digest']
    if action == 'authorize':
        if previous is not None:
            raise ConfigError('type_invalid')
    else:
        previous = contracts._digest(previous)
    result = {'operation': OPERATION, 'action': action}
    if kind is not None:
        result['recovery_kind'] = kind
    digest_fields = ('registration_record_digest', 'reservation_record_digest',
                     'permit_record_digest', 'start_record_digest')
    for key in digest_fields:
        if key in keys:
            result[key] = contracts._digest(value[key])
    for key, validator in (('claim_id', contracts._text),
                           ('epoch', contracts._revision),
                           ('attempt_id', contracts._text)):
        if key in keys:
            result[key] = validator(value[key])
    result.update({
        'failed_revision': contracts._revision(value['failed_revision']),
        'unknown_record_digest': contracts._digest(value['unknown_record_digest']),
        'evidence_ref': contracts._ref(value['evidence_ref']),
        'previous_recovery_digest': previous,
        'goal_context': contracts._goal_context(value['goal_context']),
        'authority_ref': contracts._ref(value['authority_ref']),
        'source_use_ref': contracts._ref(value['source_use_ref']),
        'grant_ref': contracts._ref(value['grant_ref'])})
    return result


def _normalize_review_observation(value):
    """review_control 16 键闭集归一化；无 permit/start，recovery_kind 精确。"""
    return _normalize_observation(value, _REVIEW_OBS_KEYS, REVIEW_KIND)


def _normalize_partial_observation(value):
    """partial 12 键闭集：无 permit/start/claim，选择只进 evidence；承接 99/100。"""
    return _normalize_observation(value, _PARTIAL_OBS_KEYS, PARTIAL_KIND)


def _normalize_prepared_observation(value):
    """prepared 12 键闭集：与 partial 同形但 kind 精确；proof 正文归 prepared owner。"""
    return _normalize_observation(value, _PREPARED_OBS_KEYS, PREPARED_KIND)


def validate_observation(value):
    """recover_prestart DTO：新 16 键 review_control 分支或原 15 键 model-after-start。"""
    if isinstance(value, dict) and value.get('recovery_kind') == 'failed_logical_work_exit':
        from agent_coop import project_work_exit
        return project_work_exit.validate_observation(value)
    if isinstance(value, dict) and 'recovery_kind' in value:
        if value['recovery_kind'] == 'verification_prestart_successor':
            from agent_coop import verification_prestart_successor as successor
            return successor.validate_observation(value)
        if value['recovery_kind'] == PREPARED_KIND:
            return _normalize_prepared_observation(value)
        if value['recovery_kind'] == PARTIAL_KIND:
            return _normalize_partial_observation(value)
        return _normalize_review_observation(value)
    return _normalize_observation(value, _OBS_KEYS)


def _document(row):
    from agent_coop import project_execution_read as reader
    return reader.document(row)


def _recovery_rows(state):
    from agent_coop import project_execution_read as reader
    return reader.project_rows(state, OPERATION)


def _reconstruct_request(row):
    from agent_coop import project_execution_contracts as contracts
    from agent_coop.store import canonical_digest
    value = row.get('document') if isinstance(row, dict) else None
    if not isinstance(value, dict):
        raise ConfigError('recovery_receipt_unproven')
    request = {'schema': contracts.EXECUTION_SCHEMA,
               'idempotency_key': row['idempotency_key'], **value}
    normalized = contracts.validate_execution_request(request)
    if canonical_digest(normalized) != row.get('request_digest'):
        raise ConfigError('recovery_receipt_unproven')
    return normalized


def _authorize_row(state, digest):
    matches = [row for row in _recovery_rows(state)
               if row.get('record_digest') == digest]
    if len(matches) != 1:
        raise ConfigError('recovery_authorize_unproven')
    if _document(matches[0])['observation'].get('action') != 'authorize':
        raise ConfigError('recovery_authorize_unproven')
    return matches[0]


def _gate_subject(store, state, authorize_request):
    """用原 authorize grant 的 expected_revision 与去 grant_ref 的完整预像建 subject。"""
    from agent_coop import work_dispatch
    from agent_coop.paths import canonical_absolute
    from agent_coop.store import canonical_digest
    obs = authorize_request['observation']
    authority = work_dispatch._load_authority(obs['authority_ref'])
    grant = work_dispatch._load_grant(obs['grant_ref'], obs['authority_ref'],
                                     obs['source_use_ref'], authority)
    preimage = copy.deepcopy(authorize_request)
    preimage['observation'].pop('grant_ref', None)
    subject = {
        'axis': AXIS, 'root': canonical_absolute(store.root),
        'project_id': authority['project_id'],
        'binding_digest': authority['binding_digest'], 'operation': OPERATION,
        'revision': grant['expected_revision'],
        'config_digest': state['config_digest'],
        'request_digest': canonical_digest(authorize_request),
        'origin_authority_ref': authority['origin_authority_ref'],
        'authority_ref': obs['authority_ref'],
        'source_use_ref': obs['source_use_ref'], 'grant_ref': obs['grant_ref'],
        'request_preimage': preimage}
    return subject, authority, grant


def _verify(store, state, authorize_request, observation, controller_check,
            *, current=False):
    from agent_coop import work_dispatch
    if not callable(controller_check):
        raise ConfigError('trusted_controller_required')
    subject, authority, grant = _gate_subject(store, state, authorize_request)
    if current and grant['expected_revision'] != state['revision']:
        raise ConfigError('recovery_grant_revision')
    proof = controller_check(AXIS, subject)
    work_dispatch._verify_proof(
        proof, subject, authority, observation['source_use_ref'], observation['grant_ref'])


def _failed_entry(state, work_ref):
    step = work_ref[len('step:'):]
    entry = next((item for item in state.get('steps') or []
                  if item.get('name') == step), None)
    if entry is None or entry.get('status') != 'failed':
        raise ConfigError('recovery_stage_unproven')
    return entry


def _reduce_running(state, work_ref):
    from agent_coop import stage_state
    stage_state.transition(state, work_ref[len('step:'):], 'recover_prestart')


def _authorize(store, state, normalized, observation, controller_check):
    """保留 reserved 与 model 分支原有验证顺序。"""
    from agent_coop import project_execution_read as reader
    review = observation.get('recovery_kind') == REVIEW_KIND
    if not review:
        _join_permit_chain(state, normalized, observation)
    entry = _failed_entry(state, normalized['work_ref'])
    if (entry.get('terminal_revision') is not None
            and entry.get('terminal_revision') != observation['failed_revision']):
        raise ConfigError('recovery_failed_revision_mismatch')
    if review:
        proof = evidence.validate_proof(store, state, normalized, observation)
        _join_review_chain(store, state, normalized, observation, proof)
    else:
        known = reader.document(reader.by_digest(state, observation['unknown_record_digest']))
        if known.get('axis') != 'process' or known.get('work_ref') != normalized['work_ref']:
            raise ConfigError('recovery_unknown_unproven')
    step = normalized['work_ref'][len('step:'):]
    _join_current(store, state, normalized, observation, [step])
    if not review:
        evidence.validate_proof(store, state, normalized, observation)
    _verify(store, state, normalized, observation, controller_check, current=True)
    _reduce_running(state, normalized['work_ref'])


def apply_receipt(store, state, next_revision, request, controller_check):
    """project_execution 轴 recover_prestart 的唯一归约；返回 None 或抛错。"""
    from agent_coop import project_execution_contracts as contracts
    normalized = contracts.validate_execution_request(request)
    observation = normalized['observation']
    kind = observation.get('recovery_kind')
    if kind == 'failed_logical_work_exit':
        from agent_coop import project_work_exit
        return project_work_exit.apply_receipt(
            store, state, next_revision, normalized, controller_check)
    if kind == 'verification_prestart_successor':
        from agent_coop import verification_prestart_successor as successor
        return successor.apply_receipt(store, state, next_revision, request, controller_check)
    if kind == PREPARED_KIND:
        from agent_coop import review_prepared_recovery as prepared
        return prepared.apply_receipt(store, state, next_revision, request, controller_check)
    if kind == PARTIAL_KIND:
        handler = _partial_authorize if observation['action'] == 'authorize' else _partial_consume
    else:
        handler = _authorize if observation['action'] == 'authorize' else _consume
    handler(store, state, normalized, observation, controller_check)
    return None


from .project_execution_recovery_partial import (
    _partial_authorize_rows, _partial_predecessor, _guard_partial_single,
    _join_partial_live, _join_partial_prestate, _partial_authorize,
    _group_pin_seen, _require_review_group_empty, _join_review_chain,
    _join_permit_chain, partial_plan, _partial_consume)
from .project_execution_recovery_consume import (
    _check_frame, _join_current, _consume, append_consume, capture_candidate,
    _review_resume_context, _partial_resume_context, _prepared_resume_context,
    resume_context)

__all__ = ['OPERATION', 'REVIEW_KIND', 'PARTIAL_KIND', 'PREPARED_KIND',
           'validate_observation', 'apply_receipt', 'append_consume',
           'resume_context', 'partial_plan', 'capture_candidate',
           'PROOF_SCHEMA', 'PROOF_KINDS', 'REVIEW_SCHEMA', 'REVIEW_DECISION',
           'SUPERVISION_SCHEMA', 'SUPERVISION_DECISION', 'REVIEW_CONTROL_DECISION']
