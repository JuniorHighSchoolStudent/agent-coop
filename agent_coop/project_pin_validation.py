"""Validation and attempt-pin context resolution for project_pin."""
import copy
import json

from agent_coop.lifecycle_axes import digest as _digest, mapping as _mapping, text as _text
from agent_coop.store import canonical_digest

REF_KEYS = frozenset({'path', 'sha256'})
BINDING_KEYS = frozenset({'path', 'sha256', 'code_sha256'})
PROVENANCE_KEYS = frozenset({'mode', 'claim_id', 'lease_epoch', 'manual_dispatch_record_id', 'manual_dispatch_record_digest'})
ARTIFACTS = ('executable', 'entry', 'package', 'config', 'agent_artifact')
GOAL_KEYS = frozenset({'goal_id', 'project_id', 'binding_digest', 'work_ref', 'action'})
OBSERVATION_KEYS = frozenset({'authority_record_digest', 'goal_context', 'probe_request_digest', 'evidence_record_digest', 'observation_record_digest', 'capture_ref', 'producer_binding'})
ISSUE_SCHEMA = 'attempt-pin-issue-request/1'
PIN_SCHEMA = 'attempt-pin/2'
AXIS = 'project_pin_probe'
AUTHORITY_AXIS = 'project_pin_authority'
RESERVATION_AXIS = 'project_pin_reservation'


def _file_ref(value):
    _mapping(value, REF_KEYS)
    return {'path': _text(value['path']), 'sha256': _digest(value['sha256'])}

def _binding(value):
    _mapping(value, BINDING_KEYS)
    return {'path': _text(value['path']), 'sha256': _digest(value['sha256']), 'code_sha256': _digest(value['code_sha256'])}

def _loads(data):
    def reject(value):
        raise ValueError('non-finite number rejected')
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate key rejected')
            result[key] = value
        return result
    return json.loads(data, parse_constant=reject, object_pairs_hook=pairs)

def _by_digest(rows, digest):
    return next((row for row in rows if isinstance(row, dict) and row.get('record_digest') == digest), None)

def _by_ref(rows, identity):
    for row in rows:
        document = row.get('document') if isinstance(row, dict) else None
        if not isinstance(document, dict):
            continue
        key = 'evidence_id' if 'evidence_id' in document else 'observation_id'
        if document.get(key) == identity:
            return row
    return None

def validate_observation(value):
    _mapping(value, OBSERVATION_KEYS)
    for key in ('authority_record_digest', 'probe_request_digest', 'evidence_record_digest', 'observation_record_digest'):
        _digest(value[key])
    _file_ref(value['capture_ref'])
    _binding(value['producer_binding'])
    context = value['goal_context']
    if not isinstance(context, dict) or GOAL_KEYS - set(context):
        raise ValueError('goal_context_invalid')
    _text(context['goal_id'])
    _text(context['project_id'])
    _digest(context['binding_digest'])
    _text(context['work_ref'])
    if context['action'] != 'claim':
        raise ValueError('goal_context_invalid')
    return copy.deepcopy(value)

def _require_product_request(request):
    from agent_coop.store_transactions import validate_attempt_pin_issue_request
    validate_attempt_pin_issue_request(request)
    if request['schema'] != ISSUE_SCHEMA or request['subject_kind'] != 'work_ref' or request['evidence_category'] != 'product_select_candidate' or request['product_selector_failure_digest'] is not None:
        raise ValueError('product_pin_request_invalid')
    provenance = _mapping(request['dispatch_provenance'], PROVENANCE_KEYS)
    _text(provenance['claim_id'])
    epoch = provenance['lease_epoch']
    if provenance['mode'] != 'product' or isinstance(epoch, bool) or type(epoch) is not int or epoch < 1 or provenance['manual_dispatch_record_id'] is not None or provenance['manual_dispatch_record_digest'] is not None:
        raise ValueError('dispatch_provenance_mode_inconsistent')

def _read_json(ref):
    from agent_coop import resource_policy
    return _loads(resource_policy.read_ref(_file_ref(ref)))

def _read_bundle(store, state, request):
    from agent_coop import profile_launch_policy
    readback = store.read_admitted_binding_bundle(project_id=request['project_id'], binding_digest=request['binding_digest'])
    if readback.get('observed_revision') != state['revision'] or readback.get('project_id') != request['project_id'] or readback.get('binding_digest') != request['binding_digest']:
        raise ValueError('binding_not_current')
    bundle = readback['bundle']
    verdict = profile_launch_policy.validate_admitted_bundle(bundle)
    if verdict.get('decision') != 'match':
        raise ValueError(verdict.get('code') or 'bundle_not_admitted')
    return copy.deepcopy(bundle)

def _authority(state):
    from agent_coop import project_pin_authority
    row = project_pin_authority.latest_row(state)
    if not isinstance(row, dict) or not isinstance(row.get('document'), dict):
        raise ValueError('project_pin_authority_unavailable')
    document, observation = row['document'], row['document'].get('observation')
    if document.get('axis') != AUTHORITY_AXIS or not isinstance(observation, dict) or observation.get('operation') != 'adopt':
        raise ValueError('project_pin_authority_inactive')
    value = observation.get('authority')
    if not isinstance(value, dict) or value.get('schema') != 'project-pin-authority/1':
        raise ValueError('project_pin_authority_invalid')
    if project_pin_authority.current_authority(state) is None:
        raise ValueError('project_pin_authority_inactive')
    return copy.deepcopy(value), dict(copy.deepcopy(observation), _row_digest=row['record_digest']), row

def _check_authority(value, observation, project_id, binding_digest, role_instance_id, work_ref, operation):
    if value.get('purpose') != 'readonly_pin_only' or value.get('project_id') != project_id or value.get('binding_digest') != binding_digest:
        raise ValueError('project_pin_authority_binding_mismatch')
    if value.get('author_id') == value.get('receiver_id'):
        raise ValueError('project_pin_authority_not_independent')
    if work_ref not in (value.get('work_refs') or ()):
        raise ValueError('project_pin_authority_work_ref_mismatch')
    if role_instance_id is not None and role_instance_id not in (value.get('role_instance_ids') or ()):
        raise ValueError('project_pin_authority_role_mismatch')
    if _read_json(observation['authority_ref']) != value:
        raise ValueError('project_pin_authority_ref_drift')
    source_use = _read_json(observation['source_use_ref'])
    if source_use.get('schema') != 'Root-project-pin-source-use/1' or source_use.get('decision') != 'ADMIT_EXACT_PROJECT_PIN_METADATA' or source_use.get('receiver_id') != value.get('receiver_id') or operation not in (source_use.get('allowed_operations') or ()):
        raise ValueError('project_pin_source_use_unavailable')

def _claim(state, request):
    from agent_coop import store_claim
    loaded = store_claim._claim_rows(state)
    if loaded is None:
        raise ValueError('claim_record_unverifiable')
    provenance = request['dispatch_provenance']
    matches = [row for row in loaded[1] if row['claim_id'] == provenance['claim_id']]
    if len(matches) != 1:
        raise ValueError('claim_unproven')
    claim = matches[0]
    if claim['occupancy'] != 'held' or claim['start_intent'] != 'not_started' or 'start_permit' in claim or claim['epoch'] != provenance['lease_epoch'] or claim['work_ref'] != request['work_ref_or_package_id']:
        raise ValueError('claim_not_pin_only')
    return claim

def _reservation_context(state, request, work_ref, claim):
    rows = (state.get('data') or {}).get('lifecycle_receipts', [])
    matches = []
    for row in rows:
        document = row.get('document') if isinstance(row, dict) else None
        if not isinstance(document, dict) or document.get('axis') != RESERVATION_AXIS:
            continue
        observation = document.get('observation')
        if not isinstance(observation, dict) or observation.get('operation') != 'reserve':
            continue
        if row.get('request_digest') == claim['request_digest'] and claim['idempotency_key'] == 'pc-pin:' + row['idempotency_key'] and observation.get('attempt_id') == request['attempt_id'] and observation.get('role_instance_id') == request['role_instance_id'] and document.get('work_ref') == work_ref:
            matches.append(row)
    if not matches:
        raise ValueError('project_pin_reservation_unavailable')
    row = max(matches, key=lambda item: item.get('store_revision') or 0)
    context = row['document']['observation'].get('goal_context')
    if not isinstance(context, dict):
        raise ValueError('project_pin_reservation_goal_context_invalid')
    return row, copy.deepcopy(context)

def _snapshot(state, probe_row):
    from datetime import datetime, timezone
    from agent_coop import profile_launch_evidence, store_probe
    observation = probe_row['document']['observation']
    capabilities, observations = store_probe._load_carriers(state)
    evidence = _by_digest(capabilities, observation['evidence_record_digest'])
    observed = _by_digest(observations, observation['observation_record_digest'])
    if evidence is None or observed is None:
        raise ValueError('project_pin_probe_record_unavailable')
    if evidence['request_digest'] != observation['probe_request_digest'] or observed['request_digest'] != observation['probe_request_digest']:
        raise ValueError('project_pin_probe_provenance_mismatch')
    recorded_at = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    if observed['document'].get('recorded_at', '') > recorded_at or evidence['document'].get('recorded_at', '') > recorded_at:
        raise ValueError('observation_clock_reversed')
    snapshot = {'recorded_at': recorded_at, 'trigger_kind': 'probe', 'trigger_digest': probe_row['record_digest'], 'observations': [copy.deepcopy(observed['document'])], 'capability_evidence_records': [copy.deepcopy(evidence['document'])]}
    if profile_launch_evidence.snapshot_integrity_code(snapshot) is not None:
        raise ValueError('trusted_observation_set_invalid')
    return snapshot

def _artifacts(bundle, identity):
    from agent_coop import resource_policy
    config = bundle['global_config']
    identities = [item for item in config.get('runtime_identities') or () if item.get('id') == identity['runtime_identity_id']]
    if len(identities) != 1 or identities[0].get('identity_status') != 'launchable':
        raise ValueError('runtime_identity_unproven')
    profiles = [item for item in config.get('runtime_profiles') or () if item.get('id') == identity['runtime_profile_id']]
    if len(profiles) != 1 or profiles[0].get('runtime_identity_id') != identity['runtime_identity_id']:
        raise ValueError('runtime_profile_unproven')
    artifacts = {}
    for name in ARTIFACTS:
        ref = _file_ref(identities[0].get(name))
        resource_policy.read_ref(ref)
        artifacts[name] = ref
    return artifacts

def _build_pin(bundle, request, decision, snapshot, identity, artifacts):
    from agent_coop import profile_launch_pin, profile_launch_policy, profile_launch_selection
    policy = profile_launch_policy.resolve_assignment(bundle, request['role_instance_id'])
    if 'selection_policy_id' not in policy:
        raise ValueError(policy.get('code') or 'selection_policy_unavailable')
    pin = {'schema': PIN_SCHEMA, 'attempt_id': request['attempt_id'], 'project_id': request['project_id'], 'role_instance_id': request['role_instance_id'], 'config_revision': bundle['global_config']['config_revision'], 'config_digest': bundle['global_config_digest'], 'binding_digest': bundle['binding_digest'], 'role_spec_digest': bundle['role_spec_digest'], 'assignment_digest': bundle['assignment_digest'], 'selection_policy_id': policy['selection_policy_id'], 'selection_policy_digest': policy['selection_policy_digest'], 'trusted_observation_set_digest': profile_launch_selection._set_digest(snapshot), 'consumed_observation_reevaluation_key': decision['consumed_observation_reevaluation_key'], 'selection_decision_digest': canonical_digest(decision), 'candidate_identity': identity, 'artifact_digests': artifacts, 'dispatch_provenance': {'mode': 'product', 'claim_id': request['dispatch_provenance']['claim_id'], 'lease_epoch': request['dispatch_provenance']['lease_epoch'], 'manual_dispatch_record_id': None, 'manual_dispatch_record_digest': None}, 'session': {'dispatch_session_id': 'dispatch:' + __import__('uuid').uuid4().hex, 'runtime_session_id': 'unknown'}, 'evidence_category': 'product_select_candidate'}
    code = profile_launch_pin.artifact_names_code(pin) or profile_launch_pin.pin_shape_code(pin) or profile_launch_pin.pin_value_code(bundle, pin)
    if code is not None:
        raise ValueError(code)
    return pin

def _controller_proof(store, state, request, context, authority, observation, goal_record_digest, controller_check, operation):
    from agent_coop import resource_policy, project_pin_authority
    from agent_coop.paths import canonical_absolute
    if not callable(controller_check):
        raise ValueError('trusted project pin controller required')
    if resource_policy.controller_binding(controller_check) != authority['controller_binding']:
        raise ValueError('project_pin_controller_binding_drift')
    subject = {'axis': 'project_pin_probe' if operation == 'observe' else 'project_pin', 'root': canonical_absolute(store.root), 'project_id': context['project_id'], 'binding_digest': context['binding_digest'], 'operation': operation, 'revision': state['revision'], 'config_digest': state['config_digest'], 'request_digest': canonical_digest(request), 'origin_authority_ref': observation['origin_authority_ref'], 'authority_ref': observation['authority_ref'], 'source_use_ref': observation['source_use_ref'], 'grant_ref': observation['grant_ref'], 'authority_record_digest': observation['_row_digest'], 'goal_record_digest': goal_record_digest}
    proof = controller_check(subject['axis'], subject)
    project_pin_authority._verify_proof(proof, subject, authority, observation['authority_ref'], observation['origin_authority_ref'], observation['source_use_ref'], observation['grant_ref'])
    return proof

def resolve_context(store, state, request, *, controller_check=None):
    from agent_coop import goal_authorization, goal_scope, profile_launch_selection
    from agent_coop import project_pin as owner
    _require_product_request(request)
    work_ref = request['work_ref_or_package_id']
    bundle = _read_bundle(store, state, request)
    authority, observation, row = _authority(state)
    _check_authority(authority, observation, request['project_id'], request['binding_digest'], request['role_instance_id'], work_ref, 'pin')
    claim = _claim(state, request)
    _reservation, goal_context = _reservation_context(state, request, work_ref, claim)
    goal_authorization.require_action(store, state, goal_context)
    try:
        probe_row = owner._probe_row(state, work_ref)
    except ValueError:
        from agent_coop import project_pin_retained
        snapshot = project_pin_retained.retained_snapshot(state, work_ref, row, goal_context, authority)
    else:
        probe = probe_row['document']['observation']
        if probe.get('authority_record_digest') != row['record_digest']:
            raise ValueError('project_pin_probe_authority_stale')
        if probe.get('producer_binding') != authority.get('producer_binding'):
            raise ValueError('project_pin_probe_producer_mismatch')
        snapshot = owner._snapshot(state, probe_row)
    decision = profile_launch_selection.evaluate_selection_snapshot(bundle, request['role_instance_id'], {'subject_kind': request['subject_kind'], 'work_ref_or_package_id': work_ref}, snapshot)
    if decision.get('schema') != 'selection-decision/1' or decision.get('decision_code') != 'candidate_selected':
        raise ValueError(decision.get('code') or decision.get('decision_code') or 'candidate_not_selected')
    identity = request.get('candidate_identity')
    if not isinstance(identity, dict) or canonical_digest(identity) != decision['selected_candidate_digest']:
        raise ValueError('candidate_identity_not_selected')
    pin = _build_pin(bundle, request, decision, snapshot, copy.deepcopy(identity), _artifacts(bundle, identity))
    goal_row = goal_scope.latest_row(state, goal_context['goal_id'])
    if goal_row is None:
        raise ValueError('goal_record_unavailable')
    _controller_proof(store, state, request, request, authority, observation, goal_row['record_digest'], controller_check, 'pin')
    return {'bundle': bundle, 'trusted_observation_set': snapshot, 'selection_decision': decision, 'pin': pin}
