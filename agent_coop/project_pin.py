"""PC-1 项目 pin: original probe producer and compatibility facade."""
import copy
import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from agent_coop.lifecycle_axes import digest as _digest, mapping as _mapping, text as _text
from agent_coop.store import canonical_digest
from agent_coop import project_pin_validation as _validation

AXIS = 'project_pin_probe'
REQUEST_SCHEMA = 'project-pin-probe-request/1'
AUTHORITY_AXIS = 'project_pin_authority'
RESERVATION_AXIS = 'project_pin_reservation'
PIN_SCHEMA = 'attempt-pin/2'
ISSUE_SCHEMA = 'attempt-pin-issue-request/1'
OBSERVATION_KEYS = frozenset({'authority_record_digest', 'goal_context', 'probe_request_digest', 'evidence_record_digest', 'observation_record_digest', 'capture_ref', 'producer_binding'})
_REF_KEYS = frozenset({'path', 'sha256'})
_BINDING_KEYS = frozenset({'path', 'sha256', 'code_sha256'})
_PROVENANCE_KEYS = frozenset({'mode', 'claim_id', 'lease_epoch', 'manual_dispatch_record_id', 'manual_dispatch_record_digest'})
_ARTIFACTS = ('executable', 'entry', 'package', 'config', 'agent_artifact')
_GOAL_KEYS = frozenset({'goal_id', 'project_id', 'binding_digest', 'work_ref', 'action'})
_STAMP = '%Y-%m-%dT%H:%M:%SZ'

_file_ref = _validation._file_ref
_binding = _validation._binding
_loads = _validation._loads
_by_digest = _validation._by_digest
_by_ref = _validation._by_ref
validate_observation = _validation.validate_observation
_require_product_request = _validation._require_product_request
_read_bundle = _validation._read_bundle
_authority = _validation._authority
_check_authority = _validation._check_authority
_claim = _validation._claim
_reservation_context = _validation._reservation_context
_snapshot = _validation._snapshot
_artifacts = _validation._artifacts
_build_pin = _validation._build_pin
_controller_proof = _validation._controller_proof

def _probe_row(state, work_ref):
    rows = (state.get('data') or {}).get('lifecycle_receipts', [])
    matches = [row for row in rows if isinstance(row, dict)
               and isinstance(row.get('document'), dict)
               and row['document'].get('axis') == AXIS
               and row['document'].get('work_ref') == work_ref]
    if not matches:
        raise ValueError('project_pin_probe_unavailable')
    return max(matches, key=lambda item: item.get('store_revision') or 0)

def resolve_context(store, state, request, *, controller_check=None):
    return _validation.resolve_context(store, state, request,
                                       controller_check=controller_check)

def _delivery(proc, actual, work_ref):
    from agent_coop import process_observation, runtime, runtime_capture
    from agent_coop.paths import canonical_absolute
    if not runtime_capture.is_original_delivery(proc, actual):
        raise ValueError('capture_not_original_delivery')
    if actual.reader_eof != {'stdout': True, 'stderr': True} or not actual.drained or actual.failure is not None or not actual.utf8_valid:
        raise ValueError('capture_not_complete')
    for ref, digest in ((_file_ref(actual.stdout_ref), actual.stdout_sha256), (_file_ref(actual.stderr_ref), actual.stderr_sha256)):
        data = Path(ref['path']).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest or digest != ref['sha256']:
            raise ValueError('capture_bytes_unproven')
    observed = process_observation.observe_original(proc)
    if observed.creation_time_status != 'observed' or observed.identity_error is not None:
        raise ValueError('capture_process_identity_unproven')
    seal_path = Path(actual.stdout_ref['path']).parent / runtime.SEAL_NAME
    data = Path(seal_path).read_bytes()
    seal = _loads(data)
    if not isinstance(seal, dict) or seal.get('schema') != runtime.SEAL_SCHEMA or seal.get('stdout_sha256') != actual.stdout_sha256 or seal.get('work_ref') != work_ref:
        raise ValueError('capture_seal_unproven')
    return {'path': canonical_absolute(str(seal_path)), 'sha256': hashlib.sha256(data).hexdigest()}

def _producer_binding():
    from agent_coop import resource_policy
    return resource_policy.controller_binding(record_original_probe)

def _probe_request(goal_context, authority_row, probe_request, capture_ref, evidence, observed):
    identity = 'project-pin-probe:' + canonical_digest(probe_request)
    value = {'authority_record_digest': authority_row['record_digest'], 'goal_context': copy.deepcopy(goal_context), 'probe_request_digest': canonical_digest(probe_request), 'evidence_record_digest': evidence['record_digest'], 'observation_record_digest': observed['record_digest'], 'capture_ref': copy.deepcopy(capture_ref), 'producer_binding': _producer_binding()}
    validate_observation(value)
    return {'schema': REQUEST_SCHEMA, 'idempotency_key': identity, 'receipt_id': identity, 'work_ref': goal_context['work_ref'], 'axis': AXIS, 'source': authority_row['document']['source'], 'parent_work_ref': None, 'evidence_refs': [], 'observation': value}

def _append_receipt(state, next_revision, request):
    from agent_coop import store_lifecycle
    document = {key: copy.deepcopy(request[key]) for key in ('receipt_id', 'work_ref', 'axis', 'source', 'parent_work_ref', 'evidence_refs', 'observation')}
    rows = state.setdefault('data', {}).setdefault('lifecycle_receipts', [])
    for row in rows:
        if isinstance(row, dict) and row.get('idempotency_key') == request['idempotency_key']:
            if row.get('request_digest') != canonical_digest(request):
                raise ValueError('project_pin_probe_replay_conflict')
            return row
    envelope = store_lifecycle._envelope(document, request['idempotency_key'], canonical_digest(request), next_revision)
    rows.append(envelope)
    return envelope

def record_original_probe(store, request, proc, actual, *, expected_revision, goal_context, controller_check):
    """Consume the original Popen and ActualCapture from the delivery callback."""
    from agent_coop import goal_authorization, store_probe
    store_probe._validate_probe_request(request, expected_revision)
    goal_context = copy.deepcopy(goal_context)
    if not isinstance(goal_context, dict) or _GOAL_KEYS - set(goal_context) or goal_context['action'] != 'claim':
        raise ValueError('goal_context_invalid')
    work_ref = goal_context['work_ref']
    capture_ref = _delivery(proc, actual, work_ref)
    if not callable(controller_check):
        raise ValueError('trusted project pin controller required')
    result_box = {}
    def apply(state, next_revision):
        from agent_coop import store_probe as probe_owner
        authority, observation, row = _authority(state)
        _check_authority(authority, observation, goal_context['project_id'], goal_context['binding_digest'], None, work_ref, 'observe')
        if authority.get('producer_binding') != _producer_binding():
            raise ValueError('project_pin_producer_binding_drift')
        action = goal_authorization.require_action(store, state, goal_context)
        _controller_proof(store, state, request, goal_context, authority, observation, action['goal_record_digest'], controller_check, 'observe')
        dirty, result = probe_owner._apply_probe(request, expected_revision, state, next_revision)
        if not dirty:
            return False, result
        capabilities, observations = probe_owner._load_carriers(state)
        evidence = _by_ref(capabilities, request['evidence_document']['evidence_id'])
        observed = _by_ref(observations, request['observation_document']['observation_id'])
        if evidence is None or observed is None:
            raise ValueError('project_pin_probe_append_unproven')
        receipt = _probe_request(goal_context, row, request, capture_ref, evidence, observed)
        envelope = _append_receipt(state, next_revision, receipt)
        result_box.update({'schema': 'store-managed-write-result/1', 'decision': 'appended', 'code': 'project_pin_probe_appended', 'collection': 'lifecycle_receipts', 'item_digest': envelope['record_digest'], 'request_digest': canonical_digest(receipt), 'store_revision': next_revision})
        return True, result_box
    return copy.deepcopy(store._mutate_managed(apply))

def issue_and_close(store, request, *, expected_revision, controller_check):
    from agent_coop.store_transactions import validate_attempt_pin_issue_request
    validate_attempt_pin_issue_request(request)
    if not callable(controller_check):
        raise ValueError('trusted project pin controller required')
    try:
        from agent_coop.store_transactions import issue_attempt_pin_transaction
        result = issue_attempt_pin_transaction(store, request, expected_revision=expected_revision, controller_check=controller_check)
    except Exception as error:
        _advance(store, request)
        return _rejected_result(store, request, error)
    if result.get('decision') in ('appended', 'idempotent'):
        return result
    _advance(store, request)
    return result

def _rejected_result(store, request, error):
    code = getattr(error, 'code', None) or str(error) or 'project_pin_issue_rejected'
    try:
        revision = store.read()['revision']
    except Exception:
        revision = None
    return {'schema': 'store-managed-write-result/1', 'decision': 'rejected', 'code': code, 'collection': 'attempt_pins', 'item_digest': None, 'request_digest': canonical_digest(request), 'store_revision': revision}

def _advance(store, request):
    from agent_coop import project_pin_reservation
    try:
        state = store.read()
        claim = _claim(state, request)
        _reservation_context(state, request, request['work_ref_or_package_id'], claim)
        return project_pin_reservation.advance_exit(store, state, reason='issue_rejected', claim_id=claim['claim_id'])
    except Exception:
        return None

__all__ = ['AXIS', 'REQUEST_SCHEMA', 'validate_observation', 'resolve_context', 'record_original_probe', 'issue_and_close']
