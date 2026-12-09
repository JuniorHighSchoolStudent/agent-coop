"""verification prestart successor：闭集 DTO、authorize/consume 归约、RootGate/唯一性/retire 与公开 facade。

只服务 ``recover_prestart`` 的 ``recovery_kind='verification_prestart_successor'``：
原 V 从未 spawn（真实 opaque before-Popen capture、无 start_permit/stop/native/typed），
仅因启动参数失败。authorize 只核权不退态；consume 同 CAS 用原 release_not_started 重签
held claim、原 unknown/process 退史、父 failed→pending、绑定全新 attempt/session/manifest。
capture/proof/identity/successor 校验在 ``verification_prestart_evidence``；历史 consume/
retirement/新 manifest 只读见证在 ``verification_prestart_read``；本模块只做归约与公开转发。
"""
import copy

from agent_coop.authority_guard import ConfigError

from agent_coop.verification_prestart_evidence import (
    DECISION, PROOF_KEYS, PROOF_KIND, PROOF_SCHEMA, validate_proof)
from agent_coop.verification_prestart_read import (
    consumed_successor, require_amendment_successor, retired_claims,
    retirement_witness, select_current_successor)

KIND = 'verification_prestart_successor'
OPERATION = 'recover_prestart'
AXIS = 'work_dispatch'
CONSUME_KEY = 'project-execution:verification-prestart-successor:consume:'
_ACTIONS = frozenset({'authorize', 'consume'})
_FRAME = ('schema', 'axis', 'work_ref', 'source', 'parent_work_ref', 'evidence_refs')
_INHERIT = frozenset({'action', 'previous_recovery_digest', 'grant_ref'})
_TRACE = ('authority_ref', 'source_use_ref', 'grant_ref', 'evidence_ref')
OBS_KEYS = frozenset({
    'operation', 'action', 'recovery_kind', 'registration_record_digest',
    'failed_revision', 'unknown_record_digest', 'evidence_ref',
    'previous_recovery_digest', 'goal_context', 'authority_ref',
    'source_use_ref', 'grant_ref'})


def validate_observation(value):
    """12 键闭集；与 partial/prepared 同形但 kind 精确，无旧 permit/start/claim。"""
    from agent_coop import project_execution_contracts as contracts
    contracts._mapping(value, OBS_KEYS)
    if (value['operation'] != OPERATION or value['recovery_kind'] != KIND
            or value['action'] not in _ACTIONS):
        raise ConfigError('type_invalid')
    previous = value['previous_recovery_digest']
    if value['action'] == 'authorize':
        if previous is not None:
            raise ConfigError('type_invalid')
    else:
        previous = contracts._digest(previous)
    return {
        'operation': OPERATION, 'action': value['action'], 'recovery_kind': KIND,
        'registration_record_digest': contracts._digest(
            value['registration_record_digest']),
        'failed_revision': contracts._revision(value['failed_revision']),
        'unknown_record_digest': contracts._digest(value['unknown_record_digest']),
        'evidence_ref': contracts._ref(value['evidence_ref']),
        'previous_recovery_digest': previous,
        'goal_context': contracts._goal_context(value['goal_context']),
        'authority_ref': contracts._ref(value['authority_ref']),
        'source_use_ref': contracts._ref(value['source_use_ref']),
        'grant_ref': contracts._ref(value['grant_ref'])}


def _join_live(store, state, request, observation, proof):
    """当前 CAS 前：claim held/not_started、无 spawn/stop/typed、同失败步/mode/Goal。"""
    from agent_coop import goal_authorization, project_execution
    from agent_coop import project_execution_read as reader, reconciliation
    claim = reader.claim(state, proof['claim_id'])
    reserve = reader.execution_op(state, proof['reservation_record_digest'], 'reserve')
    if (claim.get('occupancy') != 'held' or claim.get('start_intent') != 'not_started'
            or 'start_permit' in claim or claim.get('epoch') != proof['epoch']
            or claim.get('work_ref') != request['work_ref']
            or claim.get('request_digest') != reserve['request_digest']):
        raise ConfigError('verification_prestart_claim')
    loaded = reconciliation._registry(state)
    if loaded is None:
        raise ConfigError('reconciliation_unproven')
    if any(row.get('claim_id') == claim['claim_id']
           and (row.get('spawn') is not None or row.get('stop') is not None)
           for row in loaded[1]):
        raise ConfigError('verification_prestart_process_seen')
    for row in (state.get('data') or {}).get('typed_terminals') or []:
        document = row.get('document') if isinstance(row, dict) else None
        if isinstance(document, dict) and document.get('work_ref') == request['work_ref']:
            raise ConfigError('verification_prestart_typed_seen')
    step = request['work_ref'][5:]
    entries = [item for item in state.get('steps') or [] if item.get('name') == step]
    if (len(entries) != 1 or entries[0].get('status') != 'failed'
            or (entries[0].get('terminal_revision') is not None
                and entries[0]['terminal_revision'] != observation['failed_revision'])):
        raise ConfigError('verification_prestart_stage')
    if [item['name'] for item in state.get('steps') or []
        if item.get('status') == 'failed'] != [step]:
        raise ConfigError('verification_prestart_failed_conflict')
    project_execution.require_current_mode(store, state, request['work_ref'])
    if goal_authorization.ever_enforced(state):
        goal_authorization.require_action(store, state, observation['goal_context'])
    return claim, reserve


def _gate(store, state, request, observation, controller_check):
    """沿 recovery._verify 的成熟 Root authority/SU/grant 预像与当前 CAS。"""
    from agent_coop import project_execution_recovery as recovery, work_dispatch
    if request.get('source') != work_dispatch._load_authority(
            observation['authority_ref'])['receiver_id']:
        raise ConfigError('verification_prestart_source')
    recovery._verify(store, state, request, observation, controller_check, current=True)


def _linked(state, observation):
    from agent_coop import project_execution_read as reader
    from agent_coop.verification_prestart_read import _request_of
    authorize_row = reader.signed_envelope(
        reader.by_digest(state, observation['previous_recovery_digest']))
    authorize_request = _request_of(authorize_row)
    prior = authorize_request['observation']
    if (prior.get('operation') != OPERATION or prior.get('action') != 'authorize'
            or prior.get('recovery_kind') != KIND
            or observation['action'] != 'consume'
            or observation['grant_ref'] == prior['grant_ref']):
        raise ConfigError('verification_prestart_consume')
    for key in OBS_KEYS - _INHERIT:
        if observation.get(key) != prior.get(key):
            raise ConfigError('verification_prestart_consume')
    return authorize_row, authorize_request


def _reject_duplicate(state, authorize_digest, observation=None):
    from agent_coop.verification_prestart_read import _request_of, _rows
    for row in _rows(state):
        if (row.get('document') or {}).get('axis') != 'project_execution':
            continue
        document = _request_of(row)['observation']
        if (document.get('operation') != OPERATION
                or document.get('recovery_kind') != KIND):
            continue
        if (observation is not None and document.get('action') == 'authorize'
                and document.get('unknown_record_digest')
                == observation['unknown_record_digest']):
            raise ConfigError('verification_prestart_duplicate_authorize')
        if (document.get('action') == 'consume'
                and document.get('previous_recovery_digest') == authorize_digest):
            raise ConfigError('verification_prestart_already_consumed')


def _retire(state, work_ref, observation, next_revision):
    from agent_coop import work_fact
    facts = [item for item in state.get('work_facts') or []
             if item.get('work_ref') == work_ref and item.get('semantic_key') == 'process']
    if len(facts) != 1:
        raise ConfigError('verification_prestart_fact_ambiguous')
    fact = facts[0]
    refs = copy.deepcopy(list(fact.get('evidence_refs') or []))
    for name in _TRACE:
        if observation[name] not in refs:
            refs.append(copy.deepcopy(observation[name]))
    work_fact.apply_fact(state, {
        'work_ref': work_ref, 'semantic_key': 'process', 'disposition': 'withdrawn',
        'owner': fact.get('owner') or 'unknown', 'evidence_refs': refs},
        terminal_revision=next_revision)


def apply_receipt(store, state, next_revision, request, controller_check):
    """唯一归约：authorize 只核权；consume 同 CAS 释放/退史/父 failed→pending。"""
    from agent_coop import project_execution_contracts as contracts
    from agent_coop.store import PausedError
    normalized = contracts.validate_execution_request(request)
    observation = normalized['observation']
    if (observation.get('recovery_kind') != KIND
            or observation['operation'] != OPERATION
            or observation['action'] not in _ACTIONS):
        raise ConfigError('type_invalid')
    if state.get('paused'):
        raise PausedError('paused; verification prestart successor withheld')
    proof = validate_proof(store, state, normalized, observation)
    if observation['action'] == 'authorize':
        _reject_duplicate(state, None, observation)
        _join_live(store, state, normalized, observation, proof)
        _gate(store, state, normalized, observation, controller_check)
        return None
    authorize_row, authorize_request = _linked(state, observation)
    for key in _FRAME:
        if normalized.get(key) != authorize_request.get(key):
            raise ConfigError('verification_prestart_frame')
    expected_key = CONSUME_KEY + authorize_row['record_digest']
    if (normalized['idempotency_key'] != expected_key
            or normalized['receipt_id'] != expected_key):
        raise ConfigError('verification_prestart_consume_key')
    _reject_duplicate(state, authorize_row['record_digest'])
    claim, reserve = _join_live(store, state, normalized, observation, proof)
    from agent_coop import project_prestart_evidence as prestart
    from agent_coop.runner import Runner
    prestart.validate_composition(
        store, state, observation['source_use_ref'], Runner._run_locked)
    _gate(store, state, normalized, observation, controller_check)
    from agent_coop import project_execution as execution, stage_state
    execution._release_not_started_claim(
        state, claim, {'epoch': proof['epoch'],
                       'expected_claim_record_digest': claim['record_digest']},
        reserve, next_revision)
    _retire(state, normalized['work_ref'], observation, next_revision)
    stage_state.transition(state, normalized['work_ref'][5:],
                           'recover_verification_prestart_successor')
    return None


__all__ = ['KIND', 'OPERATION', 'CONSUME_KEY', 'PROOF_SCHEMA', 'PROOF_KIND',
           'DECISION', 'OBS_KEYS', 'PROOF_KEYS', 'validate_observation',
           'apply_receipt', 'consumed_successor', 'select_current_successor', 'retirement_witness',
           'retired_claims', 'require_amendment_successor']
