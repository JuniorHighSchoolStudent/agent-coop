"""Formal pin readers and the remaining project-execution helpers."""
import copy

from agent_coop import profile_launch_runtime as bridge
from agent_coop import project_execution_contracts as contracts
from agent_coop import project_execution_read as reader
from agent_coop import resource_policy, store_claim
from agent_coop.authority_guard import ConfigError
from agent_coop.paths import canonical_absolute
from agent_coop.store import canonical_digest


def _owner():
    import importlib
    return importlib.import_module('agent_coop.project_execution')


def _require_abort_unstarted(state, work_ref, claim_id, attempt_id, *, request=None):
    from agent_coop import formal_pin_exit, work_dispatch
    if request is not None and request['observation']['reason'] == formal_pin_exit.REASON:
        formal_pin_exit.require_unpermitted(state, request)
        return
    data = state.get('data') if isinstance(state, dict) else None
    if not isinstance(data, dict):
        raise ConfigError('type_invalid')
    related = {work_ref} | work_dispatch._review_descendants(state, work_ref)
    work_dispatch._require_no_execution_effects(
        data, work_dispatch._effect_receipts(data), related,
        'reservation_already_effected', state=state)


def _require_abort_goal(store, state, goal_context, work_spec):
    from agent_coop import goal_authorization
    if not goal_authorization.ever_enforced(state):
        return
    if goal_context.get('action') != 'claim':
        raise ConfigError('goal_context_mismatch')
    context = copy.deepcopy(goal_context)
    context['work_ref'] = work_spec['work_ref']
    context['action'] = 'claim'
    goal_authorization.require_action(store, state, context)


def _registration_contains_spec(registration, spec_ref, work_ref):
    value = reader.document(registration)
    request = {'schema': contracts.REGISTRATION_SCHEMA,
               'idempotency_key': registration['idempotency_key'], **value}
    operation = contracts.validate_registration_request(request)['observation']
    if operation['operation'] == contracts.AMEND_OPERATION:
        refs = [item['successor_work_spec_ref'] for item in operation['successors']
                if item['work_ref'] == work_ref]
    else:
        refs = operation['work_spec_refs']
    if spec_ref not in refs:
        raise ConfigError('reservation_work_spec_mismatch')


def _authorize_abort(store, state, request, observation, work_spec, controller_check):
    from agent_coop import work_dispatch
    if not callable(controller_check):
        raise ConfigError('controller_required')
    authority_ref = contracts._ref(observation['authority_ref'])
    authority = work_dispatch._load_authority(authority_ref)
    if canonical_absolute(store.root) != canonical_absolute(authority['root']):
        raise ConfigError('authority_root_mismatch')
    if resource_policy.controller_binding(controller_check) != authority['controller_binding']:
        raise ConfigError('controller_binding_drift')
    work_dispatch._load_source_use(observation['source_use_ref'], authority_ref,
                                   authority, contracts.ABORT_OPERATION)
    subject = {
        'axis': 'work_dispatch', 'root': canonical_absolute(store.root),
        'project_id': work_spec['project_id'], 'binding_digest': authority['binding_digest'],
        'operation': contracts.ABORT_OPERATION, 'revision': state['revision'],
        'config_digest': state['config_digest'], 'request_digest': canonical_digest(request),
        'origin_authority_ref': authority['origin_authority_ref'],
        'authority_ref': observation['authority_ref'], 'source_use_ref': observation['source_use_ref'],
        'grant_ref': observation['grant_ref'], 'request_preimage': _owner()._abort_preimage(request)}
    proof = controller_check('work_dispatch', subject)
    work_dispatch._verify_proof(proof, subject, authority, observation['source_use_ref'],
                                observation['grant_ref'])


def _release_not_started_claim(state, claim, observation, reserve, next_revision):
    if (claim['occupancy'] != 'held' or claim['start_intent'] != 'not_started' or
            'start_permit' in claim or claim['epoch'] != observation['epoch'] or
            claim['record_digest'] != observation['expected_claim_record_digest']):
        raise ConfigError('claim_release_unproven')
    if claim['request_digest'] != reserve['request_digest']:
        raise ConfigError('claim_reservation_mismatch')
    claim.update(occupancy='released', start_intent='not_started', store_revision=next_revision)
    store_claim._sign_claim(claim)


def _abort_reservation(store, state, next_revision, request, observation, controller_check):
    spec = reader.validated(observation['work_spec_ref'], contracts.validate_work_spec,
                            'work_spec_invalid')
    registration = _owner()._registration(state, observation['registration_record_digest'])
    _owner()._verify_mode(store, state, registration)
    _owner()._registration_contains_spec(
        registration, observation['work_spec_ref'], spec['work_ref'])
    reserve = _owner()._abort_reserved(state, observation, spec, request)
    claim = _owner()._abort_claim(state, observation, request, reserve)
    _owner()._check_chain(state, request, None, spec)
    _owner()._require_abort_goal(store, state, observation['goal_context'], spec)
    _owner()._require_abort_unstarted(
        state, request['work_ref'], observation['claim_id'],
        observation['attempt_id'], request=request)
    _owner()._authorize_abort(store, state, request, observation, spec, controller_check)
    _owner()._release_not_started_claim(state, claim, observation, reserve, next_revision)


def _require_retry_successor(state, work_ref, spec_ref, attempt_id, manifest=None):
    from agent_coop import verification_prestart_successor as prestart
    successor = prestart.select_current_successor(state, work_ref)
    if successor is None:
        return
    if spec_ref != successor['successor_work_spec_ref'] or attempt_id != successor['new_attempt_id']:
        raise ConfigError('verification_retry_successor_mismatch')
    if manifest is not None:
        expected = reader.read_json_ref(successor['successor_manifest_ref'])
        if (manifest != expected or manifest['session_id'] != successor['new_session_id'] or
                manifest['prompt_ref'] != successor['new_prompt_ref']):
            raise ConfigError('verification_retry_manifest_mismatch')


def _row_by_digest(rows, digest):
    for row in rows:
        if isinstance(row, dict) and row.get('record_digest') == digest:
            return row
    return None


def _formal_snapshot(state, work_ref, registered, reserve, work_spec, bundle, identity, store=None):
    from agent_coop import profile_launch_evidence, project_pin
    try:
        probe_row = project_pin._probe_row(state, work_ref)
        base = project_pin._snapshot(state, probe_row)
    except ValueError as exc:
        if str(exc) != 'project_pin_probe_unavailable' or store is None:
            raise ConfigError(str(exc)) from exc
        from agent_coop import goal_authorization, project_pin_retained
        context = copy.deepcopy(reader.document(reserve)['observation']['goal_context'])
        goal_authorization.require_action(store, state, context)
        claim_context = dict(context, action='claim')
        goal_authorization.require_action(store, state, claim_context)
        authority, auth_observation, authority_row = project_pin._authority(state)
        project_pin._check_authority(authority, auth_observation, claim_context['project_id'],
                                     claim_context['binding_digest'], work_spec['role_instance_id'],
                                     work_ref, 'pin')
        try:
            base = project_pin_retained.retained_snapshot(
                state, work_ref, authority_row, claim_context, authority)
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
    records = list(base['capability_evidence_records'])
    for body in bridge.declared_records(state, work_spec, identity, bundle):
        records.append(body)
    trigger = canonical_digest({
        'probe_record': base['trigger_digest'],
        'registration_record': registered['registration_record']['record_digest'],
        'reserve_record': reserve['record_digest'], 'input_bundle_ref': work_spec['input_bundle_ref']})
    snapshot = {'recorded_at': base['recorded_at'], 'trigger_kind': 'probe',
                'trigger_digest': trigger, 'observations': base['observations'],
                'capability_evidence_records': records}
    if profile_launch_evidence.snapshot_integrity_code(snapshot) is not None:
        raise ConfigError('declared_snapshot_invalid')
    return snapshot


def _formal_decision(bundle, work_spec, request, snapshot, work_ref):
    from agent_coop import profile_launch_selection
    subject = {'subject_kind': request.get('subject_kind'), 'work_ref_or_package_id': work_ref}
    decision = profile_launch_selection.evaluate_selection_snapshot(
        bundle, work_spec['role_instance_id'], subject, snapshot)
    if not isinstance(decision, dict) or decision.get('decision_code') != 'candidate_selected':
        raise ConfigError('candidate_not_selected')
    identity = request.get('candidate_identity')
    if not isinstance(identity, dict) or canonical_digest(identity) != decision.get('selected_candidate_digest'):
        raise ConfigError('candidate_identity_not_selected')
    return decision


def _formal_claim(state, request, work_spec):
    provenance = request.get('dispatch_provenance') or {}
    claim = reader.claim(state, provenance.get('claim_id'))
    if (claim['occupancy'] != 'held' or claim['epoch'] != provenance.get('lease_epoch') or
            claim['work_ref'] != work_spec['work_ref']):
        raise ConfigError('formal_claim_unproven')
    return claim


def _reserve_for_registration(state, registration_row, claim_row):
    matches = []
    for row in reader.project_rows(state, 'reserve'):
        observation = reader.document(row)['observation']
        if (observation['registration_record_digest'] == registration_row['record_digest'] and
                row['request_digest'] == claim_row['request_digest']):
            matches.append(row)
    if len(matches) != 1:
        raise ConfigError('formal_reserve_unproven')
    return matches[0]


def _formal_reserved_spec(store, state, reserve, registered, registration, work_ref, request):
    from agent_coop import lifecycle_axes
    observation = reader.document(reserve)['observation']
    actual = reader.validated(observation['work_spec_ref'], contracts.validate_work_spec, 'work_spec_invalid')
    if (actual['work_ref'] != work_ref or actual.get('role_instance_id') != observation.get('role_instance_id') or
            observation.get('role_instance_id') != request.get('role_instance_id') or
            observation.get('attempt_id') != request.get('attempt_id')):
        raise ConfigError('formal_reserve_unproven')
    if lifecycle_axes.review_group(state, work_ref) is None:
        if observation['work_spec_ref'] != registered['work_spec_ref']:
            raise ConfigError('formal_reserve_unproven')
    else:
        reader.require_review_resolved(store, state, actual, registration)
    return actual


def _build_first_pin(bundle, request, decision, snapshot):
    from agent_coop import project_pin
    identity = copy.deepcopy(request.get('candidate_identity'))
    artifacts = project_pin._artifacts(bundle, identity)
    return project_pin._build_pin(bundle, request, decision, snapshot, identity, artifacts)


def resolve_formal_pin_context(store, state, request, *, controller_check):
    from agent_coop import goal_authorization, work_dispatch
    from agent_coop.store_transactions import validate_attempt_pin_issue_request
    validate_attempt_pin_issue_request(request)
    if not callable(controller_check):
        raise ConfigError('trusted_controller_required')
    work_ref = contracts._text(request['work_ref_or_package_id'])
    registered = work_dispatch.read_registered_work(store, state, work_ref)
    spec = registered['work_spec']
    if spec['execution_kind'] != 'model':
        raise ConfigError('formal_pin_not_model')
    registration = reader.signed_envelope(registered['registration_record'])
    _owner()._verify_mode(store, state, registration, controller_check)
    claim = _owner()._formal_claim(state, request, spec)
    reserve = _owner()._reserve_for_registration(state, registration, claim)
    actual = _owner()._formal_reserved_spec(
        store, state, reserve, registered, registration, work_ref, request)
    context = reader.document(reserve)['observation']['goal_context']
    if goal_authorization.currentness(state, store.root, context['goal_id']) != 'ok':
        raise ConfigError('goal_source_not_current')
    bundle = reader.current_bundle(store, state, actual)
    snapshot = _owner()._formal_snapshot(
        state, work_ref, registered, reserve, actual, bundle,
        request['candidate_identity'], store=store)
    decision = _owner()._formal_decision(bundle, actual, request, snapshot, work_ref)
    pin = _owner()._build_first_pin(bundle, request, decision, snapshot)
    return {'bundle': bundle, 'trusted_observation_set': snapshot,
            'selection_decision': decision, 'pin': pin}


def require_begin(store, state, step, goal_context):
    from agent_coop import work_dispatch
    work_ref = 'step:' + step
    _owner().require_current_mode(store, state, work_ref)
    kind = work_dispatch.read_registered_work(store, state, work_ref)['work_spec']['execution_kind']
    if kind == 'review_control':
        if goal_context is None:
            raise ConfigError('goal_context_missing')
        if goal_context.get('work_ref') != work_ref or goal_context.get('action') != 'dispatch':
            raise ConfigError('goal_context_mismatch')
        return copy.deepcopy(goal_context)
    active = []
    for row in reader.project_rows(state, 'permit'):
        if reader.document(row).get('work_ref') != work_ref:
            continue
        observation = reader.document(row)['observation']
        claim = reader.claim(state, observation['claim_id'])
        if claim['occupancy'] == 'held' and claim['epoch'] == observation['epoch']:
            active.append(observation)
    if len(active) != 1:
        raise ConfigError('formal_permit_unproven')
    derived = active[0]['goal_context']
    if derived.get('work_ref') != work_ref:
        raise ConfigError('goal_context_mismatch')
    if goal_context is not None:
        if (not isinstance(goal_context, dict) or goal_context.get('work_ref') != work_ref or
                goal_context.get('action') != 'dispatch'):
            raise ConfigError('goal_context_mismatch')
        for key in ('goal_id', 'project_id', 'binding_digest'):
            if key in derived and goal_context.get(key) != derived.get(key):
                raise ConfigError('goal_context_mismatch')
    return copy.deepcopy(derived)


def read_execution_receipt(store, execution_receipt_digest):
    receipt = reader.read_execution_receipt(store, execution_receipt_digest)
    from agent_coop import project_delivery_recovery as delivery
    delivery.guard_typed_receipt(store, receipt)
    from agent_coop import output_schema
    output_schema.require_receipt(store, receipt)
    return receipt
