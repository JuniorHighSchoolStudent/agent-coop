"""Compatibility owner for the project execution lifecycle.

The reducer and controller-bound entry points remain defined here.  Lifecycle
validation and formal-pin readers live in the two adjacent implementation
modules, but are re-exported for existing callers and patch sites.
"""
import copy

from agent_coop import (profile_launch_runtime as bridge,
                        project_execution_custody as custody,
                        project_execution_read as reader, resource_policy,
                        store_claim)
from agent_coop import project_execution_contracts as contracts
from agent_coop.authority_guard import ConfigError
from agent_coop.paths import canonical_absolute
from agent_coop.store import canonical_digest

AXIS = 'project_execution'
REQUEST_SCHEMA = contracts.EXECUTION_SCHEMA
SNAPSHOT_SCHEMA = contracts.SNAPSHOT_SCHEMA
STOP_OPERATIONS = reader.STOP_OPERATIONS
RECOVER = 'recover_prestart'
DELIVERY = contracts.DELIVERY_RECOVERY_OPERATION
VERIFICATION = contracts.VERIFICATION_RECOVERY_OPERATION
RETRY = contracts.RETRY_VERIFICATION_OPERATION
OPERATIONS = frozenset({
    'reserve', 'permit', 'start', 'stop', 'reconcile', 'release', RECOVER,
    DELIVERY, VERIFICATION, RETRY, contracts.ABORT_OPERATION})

# Explicit imports retain private names as well as the historical public API.
from agent_coop.project_execution_ops import (
    _registration, _check_chain, _require_effective_registration,
    _reserve_for_permit, _verify_mode, _verify_registration_specs,
    _reserve_claim, _require_manifest, _require_start, _previous_stop,
    _require_stop, _require_release, _require_release_history,
    _abort_preimage, _abort_reserved, _abort_claim, _require_abort_unstarted,
    _require_abort_goal, _registration_contains_spec, _authorize_abort,
    _release_not_started_claim, _abort_reservation, _require_retry_successor)
from agent_coop.project_execution_readers import (
    _row_by_digest, _formal_snapshot, _formal_decision, _formal_claim,
    _reserve_for_registration, _formal_reserved_spec, _build_first_pin,
    resolve_formal_pin_context, require_begin, read_execution_receipt)
from agent_coop.profile_launch_runtime import read_model_profile
from agent_coop.project_execution_custody import ProjectExecutionCustody
from agent_coop.project_execution_read import (
    read_native_stop, read_permit, read_pipeline_policy,
    resolve_registered_work, review_origin)


def record_original_stop(*args, **kwargs):
    return custody.record_original_stop(*args, **kwargs)


def record_original_reconcile(*args, **kwargs):
    return custody.record_original_reconcile(*args, **kwargs)


def require_current_mode(store, state, work_ref):
    """Recheck registration, bundle, goal and settings before execution."""
    from agent_coop import goal_authorization, project_settings, work_dispatch
    registered = work_dispatch.read_registered_work(store, state, work_ref)
    registration = reader.signed_envelope(registered['registration_record'])
    observation = reader.document(registration)['observation']
    gate = work_dispatch.ProjectExecutionGate(
        observation['authority_ref'], observation['source_use_ref'])
    _verify_mode(store, state, registration, gate)
    reader.current_bundle(store, state, registered['work_spec'])
    context = observation['goal_context']
    if goal_authorization.currentness(
            state, store.root, context['goal_id']) != 'ok':
        raise ConfigError('goal_source_not_current')
    project_settings.require_settings(state, [registered['work_spec']])
    return True


def apply_receipt(store, state, next_revision, request, controller_check):
    """Reduce a project-execution receipt in the existing LC transaction."""
    normalized = contracts.validate_execution_request(request)
    observation = normalized['observation']
    operation = observation['operation']
    if operation not in OPERATIONS:
        raise ConfigError('type_invalid')
    if operation == contracts.ABORT_OPERATION:
        return _abort_reservation(store, state, next_revision, request,
                                  observation, controller_check)
    if operation == 'reserve':
        registration = _registration(
            state, observation['registration_record_digest'])
        _verify_mode(store, state, registration, controller_check)
        work_spec = reader.validated(
            observation['work_spec_ref'], contracts.validate_work_spec,
            'work_spec_invalid')
        _check_chain(state, normalized, None, work_spec)
        _require_effective_registration(
            store, state, registration, work_spec, observation)
        reader.require_review_resolved(store, state, work_spec, registration)
        from agent_coop import project_delivery_recovery as delivery
        delivery.require_reserve_successor(store, state, normalized, observation)
        _require_retry_successor(
            state, normalized['work_ref'], observation['work_spec_ref'],
            observation['attempt_id'])
        _reserve_claim(state, observation, request, next_revision)
    elif operation == 'permit':
        reserved, work_spec, registration, reserve_doc = _reserve_for_permit(
            state, observation)
        _verify_mode(store, state, registration, controller_check)
        from agent_coop import project_settings
        project_settings.require_settings(state, [work_spec])
        _check_chain(state, normalized, reserve_doc, work_spec)
        manifest = _require_manifest(store, state, observation, reserved, work_spec)
        reader.require_review_resolved(store, state, work_spec, registration)
        from agent_coop import project_delivery_recovery as delivery
        delivery.require_permit_successor(
            store, state, normalized, observation, work_spec, manifest)
        _require_retry_successor(
            state, normalized['work_ref'], reserved['work_spec_ref'],
            reserved['attempt_id'], manifest)
    elif operation == 'start':
        _require_start(store, state, normalized, observation)
    elif operation == RECOVER:
        from agent_coop import project_execution_recovery as recovery
        return recovery.apply_receipt(
            store, state, next_revision, request, controller_check)
    elif operation == DELIVERY:
        from agent_coop import project_delivery_recovery as delivery
        return delivery.apply_receipt(
            store, state, next_revision, request, controller_check)
    elif operation == VERIFICATION:
        from agent_coop import verification_recovery
        return verification_recovery.apply_receipt(
            store, state, next_revision, request, controller_check)
    elif operation == RETRY:
        from agent_coop import verification_retry
        return verification_retry.apply_receipt(
            store, state, next_revision, request, controller_check)
    elif operation in STOP_OPERATIONS:
        _require_stop(state, normalized, observation, operation, next_revision)
    else:
        _require_release(state, normalized, observation, next_revision)
    return None


__all__ = [
    'AXIS', 'REQUEST_SCHEMA', 'SNAPSHOT_SCHEMA', 'ProjectExecutionCustody',
    'apply_receipt', 'read_execution_receipt', 'read_model_profile',
    'read_native_stop', 'read_permit', 'read_pipeline_policy',
    'record_original_reconcile', 'record_original_stop',
    'require_current_mode', 'require_begin', 'resolve_formal_pin_context',
    'resolve_registered_work', 'review_origin']
