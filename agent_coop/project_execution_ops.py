"""Lifecycle validation and claim operations for project_execution."""
import copy

from agent_coop import project_execution_contracts as contracts
from agent_coop import project_execution_custody as custody
from agent_coop import project_execution_read as reader
from agent_coop import resource_policy, store_claim
from agent_coop.authority_guard import ConfigError
from agent_coop.paths import canonical_absolute
from agent_coop.store import canonical_digest


def _owner():
    import importlib
    return importlib.import_module('agent_coop.project_execution')


def _registration(state, digest):
    row = reader.signed_envelope(reader.by_digest(state, digest))
    if reader.document(row).get('axis') != 'work_dispatch':
        raise ConfigError('registration_unproven')
    return row


def _check_chain(state, request, base, work_spec=None):
    from agent_coop import lifecycle_axes
    work_ref = request['work_ref']
    if work_spec is not None and work_ref != work_spec['work_ref']:
        raise ConfigError('work_ref_mismatch')
    group = lifecycle_axes.review_group(state, work_ref)
    expected = group['parent'] if group else None
    if request['parent_work_ref'] != expected:
        raise ConfigError('parent_mismatch')
    if base is not None and (base.get('work_ref') != work_ref or
            base.get('parent_work_ref') != request['parent_work_ref']):
        raise ConfigError('parent_chain_mismatch')


def _require_effective_registration(store, state, registration, work_spec, observation):
    from agent_coop import work_dispatch
    leaf = work_dispatch.read_registered_work(store, state, work_spec['work_ref'])
    if leaf['registration_record']['record_digest'] != registration['record_digest']:
        raise ConfigError('registration_not_effective_leaf')


def _reserve_for_permit(state, observation):
    reserve = reader.execution_op(state, observation['reservation_record_digest'], 'reserve')
    reserved = reader.document(reserve)['observation']
    work_spec = reader.validated(reserved['work_spec_ref'], contracts.validate_work_spec,
                                 'work_spec_invalid')
    claim_row = reader.claim(state, observation['claim_id'])
    if claim_row['epoch'] != observation['epoch']:
        raise ConfigError('claim_epoch_mismatch')
    if claim_row['work_ref'] != work_spec['work_ref']:
        raise ConfigError('claim_work_ref_mismatch')
    if claim_row['request_digest'] != reserve['request_digest']:
        raise ConfigError('claim_reservation_mismatch')
    registration = _owner()._registration(state, reserved['registration_record_digest'])
    return reserved, work_spec, registration, reader.document(reserve)


def _verify_mode(store, state, registration_row, controller_check=None):
    from agent_coop import work_dispatch
    value = reader.document(registration_row)
    request = {'schema': contracts.REGISTRATION_SCHEMA,
               'idempotency_key': registration_row['idempotency_key'], **value}
    normalized = contracts.validate_registration_request(request)
    if canonical_digest(normalized) != registration_row['request_digest']:
        raise ConfigError('registration_unproven')
    observation = normalized['observation']
    authority_ref = contracts._ref(observation['authority_ref'])
    authority = work_dispatch._load_authority(authority_ref)
    source_use_ref = contracts._ref(observation['source_use_ref'])
    work_dispatch._load_source_use(source_use_ref, authority_ref, authority,
                                   observation['operation'])
    grant_ref = contracts._ref(observation['grant_ref'])
    grant = work_dispatch._load_grant(grant_ref, authority_ref, source_use_ref, authority)
    preimage = copy.deepcopy(normalized)
    preimage['observation'].pop('grant_ref', None)
    if grant['expected_revision'] != registration_row['store_revision'] - 1:
        raise ConfigError('registration_unproven')
    if grant['request_preimage'] != preimage:
        raise ConfigError('registration_unproven')
    _owner()._verify_registration_specs(observation, authority)
    return authority


def _verify_registration_specs(observation, authority):
    if observation['operation'] == contracts.SETTINGS_SUCCESSOR_OPERATION:
        raise ConfigError('registration_unproven')
    if observation['operation'] == contracts.AMEND_OPERATION:
        for item in observation['successors']:
            previous = reader.validated(item['previous_work_spec_ref'],
                                        contracts.validate_work_spec, 'work_spec_invalid')
            successor = reader.validated(item['successor_work_spec_ref'],
                                         contracts.validate_work_spec, 'work_spec_invalid')
            contracts.validate_amendment_specs(previous, successor)
            if successor['execution_root_ref']['binding_digest'] != authority['binding_digest']:
                raise ConfigError('execution_root_mismatch')
        return
    for ref in observation['work_spec_refs']:
        spec = reader.validated(ref, contracts.validate_work_spec, 'work_spec_invalid')
        if spec['execution_root_ref']['binding_digest'] != authority['binding_digest']:
            raise ConfigError('execution_root_mismatch')


def _reserve_claim(state, observation, request, next_revision):
    spec = reader.validated(observation['work_spec_ref'], contracts.validate_work_spec,
                            'work_spec_invalid')
    work_ref = contracts._text(spec['work_ref'])
    data = state.setdefault('data', {})
    rows = data.setdefault('claims', [])
    if not isinstance(rows, list):
        raise ConfigError('claim_invalid')
    held = [r for r in rows if isinstance(r, dict) and r.get('occupancy') == 'held']
    if any(r.get('work_ref') == work_ref for r in held):
        raise ConfigError('claim_occupancy_conflict')
    if held:
        code = store_claim.held_group_conflict(
            state, [r.get('work_ref') for r in held] + [work_ref])
        if code is not None:
            raise ConfigError(code)
    epoch = max((r.get('epoch', 0) for r in rows
                 if isinstance(r, dict) and r.get('work_ref') == work_ref), default=0) + 1
    digest = canonical_digest(request)
    rows.append(store_claim.new_pin_claim_row(
        digest, work_ref, next_revision, epoch, 'project-execution:reserve:' + digest))
    data['claims'] = rows


def _require_manifest(store, state, observation, reserved, work_spec):
    manifest = reader.validated(observation['launch_manifest_ref'],
                                contracts.validate_launch_manifest, 'launch_manifest_invalid')
    custody.host_binding(manifest)
    custody.verify_git_root(store, state, work_spec, manifest['cwd'])
    custody.verify_pre_head(manifest)
    if manifest['resolved_work_spec_ref'] != reserved['work_spec_ref']:
        raise ConfigError('manifest_work_spec_mismatch')
    if manifest['cwd'] != work_spec['execution_root_ref'].get('workspace_root'):
        raise ConfigError('manifest_root_mismatch')
    if manifest['input_bundle_ref'] != work_spec['input_bundle_ref']:
        raise ConfigError('manifest_input_mismatch')
    kind = manifest['execution_kind']
    if kind in ('verification_command', 'review_control'):
        if observation['pin_digest'] is not None:
            raise ConfigError('pin_digest_forbidden')
        if manifest['resolved_profile_digest'] is not None:
            raise ConfigError('model_profile_forbidden')
    elif kind == 'model':
        reader.find_pin(state, contracts._digest(observation['pin_digest']))
        if manifest['resolved_profile_digest'] is None:
            raise ConfigError('resolved_profile_required')
    else:
        raise ConfigError('execution_kind_invalid')
    return manifest


def _require_start(store, state, request, observation):
    permit = reader.execution_op(state, observation['permit_record_digest'], 'permit')
    permit_doc = reader.document(permit)
    permitted = permit_doc['observation']
    if (observation['claim_id'] != permitted['claim_id'] or
            observation['epoch'] != permitted['epoch']):
        raise ConfigError('claim_epoch_mismatch')
    claim_row = reader.claim(state, observation['claim_id'])
    if claim_row['occupancy'] != 'held':
        raise ConfigError('claim_not_held')
    if claim_row['epoch'] != observation['epoch']:
        raise ConfigError('claim_epoch_mismatch')
    _owner()._check_chain(state, request, permit_doc)
    from agent_coop import project_settings, work_dispatch
    spec = work_dispatch.read_registered_work(store, state, request['work_ref'])['work_spec']
    project_settings.require_settings(state, [spec])
    return permit


def _previous_stop(state, digest, claim_id):
    if digest is None:
        raise ConfigError('previous_stop_unproven')
    value = reader.document(reader.by_digest(state, digest))
    observation = value.get('observation')
    if (value.get('axis') != _owner().AXIS or not isinstance(observation, dict) or
            observation.get('operation') not in _owner().STOP_OPERATIONS or
            observation.get('claim_id') != claim_id):
        raise ConfigError('previous_stop_unproven')
    return observation


def _require_stop(state, request, observation, operation, next_revision):
    start = reader.execution_op(state, observation['start_record_digest'], 'start')
    start_doc = reader.document(start)
    started = start_doc['observation']
    if (observation['claim_id'] != started['claim_id'] or
            observation['epoch'] != started['epoch'] or
            observation['permit_record_digest'] != started['permit_record_digest']):
        raise ConfigError('execution_receipt_unproven')
    _owner()._check_chain(state, request, start_doc)
    reader.native_stop(state, observation['stop_observation_digest'], pending_revision=next_revision)
    producer = (custody.record_original_reconcile if operation == 'reconcile'
                else custody.record_original_stop)
    if observation['producer_binding'] != resource_policy.controller_binding(producer):
        raise ConfigError('producer_binding_mismatch')
    previous = observation['previous_stop_record_digest']
    if operation == 'stop':
        if previous is not None:
            raise ConfigError('stop_predecessor_forbidden')
    else:
        _owner()._previous_stop(state, previous, observation['claim_id'])


def _require_release(state, request, observation, next_revision):
    value = reader.document(reader.signed_envelope(
        reader.by_digest(state, observation['execution_receipt_digest'])))
    stopped = value.get('observation')
    if (value.get('axis') != _owner().AXIS or not isinstance(stopped, dict) or
            stopped.get('operation') not in _owner().STOP_OPERATIONS):
        raise ConfigError('execution_receipt_unproven')
    if stopped['claim_id'] != observation['claim_id'] or stopped['epoch'] != observation['epoch']:
        raise ConfigError('claim_epoch_mismatch')
    _owner()._check_chain(state, request, value)
    _owner()._require_release_history(state, request, observation, stopped)
    capture = contracts._capture(stopped['capture'])
    from agent_coop import execution_capture
    native = reader.native_stop(state, stopped['stop_observation_digest'],
                                pending_revision=next_revision)
    if not execution_capture.release_complete(capture, native['observation']):
        raise ConfigError('capture_incomplete')
    custody.verify_raw(capture)
    claim = reader.claim(state, observation['claim_id'])
    if claim['occupancy'] != 'held' or claim['epoch'] != observation['epoch']:
        raise ConfigError('claim_release_unproven')


def _require_release_history(state, request, observation, stopped):
    permit = reader.execution_op(state, observation['permit_record_digest'], 'permit')
    permitted = reader.document(permit)['observation']
    reserved, spec, registration, reserve_doc = _owner()._reserve_for_permit(state, permitted)
    _owner()._verify_mode(None, state, registration)
    _owner()._check_chain(state, request, reserve_doc, spec)
    if (stopped['permit_record_digest'] != permit['record_digest'] or
            stopped['attempt_id'] != observation['attempt_id'] or
            reserved['attempt_id'] != observation['attempt_id'] or
            reserved['role_instance_id'] != spec['role_instance_id'] or
            permitted['claim_id'] != observation['claim_id'] or
            permitted['epoch'] != observation['epoch']):
        raise ConfigError('claim_release_unproven')
    from agent_coop import lifecycle_axes
    if lifecycle_axes.review_group(state, request['work_ref']) is None:
        _owner()._registration_contains_spec(
            registration, reserved['work_spec_ref'], request['work_ref'])


def _abort_preimage(request):
    preimage = copy.deepcopy(request)
    preimage['observation'].pop('grant_ref', None)
    return preimage


def _abort_reserved(state, observation, work_spec, request):
    reserve = reader.execution_op(state, observation['reservation_record_digest'], 'reserve')
    reserved = reader.document(reserve)['observation']
    for key, error in (('registration_record_digest', 'reservation_registration_mismatch'),
                       ('work_spec_ref', 'reservation_work_spec_mismatch'),
                       ('attempt_id', 'reservation_attempt_mismatch')):
        if reserved[key] != observation[key]:
            raise ConfigError(error)
    if reserved['role_instance_id'] != work_spec['role_instance_id']:
        raise ConfigError('reservation_role_mismatch')
    if reserved['execution_root_ref'] != work_spec['execution_root_ref']:
        raise ConfigError('reservation_root_mismatch')
    if reader.document(reserve).get('work_ref') != request['work_ref']:
        raise ConfigError('reservation_work_ref_mismatch')
    return reserve


def _abort_claim(state, observation, request, reserve):
    claim = reader.claim(state, observation['claim_id'])
    if claim['occupancy'] != 'held':
        raise ConfigError('claim_not_held')
    if claim['start_intent'] != 'not_started' or 'start_permit' in claim:
        raise ConfigError('claim_started')
    if claim['epoch'] != observation['epoch']:
        raise ConfigError('claim_epoch_mismatch')
    if claim['record_digest'] != observation['expected_claim_record_digest']:
        raise ConfigError('claim_record_mismatch')
    if claim['work_ref'] != request['work_ref']:
        raise ConfigError('claim_work_ref_mismatch')
    if claim['request_digest'] != reserve['request_digest']:
        raise ConfigError('claim_reservation_mismatch')
    return claim


# The remaining abort and retry helpers are implemented in the reader module to
# keep each module within the physical-line limit.  They are still re-exported
# by the owner under their original names.
from agent_coop.project_execution_readers import (
    _require_abort_unstarted, _require_abort_goal, _registration_contains_spec,
    _authorize_abort, _release_not_started_claim, _abort_reservation,
    _require_retry_successor)
