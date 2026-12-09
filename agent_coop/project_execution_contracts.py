"""Closed execution DTOs and compatibility exports; no file IO."""
import copy
from agent_coop.authority_guard import ConfigError
from agent_coop import project_execution_schemas as _schemas
from agent_coop import project_execution_validators as _validators

# Include private helpers, which are part of the legacy import surface.
for _module in (_schemas, _validators):
    for _name, _value in vars(_module).items():
        if not _name.startswith('__') and _name not in ('sys', '_owner'):
            globals()[_name] = _value


def _lc_frame(request, axis, schema, *, mode=False):
    _mapping(request, LC_KEYS)
    if request['schema'] != schema or request['axis'] != axis:
        raise ConfigError('schema_unknown')
    work_ref = _text(request['work_ref'])
    if mode:
        if (not work_ref.startswith('project:') or not work_ref.endswith(':execution')
                or len(work_ref) <= len('project:') + len(':execution')):
            raise ConfigError('type_invalid')
    elif not work_ref.startswith('step:'):
        raise ConfigError('type_invalid')
    parent = request['parent_work_ref']
    if parent is not None:
        parent = _text(parent)
    evidence = request['evidence_refs']
    return {'schema': schema, 'idempotency_key': _text(request['idempotency_key']),
            'receipt_id': _text(request['receipt_id']), 'work_ref': work_ref,
            'axis': axis, 'source': _text(request['source']), 'parent_work_ref': parent,
            'evidence_refs': [] if evidence is None else _refs(evidence)}


def _settings_frame(request):
    _mapping(request, LC_KEYS)
    if request['schema'] != REGISTRATION_SCHEMA or request['axis'] != 'work_dispatch':
        raise ConfigError('schema_unknown')
    work_ref = _text(request['work_ref'])
    if not (work_ref.startswith('project:') and work_ref.endswith(':settings')
            and len(work_ref) > len('project:') + len(':settings')):
        raise ConfigError('type_invalid')
    if request['parent_work_ref'] is not None:
        raise ConfigError('type_invalid')
    evidence = request['evidence_refs']
    return {'schema': REGISTRATION_SCHEMA, 'idempotency_key': _text(request['idempotency_key']),
            'receipt_id': _text(request['receipt_id']), 'work_ref': work_ref,
            'axis': 'work_dispatch', 'source': _text(request['source']),
            'parent_work_ref': None, 'evidence_refs': [] if evidence is None else _refs(evidence)}


def validate_registration_request(request):
    raw = request.get('observation') if isinstance(request, dict) else None
    if isinstance(raw, dict) and raw.get('operation') == SETTINGS_SUCCESSOR_OPERATION:
        frame = _settings_frame(request)
        from agent_coop import project_settings_successor
        frame['observation'] = copy.deepcopy(project_settings_successor.validate_observation(raw))
        if frame['work_ref'] != 'project:' + frame['observation']['project_id'] + ':settings':
            raise ConfigError('work_ref_mismatch')
        return copy.deepcopy(frame)
    frame = _lc_frame(request, 'work_dispatch', REGISTRATION_SCHEMA, mode=True)
    raw = request['observation']
    if isinstance(raw, dict) and raw.get('operation') == AMEND_OPERATION:
        frame['observation'] = copy.deepcopy(_amend_observation(raw))
        return copy.deepcopy(frame)
    _mapping(raw, REG_OBS_KEYS)
    if raw['operation'] != 'register':
        raise ConfigError('type_invalid')
    refs = _refs(raw['work_spec_refs'])
    if not refs:
        raise ConfigError('type_invalid')
    if len({item['path'] for item in refs}) != len(refs):
        raise ConfigError('identity_conflict')
    frame['observation'] = {'operation': 'register', 'work_spec_refs': refs,
        'pipeline_policy_ref': _ref(raw['pipeline_policy_ref']),
        'goal_context': _goal_context(raw['goal_context']),
        'authority_ref': _ref(raw['authority_ref']), 'source_use_ref': _ref(raw['source_use_ref']),
        'grant_ref': _ref(raw['grant_ref'])}
    return copy.deepcopy(frame)


def _capture(value):
    _mapping(value, CAPTURE_KEYS)
    eof = value['reader_eof']
    if (not isinstance(eof, dict) or set(eof) != {'stdout', 'stderr'}
            or type(eof['stdout']) is not bool or type(eof['stderr']) is not bool):
        raise ConfigError('type_invalid')
    failure = value['failure']
    if failure is not None:
        failure = _text(failure)
    return {'reader_eof': {'stdout': eof['stdout'], 'stderr': eof['stderr']},
            'drained': _bool(value['drained']), 'failure': failure,
            'stdout_ref': _ref(value['stdout_ref']), 'stderr_ref': _ref(value['stderr_ref']),
            'stdout_sha256': _digest(value['stdout_sha256']),
            'stderr_sha256': _digest(value['stderr_sha256']), 'utf8_valid': _bool(value['utf8_valid'])}


def _stop_observation(obs, operation):
    _mapping(obs, frozenset('operation permit_record_digest start_record_digest claim_id epoch attempt_id previous_stop_record_digest stop_observation_digest capture producer_binding execution_snapshot'.split()))
    previous = obs['previous_stop_record_digest']
    if operation == 'stop':
        if previous is not None:
            raise ConfigError('type_invalid')
    else:
        previous = _digest(previous)
    return {'operation': operation, 'permit_record_digest': _digest(obs['permit_record_digest']),
            'start_record_digest': _digest(obs['start_record_digest']),
            'claim_id': _text(obs['claim_id']), 'epoch': _revision(obs['epoch']),
            'attempt_id': _text(obs['attempt_id']), 'previous_stop_record_digest': previous,
            'stop_observation_digest': _digest(obs['stop_observation_digest']),
            'capture': _capture(obs['capture']), 'producer_binding': _code(obs['producer_binding']),
            'execution_snapshot': validate_execution_snapshot(obs['execution_snapshot'])}


def _abort_observation(obs):
    _mapping(obs, ABORT_OBS_KEYS)
    if obs['reason'] not in ('reservation_not_started', 'formal_pin_unpermitted'):
        raise ConfigError('type_invalid')
    return {'operation': ABORT_OPERATION,
        'registration_record_digest': _digest(obs['registration_record_digest']),
        'reservation_record_digest': _digest(obs['reservation_record_digest']),
        'work_spec_ref': _ref(obs['work_spec_ref']), 'attempt_id': _text(obs['attempt_id']),
        'claim_id': _text(obs['claim_id']), 'epoch': _revision(obs['epoch']),
        'expected_claim_record_digest': _digest(obs['expected_claim_record_digest']),
        'goal_context': _goal_context(obs['goal_context']), 'authority_ref': _ref(obs['authority_ref']),
        'source_use_ref': _ref(obs['source_use_ref']), 'grant_ref': _ref(obs['grant_ref']),
        'reason': obs['reason']}


def _amend_observation(obs):
    _mapping(obs, AMEND_OBS_KEYS)
    return {'operation': AMEND_OPERATION, 'successors': _successors(obs['successors']),
            'pipeline_policy_ref': _ref(obs['pipeline_policy_ref']),
            'goal_context': _goal_context(obs['goal_context']),
            'authority_ref': _ref(obs['authority_ref']),
            'source_use_ref': _ref(obs['source_use_ref']), 'grant_ref': _ref(obs['grant_ref'])}


def _recovery_observation(value, operation, actions, keys):
    _mapping(value, keys)
    if value['operation'] != operation or value['action'] not in actions:
        raise ConfigError('type_invalid')
    previous = value['previous_recovery_digest']
    if value['action'] == 'authorize':
        if previous is not None:
            raise ConfigError('type_invalid')
    else:
        previous = _digest(previous)
    result = {'operation': operation, 'action': value['action'], 'previous_recovery_digest': previous}
    for key in keys - set(result):
        item = value[key]
        if key == 'verification_result_ref':
            if value['action'] == 'authorize':
                if item is not None:
                    raise ConfigError('type_invalid')
                result[key] = None
            else:
                result[key] = _ref(item)
        elif key == 'output_snapshot_refs':
            result[key] = _refs(item)
            if not result[key]:
                raise ConfigError('type_invalid')
        elif key == 'goal_context':
            result[key] = _goal_context(item)
        elif key == 'archive_producer_binding':
            result[key] = _code(item)
        elif key in ('epoch', 'failed_revision'):
            result[key] = _revision(item)
        elif key.endswith('_digest'):
            result[key] = _digest(item)
        elif key.endswith('_ref'):
            result[key] = _ref(item)
        else:
            result[key] = _text(item, _MAX_PATH) if key == 'result_path' else _text(item)
    return result


def validate_delivery_recovery_observation(value):
    return _recovery_observation(value, DELIVERY_RECOVERY_OPERATION,
                                 DELIVERY_RECOVERY_ACTIONS, DELIVERY_RECOVERY_OBS_KEYS)


def validate_verification_recovery_observation(value):
    return _recovery_observation(value, VERIFICATION_RECOVERY_OPERATION,
                                 VERIFICATION_RECOVERY_ACTIONS, VERIFICATION_RECOVERY_OBS_KEYS)


def validate_verification_retry_observation(value):
    return _recovery_observation(value, RETRY_VERIFICATION_OPERATION,
                                 RETRY_VERIFICATION_ACTIONS, RETRY_VERIFICATION_OBS_KEYS)


def _observation(obs):
    if not isinstance(obs, dict):
        raise ConfigError('type_invalid')
    operation = obs.get('operation')
    if operation == ABORT_OPERATION:
        return _abort_observation(obs)
    if operation == VERIFICATION_RECOVERY_OPERATION:
        return validate_verification_recovery_observation(obs)
    if operation == RETRY_VERIFICATION_OPERATION:
        return validate_verification_retry_observation(obs)
    if operation == 'recover_prestart':
        from agent_coop import project_execution_recovery as recovery
        return recovery.validate_observation(obs)
    if operation == DELIVERY_RECOVERY_OPERATION:
        return validate_delivery_recovery_observation(obs)
    if operation in ('stop', 'reconcile'):
        return _stop_observation(obs, operation)
    if operation == 'reserve':
        _mapping(obs, frozenset('operation registration_record_digest work_spec_ref attempt_id role_instance_id execution_root_ref goal_context'.split()))
        return {'operation': operation,
            'registration_record_digest': _digest(obs['registration_record_digest']),
            'work_spec_ref': _ref(obs['work_spec_ref']), 'attempt_id': _text(obs['attempt_id']),
            'role_instance_id': None if obs['role_instance_id'] is None else _text(obs['role_instance_id']),
            'execution_root_ref': validate_execution_root_ref(obs['execution_root_ref']),
            'goal_context': _goal_context(obs['goal_context'])}
    if operation == 'permit':
        _mapping(obs, frozenset('operation reservation_record_digest claim_id epoch pin_digest launch_manifest_ref goal_context'.split()))
        return {'operation': operation, 'reservation_record_digest': _digest(obs['reservation_record_digest']),
            'claim_id': _text(obs['claim_id']), 'epoch': _revision(obs['epoch']),
            'pin_digest': None if obs['pin_digest'] is None else _digest(obs['pin_digest']),
            'launch_manifest_ref': _ref(obs['launch_manifest_ref']), 'goal_context': _goal_context(obs['goal_context'])}
    if operation == 'start':
        _mapping(obs, frozenset('operation permit_record_digest claim_id epoch goal_context'.split()))
        return {'operation': operation, 'permit_record_digest': _digest(obs['permit_record_digest']),
            'claim_id': _text(obs['claim_id']), 'epoch': _revision(obs['epoch']),
            'goal_context': _goal_context(obs['goal_context'])}
    if operation == 'release':
        _mapping(obs, frozenset('operation permit_record_digest claim_id epoch attempt_id execution_receipt_digest reason'.split()))
        if obs['reason'] != 'original_process_stopped':
            raise ConfigError('type_invalid')
        return {'operation': operation, 'permit_record_digest': _digest(obs['permit_record_digest']),
            'claim_id': _text(obs['claim_id']), 'epoch': _revision(obs['epoch']),
            'attempt_id': _text(obs['attempt_id']),
            'execution_receipt_digest': _digest(obs['execution_receipt_digest']), 'reason': 'original_process_stopped'}
    raise ConfigError('type_invalid')


def validate_execution_request(request):
    frame = _lc_frame(request, 'project_execution', EXECUTION_SCHEMA)
    frame['observation'] = copy.deepcopy(_observation(request['observation']))
    return copy.deepcopy(frame)


__all__ = [
    'validate_work_spec', 'validate_registration_request', 'validate_execution_request',
    'validate_launch_manifest', 'validate_execution_snapshot', 'validate_execution_root_ref',
    'WORK_SPEC_SCHEMA', 'REGISTRATION_SCHEMA', 'EXECUTION_SCHEMA', 'LAUNCH_MANIFEST_SCHEMA',
    'SNAPSHOT_SCHEMA', 'ABORT_OPERATION', 'AMEND_OPERATION', 'AMENDABLE_FIELDS',
    'SETTINGS_SUCCESSOR_OPERATION', 'SETTINGS_SUCCESSOR_OBS_KEYS',
    'DELIVERY_RECOVERY_OPERATION', 'DELIVERY_RECOVERY_ACTIONS', 'DELIVERY_RECOVERY_OBS_KEYS',
    'validate_delivery_recovery_observation', 'VERIFICATION_RECOVERY_OPERATION',
    'VERIFICATION_RECOVERY_ACTIONS', 'VERIFICATION_RECOVERY_OBS_KEYS',
    'validate_verification_recovery_observation', 'RETRY_VERIFICATION_OPERATION',
    'RETRY_VERIFICATION_ACTIONS', 'RETRY_VERIFICATION_OBS_KEYS',
    'validate_verification_retry_observation', 'RECOVERY_CONSUME_OPERATIONS',
    'validate_verification_retry_observation', 'validate_amendment_specs']
