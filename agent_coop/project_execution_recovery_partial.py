"""恢复链连接与 partial 选择校验；公共兼容入口归 project_execution_recovery。"""
import copy

from agent_coop.authority_guard import ConfigError


def _owner():
    import importlib
    return importlib.import_module('agent_coop.project_execution_recovery')


def _join_permit_chain(state, request, observation):
    """核原唯一 reserve→permit→start 与 workRef/parent/attempt/claim/epoch/pin 一致。"""
    from agent_coop import lifecycle_axes, project_execution_contracts as contracts
    from agent_coop import project_execution_read as reader
    permit = reader.execution_op(state, observation['permit_record_digest'], 'permit')
    permit_doc = reader.document(permit)
    permit_obs = permit_doc['observation']
    if permit_doc.get('work_ref') != request['work_ref']:
        raise ConfigError('recovery_work_ref_mismatch')
    group = lifecycle_axes.review_group(state, request['work_ref'])
    expected_parent = group['parent'] if group else None
    if (request['parent_work_ref'] != expected_parent
            or permit_doc.get('parent_work_ref') != request['parent_work_ref']):
        raise ConfigError('recovery_parent_mismatch')
    if (permit_obs.get('claim_id') != observation['claim_id']
            or permit_obs.get('epoch') != observation['epoch']):
        raise ConfigError('recovery_permit_unproven')
    pin = permit_obs.get('pin_digest')
    if pin is not None:
        reader.find_pin(state, contracts._digest(pin))
    start = reader.execution_op(state, observation['start_record_digest'], 'start')
    start_obs = reader.document(start)['observation']
    if (start_obs.get('permit_record_digest') != observation['permit_record_digest']
            or start_obs.get('claim_id') != observation['claim_id']
            or start_obs.get('epoch') != observation['epoch']):
        raise ConfigError('recovery_start_unproven')
    claim = reader.claim(state, observation['claim_id'])
    if (claim.get('work_ref') != request['work_ref']
            or claim.get('epoch') != observation['epoch']):
        raise ConfigError('recovery_claim_unproven')
    return claim


def _partial_authorize_rows(state, work_ref):
    """本 work_ref 的所有 partial authorize LC 行；不混入 model/reserved 旧票。"""
    rows = []
    for row in _owner()._recovery_rows(state):
        document = _owner()._document(row)
        observation = document.get('observation') or {}
        if (document.get('work_ref') == work_ref
                and observation.get('recovery_kind') == _owner().PARTIAL_KIND
                and observation.get('action') == 'authorize'):
            rows.append(row)
    return rows


def _partial_predecessor(state, proof):
    """Only the same parent's signed consume and original authorize may precede it."""
    from agent_coop import project_execution_read as reader
    consume = reader.signed_envelope(reader.by_digest(
        state, proof['previous_consumed_recovery_digest']))
    consume_doc = reader.document(consume)
    observation = consume_doc['observation']
    if (consume_doc.get('work_ref') != proof['work_ref']
            or observation.get('operation') != _owner().OPERATION
            or observation.get('action') != 'consume'):
        raise ConfigError('recovery_partial_predecessor')
    old = reader.signed_envelope(reader.by_digest(
        state, observation.get('previous_recovery_digest')))
    old_doc = reader.document(old)
    previous = old_doc['observation']
    if (old_doc.get('work_ref') != proof['work_ref']
            or previous.get('operation') != _owner().OPERATION
            or previous.get('action') != 'authorize'
            or previous.get('recovery_kind') == _owner().PARTIAL_KIND
            or previous.get('failed_revision') != observation.get('failed_revision')
            or not isinstance(previous.get('failed_revision'), int)
            or isinstance(previous['failed_revision'], bool)
            or previous['failed_revision'] >= proof['failed_revision']):
        raise ConfigError('recovery_partial_predecessor')
    return old, consume


def _guard_partial_single(state, work_ref, current=None):
    """同一 work_ref 只允许唯一当前 partial authorize；排除自身后仍有别行即分叉。"""
    others = [row for row in _owner()._partial_authorize_rows(state, work_ref)
              if current is None or row.get('record_digest') != current]
    if others:
        raise ConfigError('recovery_partial_duplicate')


def _join_partial_live(store, state, work_ref, goal_context):
    """partial 当前性：仅本父处于 failed/running、其余无 failed、mode/Goal 不漂移。"""
    from agent_coop import goal_authorization, project_execution
    step = work_ref[len('step:'):]
    steps = state.get('steps') or []
    entry = next((item for item in steps if item.get('name') == step), None)
    if entry is None or entry.get('status') not in ('failed', 'running'):
        raise ConfigError('recovery_stage_unproven')
    if entry.get('status') == 'running' and state.get('current_step') != step:
        raise ConfigError('recovery_stage_unproven')
    others = [item['name'] for item in steps
              if item.get('status') == 'failed' and item.get('name') != step]
    if others:
        raise ConfigError('recovery_failed_conflict')
    project_execution.require_current_mode(store, state, work_ref)
    if goal_authorization.ever_enforced(state):
        goal_authorization.require_action(store, state, goal_context)


def _join_partial_prestate(store, state, request, observation, proof, *, current=None):
    """authorize/consume 共用：旧链、唯一 partial、S/Q/SUP 选择与 Q2 尚未启动。"""
    _owner()._partial_predecessor(state, proof)
    _owner()._guard_partial_single(state, request['work_ref'], current=current)
    successor = proof['successor']
    fresh = [item for item in proof['selections'] if item.get('mode') == 'fresh']
    if (len(fresh) != 1
            or fresh[0].get('attempt_id') != proof['supervision_plan']['attempt_id']
            or any(fresh[0].get(key) is not None for key in (
                'claim_id', 'epoch', 'permit_record_digest', 'start_record_digest',
                'stop_record_digest', 'release_record_digest',
                'terminal_record_digest', 'opinion_record_digest'))):
        raise ConfigError('recovery_partial_supervision_binding')
    from agent_coop import project_execution_read as reader
    for row in reader.project_rows(state, 'reserve'):
        document = reader.document(row)
        reserved = document['observation']
        if (document.get('work_ref') == successor['work_ref']
                and reserved.get('attempt_id') == successor['attempt_id']):
            raise ConfigError('recovery_partial_successor_exists')
    return successor


def _partial_authorize(store, state, normalized, observation, controller_check):
    entry = _owner()._failed_entry(state, normalized['work_ref'])
    if (entry.get('terminal_revision') is not None
            and entry.get('terminal_revision') != observation['failed_revision']):
        raise ConfigError('recovery_failed_revision_mismatch')
    proof = _owner().evidence.validate_proof(store, state, normalized, observation)
    _owner()._join_partial_prestate(store, state, normalized, observation, proof)
    _owner()._join_partial_live(store, state, normalized['work_ref'], observation['goal_context'])
    _owner()._verify(store, state, normalized, observation, controller_check, current=True)
    _owner()._reduce_running(state, normalized['work_ref'])


def _partial_consume(store, state, normalized, observation, controller_check):
    """consume 只复用新 authorize 预像/grant；固定 key，首次 appended 才执行。"""
    from agent_coop.project_execution_recovery_consume import _consume_request
    row, request, original, expected = _consume_request(
        state, normalized, observation, partial=True)
    _owner()._guard_partial_single(state, request['work_ref'], current=row['record_digest'])
    proof = _owner().evidence.validate_proof(store, state, request, expected)
    _owner()._join_partial_prestate(
        store, state, request, expected, proof, current=row['record_digest'])
    _owner()._join_partial_live(store, state, request['work_ref'], expected['goal_context'])
    from agent_coop.runner import Runner
    _owner().evidence.validate_composition(
        store, state, original['source_use_ref'], Runner._run_locked)
    _owner()._verify(store, state, request, expected, controller_check)


def _group_pin_seen(state, refs, claim_ids):
    """按原 claim/attempt 连接真实 attempt_pins 与 attempt_pin_issuances；不读臆造 work_ref。"""
    from agent_coop import project_execution_read as reader
    attempt_ids = {reader.document(row)['observation'].get('attempt_id')
                   for row in reader.project_rows(state, 'reserve')
                   if reader.document(row).get('work_ref') in refs}
    claim_ids = set(claim_ids)
    claim_ids.discard(None)
    attempt_ids.discard(None)
    data = state.get('data') or {}
    for pin in (data.get('deployment_state') or {}).get('attempt_pins') or []:
        if not isinstance(pin, dict):
            continue
        provenance = pin.get('dispatch_provenance') or {}
        if (provenance.get('claim_id') in claim_ids
                or provenance.get('attempt_id') in attempt_ids
                or pin.get('claim_id') in claim_ids
                or pin.get('attempt_id') in attempt_ids):
            return True
    registry = data.get('attempt_registry')
    registry = registry if isinstance(registry, dict) else {}
    issuances = (registry.get('attempt_pin_issuances')
                 or data.get('attempt_pin_issuances') or [])
    for row in issuances:
        if (isinstance(row, dict) and row.get('pin_digest')
                and (row.get('attempt_id') in attempt_ids
                     or row.get('claim_id') in claim_ids)):
            return True
    return False


def _require_review_group_empty(state, parent_spec, parent_work_ref):
    """整个 review 组无 pin/permit/start/spawn/stop/typed/opinion/accept。"""
    from agent_coop import project_execution_read as reader, reconciliation
    refs = {parent_work_ref}
    refs.update(child.get('work_ref') for child in parent_spec.get('review_children') or [])
    for operation in ('permit', 'start', 'stop', 'reconcile', 'release'):
        if any(reader.document(row).get('work_ref') in refs
               for row in reader.project_rows(state, operation)):
            raise ConfigError('recovery_group_not_empty')
    loaded = reconciliation._registry(state)
    if loaded is None:
        raise ConfigError('reconciliation_unproven')
    claims, rows = loaded
    ids = {item.get('claim_id') for item in claims if item.get('work_ref') in refs}
    if any(row.get('claim_id') in ids and (
            row.get('spawn') is not None or row.get('stop') is not None) for row in rows):
        raise ConfigError('recovery_group_process_seen')
    data = state.get('data') or {}

    def _work_ref(row):
        document = row.get('document') if isinstance(row, dict) else row
        return document.get('work_ref') if isinstance(document, dict) else None

    for key in ('typed_terminals', 'typed_opinions', 'pipeline_acceptance',
                'pipeline_acceptance_results'):
        if any(_work_ref(row) in refs for row in data.get(key) or []):
            raise ConfigError('recovery_group_seen')
    if _owner()._group_pin_seen(state, refs, ids):
        raise ConfigError('recovery_group_pin_seen')


def _join_review_chain(store, state, request, observation, proof):
    """核唯一 review_control 父、原 reserved 子 derivedSpec 全等、同 claim/epoch/attempt。"""
    from agent_coop import (project_execution_contracts as contracts,
                            project_execution_read as reader, work_dispatch)
    registered = work_dispatch.read_registered_work(store, state, request['work_ref'])
    parent = registered['work_spec']
    if parent.get('execution_kind') != 'review_control':
        raise ConfigError('recovery_review_parent')
    if registered['registration_record']['record_digest'] != observation['registration_record_digest']:
        raise ConfigError('recovery_review_registration')
    reserve = reader.execution_op(state, observation['reservation_record_digest'], 'reserve')
    reserved = reader.document(reserve)['observation']
    if (reserved.get('registration_record_digest') != observation['registration_record_digest']
            or reserved.get('attempt_id') != observation['attempt_id']):
        raise ConfigError('recovery_review_reserve')
    actual_ref = contracts._ref(reserved['work_spec_ref'])
    derived = reader.validated(actual_ref, contracts.validate_work_spec, 'work_spec_invalid')
    if (actual_ref != contracts._ref(proof['child_work_spec_ref'])
            or derived['work_ref'] != proof['child_work_ref']):
        raise ConfigError('recovery_review_derived')
    reader.require_review_resolved(store, state, derived, registered['registration_record'])
    claim = reader.claim(state, observation['claim_id'])
    if (claim.get('work_ref') != proof['child_work_ref']
            or claim.get('epoch') != observation['epoch']
            or claim.get('occupancy') != 'held'
            or claim.get('start_intent') != 'not_started'
            or claim.get('request_digest') != reserve.get('request_digest')):
        raise ConfigError('recovery_review_claim')
    _owner()._require_review_group_empty(state, parent, request['work_ref'])
    return claim


def partial_plan(store, state, authorize_row):
    """读回已核 partial authorize 的受准 S/Q/SUP 选择；不在冻结时物化未来 pin/manifest。"""
    request = _owner()._reconstruct_request(authorize_row)
    observation = request['observation']
    if observation.get('recovery_kind') != _owner().PARTIAL_KIND:
        raise ConfigError('recovery_partial_authorize')
    proof = _owner().evidence.validate_proof(store, state, request, observation)
    return {'selections': copy.deepcopy(proof['selections']),
            'successor': copy.deepcopy(proof['successor']),
            'supervision_plan': copy.deepcopy(proof['supervision_plan'])}
