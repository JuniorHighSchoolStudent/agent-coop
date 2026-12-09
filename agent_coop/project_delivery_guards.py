"""Delivery recovery chain, authority, and successor guards."""
from agent_coop.authority_guard import ConfigError
OPERATION = 'recover_delivery'

def _rows(state):
    rows = (state.get('data') or {}).get('lifecycle_receipts') or []
    if not isinstance(rows, list):
        raise ConfigError('recovery_receipt_unproven')
    return rows

def _document(row):
    from agent_coop import project_execution_read as reader
    return reader.document(row)

def _check_no_conflict(state, work_ref):
    from agent_coop import reconciliation
    claims = (state.get('data') or {}).get('claims') or []
    if any(isinstance(row, dict) and row.get('occupancy') == 'held' for row in claims):
        raise ConfigError('recovery_held_conflict')
    loaded = reconciliation._registry(state)
    if loaded is None:
        raise ConfigError('reconciliation_unproven')
    if any(row.get('spawn') is not None and row.get('stop') is None for row in loaded[1]):
        raise ConfigError('recovery_process_seen')
    step = work_ref[len('step:'):]
    if any(item.get('status') == 'failed' and item.get('name') != step for item in state.get('steps') or []):
        raise ConfigError('recovery_failed_conflict')

def _subject(observation):
    ref = observation.get('work_spec_ref')
    spec = (ref.get('path'), ref.get('sha256')) if isinstance(ref, dict) else ref
    return (spec, observation.get('attempt_id'), observation.get('failed_revision'), observation.get('unknown_record_digest'), observation.get('permit_record_digest'))

def _guard_authorize(state, work_ref, observation):
    subject = _subject(observation)
    for row in _rows(state):
        document = _document(row)
        other = document.get('observation') or {}
        if document.get('work_ref') == work_ref and other.get('operation') == OPERATION and other.get('action') == 'authorize' and _subject(other) == subject:
            raise ConfigError('recovery_duplicate_authorize')

def _verify_gate(store, state, request, observation, controller_check):
    from agent_coop import resource_policy, work_dispatch
    from agent_coop.paths import canonical_absolute
    from agent_coop.store import canonical_digest
    if not callable(controller_check):
        raise ConfigError('trusted_controller_required')
    authority = work_dispatch._load_authority(observation['authority_ref'])
    if canonical_absolute(store.root) != canonical_absolute(authority['root']):
        raise ConfigError('authority_root_mismatch')
    if resource_policy.controller_binding(controller_check) != authority['controller_binding']:
        raise ConfigError('controller_binding_drift')
    grant = work_dispatch._load_grant(observation['grant_ref'], observation['authority_ref'], observation['source_use_ref'], authority)
    if grant['expected_revision'] != state['revision']:
        raise ConfigError('recovery_grant_revision')
    preimage = __import__('copy').deepcopy(request)
    preimage['observation'].pop('grant_ref', None)
    if grant['request_preimage'] != preimage:
        raise ConfigError('recovery_grant_preimage')
    subject = {'axis': 'work_dispatch', 'root': canonical_absolute(store.root), 'project_id': authority['project_id'], 'binding_digest': authority['binding_digest'], 'operation': OPERATION, 'revision': grant['expected_revision'], 'config_digest': state['config_digest'], 'request_digest': canonical_digest(request), 'origin_authority_ref': authority['origin_authority_ref'], 'authority_ref': observation['authority_ref'], 'source_use_ref': observation['source_use_ref'], 'grant_ref': observation['grant_ref'], 'request_preimage': preimage}
    work_dispatch._verify_proof(controller_check('work_dispatch', subject), subject, authority, observation['source_use_ref'], observation['grant_ref'])

def _same_subject(authorize, consume):
    for key in authorize:
        if key in ('action', 'previous_recovery_digest', 'grant_ref'):
            continue
        if authorize[key] != consume.get(key):
            return False
    return True

def _chain_groups(state, work_ref):
    authorize, consume = [], []
    for row in _rows(state):
        document = _document(row)
        observation = document.get('observation') or {}
        if document.get('work_ref') != work_ref or observation.get('operation') != OPERATION:
            continue
        if observation.get('action') == 'authorize':
            authorize.append(row)
        elif observation.get('action') == 'consume':
            consume.append(row)
    if not authorize and not consume:
        return []
    subjects = [_subject(_document(row)['observation']) for row in authorize]
    if len(set(subjects)) != len(subjects):
        raise ConfigError('recovery_chain_duplicate_subject')
    groups, used = [], set()
    for row in authorize:
        observation = _document(row)['observation']
        matches = [item for item in consume if _document(item)['observation'].get('previous_recovery_digest') == row['record_digest']]
        if len(matches) > 1:
            raise ConfigError('recovery_chain_fork')
        if matches:
            used.add(matches[0]['record_digest'])
            if not _same_subject(observation, _document(matches[0])['observation']):
                raise ConfigError('recovery_chain_mismatch')
            groups.append({'revision': row.get('store_revision') or 0, 'chain': _document(matches[0])['observation']})
        else:
            groups.append({'revision': row.get('store_revision') or 0, 'chain': None})
    if any(item['record_digest'] not in used for item in consume):
        raise ConfigError('recovery_chain_orphan')
    groups.sort(key=lambda group: group['revision'])
    return groups

def _latest_chain(state, work_ref):
    groups = _chain_groups(state, work_ref)
    if not groups:
        return None
    if groups[-1]['chain'] is None:
        raise ConfigError('recovery_not_consumed')
    return groups[-1]['chain']

def _history_chain(state, work_ref, attempt_id):
    groups = _chain_groups(state, work_ref)
    matches = [group['chain'] for group in groups if group['chain'] is not None and group['chain']['successor_attempt_id'] == attempt_id]
    if len(matches) > 1:
        raise ConfigError('recovery_chain_ambiguous')
    return matches[0] if matches else None

def _verify_frozen_outputs(chain):
    from agent_coop import resource_policy
    refs = chain['output_snapshot_refs']
    if not refs:
        raise ConfigError('recovery_output_snapshot_mismatch')
    for ref in refs:
        resource_policy.read_ref(ref)

def require_reserve_successor(store, state, request, observation):
    chain = _latest_chain(state, request['work_ref'])
    if chain is None:
        return
    if observation['attempt_id'] != chain['successor_attempt_id']:
        raise ConfigError('recovery_successor_attempt')
    if observation['work_spec_ref'] != chain['work_spec_ref']:
        raise ConfigError('recovery_successor_spec')
    _verify_frozen_outputs(chain)

def require_permit_successor(store, state, request, observation, work_spec, manifest):
    chain = _latest_chain(state, request['work_ref'])
    if chain is None:
        return
    from agent_coop import adapters, project_execution_read as reader, profile_launch_compile, profile_launch_runtime
    from agent_coop import project_execution_contracts as contracts, resource_policy
    if manifest['session_id'] != chain['successor_session_id']:
        raise ConfigError('recovery_successor_session')
    if manifest['prompt_ref'] != chain['successor_prompt_ref']:
        raise ConfigError('recovery_successor_prompt_ref')
    if manifest['resolved_work_spec_ref'] != chain['work_spec_ref']:
        raise ConfigError('recovery_successor_spec')
    text = resource_policy.read_ref(manifest['prompt_ref']).decode('utf-8')
    if not adapters.native_json_request(text):
        raise ConfigError('recovery_successor_prompt')
    pin = reader.find_pin(state, contracts._digest(observation['pin_digest']))
    bundle = reader.current_bundle(store, state, work_spec)
    resolved = profile_launch_compile.compile_launch(bundle, pin, work_spec['execution_root_ref'])
    if manifest['resolved_profile_digest'] != resolved['profile_digest']:
        raise ConfigError('recovery_successor_profile')
    legacy = profile_launch_runtime.legacy_from_pin(bundle, pin, resolved, work_spec, environment_spec_ref=manifest['environment_spec_ref'])
    expected = adapters.command(legacy, text, manifest['session_id'])
    if list(manifest['argv']) != list(expected):
        raise ConfigError('recovery_successor_argv')
    _verify_frozen_outputs(chain)

def guard_typed_receipt(store, receipt):
    from agent_coop import adapters, project_execution, resource_policy
    document = receipt.get('document') if isinstance(receipt, dict) else None
    if not isinstance(document, dict):
        raise ConfigError('execution_receipt_unproven')
    observation = document.get('observation') or {}
    chain = _history_chain(store.read(), document.get('work_ref'), observation.get('attempt_id'))
    if chain is None:
        return
    permit = project_execution.read_permit(store, observation['permit_record_digest'])
    profile = project_execution.read_model_profile(store, observation['permit_record_digest'])
    session_id = permit['launch_manifest']['session_id']
    raw = resource_policy.read_ref(observation['capture']['stdout_ref'])
    try:
        parsed = adapters.parse(profile, raw.decode('utf-8'), session_id)
    except (UnicodeDecodeError, TypeError, ValueError) as error:
        raise ConfigError('recovery_successor_parse') from error
    if not isinstance(parsed, dict):
        raise ConfigError('recovery_successor_parse')
    tools = set()
    for item in parsed.get('observed_tool_calls') or []:
        name = item if isinstance(item, str) else (item.get('name') if isinstance(item, dict) else None)
        if isinstance(name, str):
            tools.add(name)
    if {'Write', 'Edit'} & tools:
        raise ConfigError('recovery_successor_write_edit')
    if list(observation['execution_snapshot']['artifact_refs']) != list(chain['output_snapshot_refs']):
        raise ConfigError('recovery_successor_output_drift')
    _verify_frozen_outputs(chain)

__all__ = ['require_reserve_successor', 'require_permit_successor', 'guard_typed_receipt']
