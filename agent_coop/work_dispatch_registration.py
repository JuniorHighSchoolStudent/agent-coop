"""Registration and signed work chain helpers."""
import copy

from agent_coop.authority_guard import ConfigError
from agent_coop.store import canonical_digest
from agent_coop.paths import canonical_absolute
from agent_coop import project_execution_contracts as contracts


def _wd():
    import importlib
    return importlib.import_module('agent_coop.work_dispatch')


def _check_child_binding(store, state, authority, children):
    readback = store.read_admitted_binding_bundle(
        project_id=authority['project_id'],
        binding_digest=authority['binding_digest'])
    if (readback.get('observed_revision') != state['revision']
            or readback.get('project_id') != authority['project_id']
            or readback.get('binding_digest') != authority['binding_digest']):
        raise ConfigError('binding_not_current')
    bundle = readback['bundle']
    roles = {item.get('role_instance_id') for item in bundle['role_spec'].get('role_instances', [])}
    permissions = {item.get('id'): item for item in bundle['global_config'].get('permission_sets', [])}
    grants = {}
    for entry in bundle['assignment'].get('entries', []):
        refs = (entry.get('allowed_constraint_refs') or {}).get('permission_set_ids') or ()
        grants.setdefault(entry.get('role_instance_id'), set()).update(refs)
    for item in children:
        role = item['role_instance_id']
        permission = permissions.get(item['permission_set_id'])
        if role not in roles:
            raise ConfigError('child_role_unassigned')
        if permission is None or item['permission_set_id'] not in grants.get(role, set()):
            raise ConfigError('child_permission_unassigned')
        if (list(permission.get('permission_grants') or ()) != ['read']
                or permission.get('write_files')
                or permission.get('subagents') is not False):
            raise ConfigError('child_permission_not_readonly')


def _wd_rows(state):
    owner = _wd()
    data = state.get('data') if isinstance(state, dict) else None
    rows = data.get('lifecycle_receipts') if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ConfigError('work_not_registered')
    return [row for row in rows if isinstance(row, dict)
            and isinstance(row.get('document'), dict)
            and row['document'].get('axis') == owner.AXIS]


def _validated_wd_rows(state):
    owner = _wd()
    return [(row, owner._validated_envelope(row)) for row in owner._wd_rows(state)]


def _chain_leaves(state):
    owner = _wd()
    by_work, amendments = {}, []
    for row, normalized in owner._validated_wd_rows(state):
        observation = normalized['observation']
        if observation['operation'] == contracts.SETTINGS_SUCCESSOR_OPERATION:
            continue
        if observation['operation'] == contracts.AMEND_OPERATION:
            amendments.extend((row, item, observation['pipeline_policy_ref'])
                              for item in observation['successors'])
            continue
        project, seen = None, set()
        for ref in observation['work_spec_refs']:
            spec = owner._read_spec(ref)
            work = spec['work_ref']
            if work in seen:
                raise ConfigError('duplicate_work_ref')
            seen.add(work)
            if project is None:
                project = spec['project_id']
            elif spec['project_id'] != project:
                raise ConfigError('project_mismatch')
            if work in by_work:
                raise ConfigError('duplicate_registration')
            if normalized['work_ref'] != 'project:' + project + ':execution':
                raise ConfigError('work_ref_mismatch')
            by_work[work] = {'record_digest': row['record_digest'], 'spec_ref': ref,
                             'policy_ref': observation['pipeline_policy_ref'], 'row': row}
    following = {}
    for arow, item, policy in amendments:
        following.setdefault(item['previous_registration_record_digest'], []).append(
            (arow, item, policy))
    for work, leaf in list(by_work.items()):
        seen, current = set(), dict(leaf)
        while True:
            if current['record_digest'] in seen:
                raise ConfigError('amendment_cycle')
            seen.add(current['record_digest'])
            candidates = [entry for entry in following.get(current['record_digest'], [])
                          if entry[1]['work_ref'] == work]
            if not candidates:
                break
            if len(candidates) > 1:
                raise ConfigError('amendment_fork')
            arow, item, policy = candidates[0]
            if item['previous_work_spec_ref'] != current['spec_ref']:
                raise ConfigError('amendment_chain_mismatch')
            current = {'record_digest': arow['record_digest'],
                       'spec_ref': item['successor_work_spec_ref'],
                       'policy_ref': policy, 'row': arow}
        by_work[work] = current
    return by_work


def _amendment_preimage(request):
    preimage = copy.deepcopy(request)
    preimage['observation'].pop('grant_ref', None)
    return preimage


def _policy_target_key(ref):
    return (ref['path'], ref['sha256'])


def _policy_cohort(leaves, policy, policy_ref):
    owner = _wd()
    author = policy['author_work_ref']
    derived = list(policy['review_work_refs'])
    check_ids = {check['check_id'] for check in policy['verification_checks']}
    future = policy['successor_work_ref']
    if author not in leaves or any(work not in leaves for work in derived):
        raise ConfigError('amend_policy_cohort')
    parents, verifiers = [], []
    for work, leaf in leaves.items():
        if owner._policy_target_key(leaf['policy_ref']) != owner._policy_target_key(policy_ref):
            continue
        spec = owner._read_spec(leaf['spec_ref'])
        kind = spec.get('execution_kind')
        if kind == 'review_control':
            children = {child['work_ref'] for child in spec.get('review_children') or []}
            if children == set(derived):
                parents.append(work)
        elif work not in (author, future) and kind == 'verification_command':
            if spec.get('verification_check_id') in check_ids:
                verifiers.append(work)
    if len(parents) != 1 or len(verifiers) != 1:
        raise ConfigError('amend_policy_cohort')
    return {author, verifiers[0], parents[0], *derived}


def _retry_read():
    from agent_coop import verification_retry_read as read
    return read


def _same_anchor(left, right):
    return contracts._ref(left) == contracts._ref(right)


def _require_consumed_match(obs, item, successor, old_policy, new_policy):
    owner = _wd()
    if (not isinstance(obs, dict)
            or obs.get('operation') != contracts.RETRY_VERIFICATION_OPERATION
            or obs.get('action') != 'consume'):
        raise ConfigError('retry_consume_unproven')
    if (not owner._same_anchor(obs['successor_work_spec_ref'], item['successor_work_spec_ref'])
            or not owner._same_anchor(obs['work_spec_ref'], item['previous_work_spec_ref'])
            or not owner._same_anchor(obs['previous_policy_ref'], old_policy)
            or not owner._same_anchor(obs['successor_policy_ref'], new_policy)):
        raise ConfigError('retry_consume_mismatch')
    manifest = contracts.validate_launch_manifest(owner._read_json(obs['successor_manifest_ref']))
    if (successor['execution_kind'] != 'verification_command'
            or manifest['resolved_work_spec_ref'] != item['successor_work_spec_ref']
            or manifest['input_bundle_ref'] != successor['input_bundle_ref']
            or obs['new_attempt_id'] == obs['old_attempt_id']
            or manifest['session_id'] != obs['new_session_id']
            or manifest['prompt_ref'] != obs['new_prompt_ref']):
        raise ConfigError('retry_consume_mismatch')


def _guard_amend_item(store, state, work, item, successor, old_policy, new_policy):
    owner = _wd()
    read = owner._retry_read()
    same_spec = owner._same_anchor(item['previous_work_spec_ref'], item['successor_work_spec_ref'])
    author_done = any(step['name'] == work[5:] and step['status'] == 'done'
                      for step in state['steps'])
    if (same_spec and author_done
            and work == owner._read_json(old_policy)['author_work_ref']):
        carried = read.author_policy_carry(store, state, item['previous_work_spec_ref'],
                                          item['successor_work_spec_ref'], old_policy, new_policy)
        if carried is not True:
            raise ConfigError('author_policy_carry_unproven')
        return
    from agent_coop import verification_prestart_successor as prestart
    consumed = prestart.select_current_successor(state, work)
    if consumed is not None and consumed['operation'] == contracts.RETRY_VERIFICATION_OPERATION:
        owner._require_consumed_match(consumed, item, successor, old_policy, new_policy)
        return
    if consumed is not None:
        prestart.require_amendment_successor(consumed, item, successor, old_policy, new_policy)
        return
    owner._require_amendable(state, work)


def _require_policy_target(leaves, observation):
    owner = _wd()
    items = observation['successors']
    keys, refs = set(), {}
    for item in items:
        leaf = leaves.get(item['work_ref'])
        if leaf is None:
            raise ConfigError('amend_unknown_work')
        key = owner._policy_target_key(leaf['policy_ref'])
        keys.add(key)
        refs.setdefault(key, leaf['policy_ref'])
    if len(keys) != 1:
        raise ConfigError('amend_mixed_policy')
    leaf_ref = refs[next(iter(keys))]
    target = observation['pipeline_policy_ref']
    if owner._policy_target_key(leaf_ref) == owner._policy_target_key(target):
        return
    from agent_coop import pipeline_acceptance_contracts as policy_contracts
    previous = policy_contracts.validate_policy(owner._read_json(leaf_ref))
    successor = policy_contracts.validate_policy(owner._read_json(target))
    policy_contracts.validate_policy_successor(previous, successor)
    cohort = owner._policy_cohort(leaves, previous, leaf_ref)
    if {item['work_ref'] for item in items} != cohort:
        raise ConfigError('amend_policy_cohort')


def apply_registration(store, state, next_revision, request, controller_check):
    owner = _wd()
    document = contracts.validate_registration_request(request)
    observation = document['observation']
    config = state.get('config') or {}
    if config.get('authority_scope') != 'stage_store' or 'runtime_policy' in config:
        raise ConfigError('project_execution_root_unsupported')
    if isinstance(next_revision, bool) or type(next_revision) is not int:
        raise ConfigError('type_invalid')
    if not callable(controller_check):
        raise ConfigError('controller_required')
    if observation['operation'] == contracts.AMEND_OPERATION:
        return owner._apply_amendment(store, state, next_revision, document, request, controller_check)
    if observation['operation'] == contracts.SETTINGS_SUCCESSOR_OPERATION:
        from agent_coop import project_settings_successor
        return project_settings_successor.apply_successor(
            store, state, next_revision, request, controller_check)
    from agent_coop import resource_policy
    authority = owner._load_authority(observation['authority_ref'])
    if canonical_absolute(store.root) != canonical_absolute(authority['root']):
        raise ConfigError('authority_root_mismatch')
    if resource_policy.controller_binding(controller_check) != authority['controller_binding']:
        raise ConfigError('controller_binding_drift')
    owner._load_source_use(observation['source_use_ref'], observation['authority_ref'],
                           authority, 'register')
    specs = owner._validated_batch(document['work_ref'], observation['work_spec_refs'], authority)
    child_parent = owner._child_map(specs)
    roots = [spec for spec in specs if spec['work_ref'] not in child_parent]
    children = [child for spec in specs if spec['execution_kind'] == 'review_control'
                for child in spec['review_children']]
    if children:
        owner._check_child_binding(store, state, authority, children)
    goal_context = observation['goal_context']
    registered = {spec['work_ref'] for spec in roots}
    if goal_context['action'] != 'dispatch' or goal_context['work_ref'] not in registered:
        raise ConfigError('goal_context_mismatch')
    existing = {item.get('name') for item in state['steps']}
    steps = []
    for spec in roots:
        step = spec['work_ref'][len('step:'):]
        if step in existing:
            raise ConfigError('work_step_conflict')
        existing.add(step)
        steps.append(step)
        owner._require_goal(store, state, goal_context, spec)
    from agent_coop import project_settings
    project_settings.require_settings(state, specs)
    subject = {
        'axis': owner.AXIS, 'root': canonical_absolute(store.root),
        'project_id': specs[0]['project_id'],
        'binding_digest': authority['binding_digest'], 'operation': 'register',
        'revision': state['revision'], 'config_digest': state['config_digest'],
        'request_digest': canonical_digest(request),
        'origin_authority_ref': authority['origin_authority_ref'],
        'authority_ref': observation['authority_ref'],
        'source_use_ref': observation['source_use_ref'],
        'grant_ref': observation['grant_ref'],
        'request_preimage': owner._registration_preimage(request)}
    proof = controller_check(owner.AXIS, subject)
    owner._verify_proof(proof, subject, authority, observation['source_use_ref'],
                        observation['grant_ref'])
    state['steps'].extend({'name': step, 'status': 'pending'} for step in steps)
    if state.get('phase') == 'complete':
        state['phase'] = 'ready'
    return None
