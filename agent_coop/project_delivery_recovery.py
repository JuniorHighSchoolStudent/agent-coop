"""Recovery receipt validation and failed-to-pending transition."""
import copy
from agent_coop.authority_guard import ConfigError
from agent_coop import project_delivery_guards as _guards

OPERATION = 'recover_delivery'
AXIS = 'work_dispatch'
CONSUME_KEY = 'project-execution:recover-delivery:consume:'
DIRECTIVE = b'#!agent-coop/native-json-object/1\n'

def apply_receipt(store, state, next_revision, request, controller_check):
    from agent_coop import project_execution_contracts as contracts
    normalized = contracts.validate_execution_request(request)
    observation = normalized['observation']
    if observation['operation'] != OPERATION:
        raise ConfigError('type_invalid')
    if state.get('paused'):
        from agent_coop.store import PausedError
        raise PausedError('paused; delivery recovery withheld')
    if observation['action'] == 'authorize':
        _authorize(store, state, normalized, observation, controller_check)
    else:
        _consume(store, state, next_revision, normalized, observation, controller_check)
    return None

def _authorize(store, state, request, observation, controller_check):
    _verify_chain(store, state, request, observation)
    _guards._check_no_conflict(state, request['work_ref'])
    _guards._guard_authorize(state, request['work_ref'], observation)
    _guards._verify_gate(store, state, request, observation, controller_check)

def _consume(store, state, next_revision, request, observation, controller_check):
    from agent_coop import stage_state, project_execution_read as reader
    authorize_row = reader.signed_envelope(reader.by_digest(state, observation['previous_recovery_digest']))
    authorize_request = _reconstruct(authorize_row)
    authorize_obs = authorize_request['observation']
    if authorize_obs['operation'] != OPERATION or authorize_obs['action'] != 'authorize':
        raise ConfigError('recovery_authorize_unproven')
    if observation['action'] != 'consume' or observation['previous_recovery_digest'] != authorize_row['record_digest']:
        raise ConfigError('recovery_consume_mismatch')
    for key in authorize_obs:
        if key in ('action', 'previous_recovery_digest', 'grant_ref'):
            continue
        if observation[key] != authorize_obs[key]:
            raise ConfigError('recovery_consume_mismatch')
    for key in ('schema', 'axis', 'work_ref', 'source', 'parent_work_ref', 'evidence_refs'):
        if request.get(key) != authorize_request.get(key):
            raise ConfigError('recovery_consume_frame')
    key = CONSUME_KEY + authorize_row['record_digest']
    if request['idempotency_key'] != key or request['receipt_id'] != key:
        raise ConfigError('recovery_consume_key')
    for row in _guards._rows(state):
        document = _guards._document(row)
        if document.get('observation', {}).get('action') == 'consume' and document['observation'].get('previous_recovery_digest') == authorize_row['record_digest']:
            raise ConfigError('recovery_already_consumed')
    fact = _verify_chain(store, state, request, observation)
    _guards._check_no_conflict(state, request['work_ref'])
    _guards._verify_gate(store, state, request, observation, controller_check)
    _retire_process(state, request['work_ref'], fact, next_revision, observation)
    stage_state.transition(state, request['work_ref'][len('step:'):], 'recover_delivery')

def _verify_chain(store, state, request, observation):
    from agent_coop import adapters, project_execution, project_execution_read as reader, project_execution_contracts as contracts, resource_policy, work_dispatch
    spec = reader.validated(observation['work_spec_ref'], contracts.validate_work_spec, 'work_spec_invalid')
    if spec['work_ref'] != request['work_ref'] or spec['execution_kind'] != 'model':
        raise ConfigError('recovery_work_spec_mismatch')
    leaf = work_dispatch.read_registered_work(store, state, spec['work_ref'])
    if leaf['registration_record']['record_digest'] != observation['registration_record_digest'] or leaf['work_spec_ref'] != observation['work_spec_ref']:
        raise ConfigError('recovery_registration_unproven')
    context = reader.permit_context(store, state, observation['permit_record_digest'], True)
    if context['work_ref'] != spec['work_ref'] or context['attempt_id'] != observation['attempt_id'] or context['claim_id'] != observation['claim_id'] or context['epoch'] != observation['epoch'] or context['start_record_digest'] != observation['start_record_digest'] or context['launch_manifest']['execution_kind'] != 'model' or context['launch_manifest']['resolved_work_spec_ref'] != observation['work_spec_ref']:
        raise ConfigError('recovery_chain_unproven')
    claim = context['claim']
    if claim.get('occupancy') != 'released':
        raise ConfigError('recovery_claim_unproven')
    _verify_stopped(store, state, spec, observation, claim)
    fact = _verify_failed_process(state, request, observation)
    if observation['successor_attempt_id'] == observation['attempt_id']:
        raise ConfigError('recovery_successor_attempt')
    prompt = resource_policy.read_ref(observation['successor_prompt_ref'])
    try:
        text = prompt.decode('utf-8')
    except UnicodeDecodeError as error:
        raise ConfigError('recovery_successor_prompt') from error
    if not prompt.startswith(DIRECTIVE) or not adapters.native_json_request(text):
        raise ConfigError('recovery_successor_prompt')
    _verify_context(store, state, observation)
    project_execution.require_current_mode(store, state, request['work_ref'])
    return fact

def _verify_stopped(store, state, spec, observation, claim):
    from agent_coop import project_execution_custody as custody, project_execution_read as reader, reconciliation, resource_policy, project_execution_contracts as contracts
    stop = reader.execution_op(state, observation['stop_record_digest'], 'stop')
    stopped = reader.document(stop)['observation']
    if stopped.get('permit_record_digest') != observation['permit_record_digest'] or stopped.get('start_record_digest') != observation['start_record_digest'] or stopped.get('claim_id') != observation['claim_id'] or stopped.get('epoch') != observation['epoch']:
        raise ConfigError('recovery_stop_unproven')
    capture = contracts._capture(stopped['capture'])
    if not custody.capture_complete(capture):
        raise ConfigError('capture_incomplete')
    custody.verify_raw(capture)
    native = reader.read_native_stop(store, observation['stop_record_digest'])
    if type(native.get('exit_code')) is not int or native['exit_code'] != 0:
        raise ConfigError('recovery_not_stopped')
    if not reconciliation.qualified_release_pair(state, claim):
        raise ConfigError('recovery_release_unproven')
    released = reader.document(reader.execution_op(state, observation['release_record_digest'], 'release'))['observation']
    if released.get('execution_receipt_digest') != observation['stop_record_digest'] or released.get('claim_id') != observation['claim_id'] or released.get('epoch') != observation['epoch'] or released.get('attempt_id') != observation['attempt_id'] or released.get('reason') != 'original_process_stopped':
        raise ConfigError('recovery_release_unproven')
    if observation['raw_stdout_ref'] != capture['stdout_ref']:
        raise ConfigError('recovery_raw_stdout_mismatch')
    raw = resource_policy.read_ref(capture['stdout_ref'])
    final = resource_policy.read_ref(observation['raw_final_verbatim_ref'])
    try:
        expected = final.decode('utf-8')
    except UnicodeDecodeError as error:
        raise ConfigError('recovery_final_unproven') from error
    if _format_final(store, observation, raw) != expected:
        raise ConfigError('recovery_final_unproven')
    _verify_outputs(spec, stopped, observation)
    document = reader.read_json_ref(observation['capture_ref'])
    if document.get('stop_record_digest') != observation['stop_record_digest'] or document.get('capture') != capture:
        raise ConfigError('recovery_capture_ref_mismatch')

def _format_final(store, observation, raw):
    from agent_coop import adapters, project_execution
    profile = project_execution.read_model_profile(store, observation['permit_record_digest'])
    permit = project_execution.read_permit(store, observation['permit_record_digest'])
    verdict = adapters.delivery_format_failure(profile, raw, permit['launch_manifest']['session_id'])
    if not isinstance(verdict, dict) or verdict.get('code') != 'result_format_invalid' or not isinstance(verdict.get('final_text'), str):
        raise ConfigError('recovery_not_format_failure')
    return verdict['final_text']

def _verify_outputs(spec, stopped, observation):
    from agent_coop import project_execution_custody as custody, resource_policy
    declared = observation['output_snapshot_refs']
    actual = stopped['execution_snapshot']['artifact_refs']
    if not actual or declared != actual:
        raise ConfigError('recovery_output_snapshot_mismatch')
    if len({(ref['path'], ref['sha256']) for ref in declared}) != len(declared):
        raise ConfigError('recovery_output_duplicate')
    if custody.artifact_refs(spec) != actual:
        raise ConfigError('recovery_output_drift')
    sources = {item['ref']['path'] for item in spec['input_refs'] if item['category'] == 'candidate_source'}
    if any(ref['path'] in sources for ref in declared):
        raise ConfigError('recovery_output_mixed_input')
    for ref in declared:
        resource_policy.read_ref(ref)

def _verify_failed_process(state, request, observation):
    from agent_coop import project_execution_read as reader
    step = request['work_ref'][len('step:'):]
    entry = next((item for item in state.get('steps') or [] if item.get('name') == step), None)
    if entry is None or entry.get('status') != 'failed' or entry.get('terminal_revision') != observation['failed_revision']:
        raise ConfigError('recovery_failed_revision_mismatch')
    unknown = reader.document(reader.by_digest(state, observation['unknown_record_digest']))
    if unknown.get('axis') != 'process' or unknown.get('work_ref') != request['work_ref'] or (unknown.get('observation') or {}).get('exit_code') is not None:
        raise ConfigError('recovery_unknown_unproven')
    rows = [row for row in _guards._rows(state) if _guards._document(row).get('axis') == 'process' and _guards._document(row).get('work_ref') == request['work_ref'] and (_guards._document(row).get('observation') or {}).get('exit_code') is None]
    latest = max(rows, key=lambda row: row.get('store_revision') or 0)
    if latest['record_digest'] != observation['unknown_record_digest']:
        raise ConfigError('recovery_unknown_not_latest')
    fact = next((item for item in state.get('work_facts') or [] if item.get('work_ref') == request['work_ref'] and item.get('semantic_key') == 'process'), None)
    if fact is None or fact.get('disposition') != 'active' or fact.get('freshness') != 'unknown' or list(fact.get('evidence_refs') or []) != list(unknown.get('evidence_refs') or []):
        raise ConfigError('recovery_process_fact_unproven')
    return fact

def _retire_process(state, work_ref, fact, next_revision, observation):
    from agent_coop import work_fact
    refs = copy.deepcopy(list(fact.get('evidence_refs') or []))
    for ref in (observation['grant_ref'], observation['capture_ref']):
        if ref not in refs:
            refs.append(copy.deepcopy(ref))
    work_fact.apply_fact(state, {'work_ref': work_ref, 'semantic_key': 'process', 'disposition': 'withdrawn', 'owner': fact.get('owner') or 'unknown', 'evidence_refs': refs}, terminal_revision=next_revision)

def _verify_context(store, state, observation):
    from agent_coop import goal_authorization
    context = observation['goal_context']
    if goal_authorization.currentness(state, store.root, context['goal_id']) != 'ok':
        raise ConfigError('goal_source_not_current')
    if goal_authorization.ever_enforced(state):
        goal_authorization.require_action(store, state, context)

def _reconstruct(row):
    from agent_coop import project_execution_contracts as contracts
    from agent_coop.store import canonical_digest
    document = _guards._document(row)
    request = {'schema': contracts.EXECUTION_SCHEMA, 'idempotency_key': row['idempotency_key'], **document}
    normalized = contracts.validate_execution_request(request)
    if canonical_digest(normalized) != row.get('request_digest'):
        raise ConfigError('recovery_authorize_unproven')
    return normalized

# Backward-compatible re-exports
_same_subject = _guards._same_subject
_chain_groups = _guards._chain_groups
_latest_chain = _guards._latest_chain
_history_chain = _guards._history_chain
_verify_frozen_outputs = _guards._verify_frozen_outputs
require_reserve_successor = _guards.require_reserve_successor
require_permit_successor = _guards.require_permit_successor
guard_typed_receipt = _guards.guard_typed_receipt
_rows = _guards._rows
_document = _guards._document
_check_no_conflict = _guards._check_no_conflict
_subject = _guards._subject
_guard_authorize = _guards._guard_authorize
_verify_gate = _guards._verify_gate
__all__ = ['OPERATION', 'CONSUME_KEY', 'DIRECTIVE', 'apply_receipt', 'require_reserve_successor', 'require_permit_successor', 'guard_typed_receipt']
