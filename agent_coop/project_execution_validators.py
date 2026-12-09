"""Value validators; resolve shared helpers through the legacy owner."""
import copy
import sys
from agent_coop.authority_guard import ConfigError


def _owner():
    return sys.modules['agent_coop.project_execution_contracts']


def validate_execution_root_ref(value):
    owner_module = _owner()
    owner_module._mapping(value, owner_module.EXECUTION_ROOT_KEYS)
    if value['schema'] != owner_module.EXECUTION_ROOT_SCHEMA:
        raise ConfigError('schema_unknown')
    root_ref = value['root_ref']
    if root_ref is not None:
        root_ref = owner_module._ref(root_ref)
    workspace = value['workspace_root']
    if workspace is not None:
        workspace = owner_module._text(workspace, owner_module._MAX_PATH)
    if value['root_kind'] == 'project-workspace':
        if workspace is None or root_ref is not None:
            raise ConfigError('type_invalid')
    elif root_ref is None or workspace is not None:
        raise ConfigError('type_invalid')
    return {'schema': owner_module.EXECUTION_ROOT_SCHEMA,
            'binding_digest': owner_module._digest(value['binding_digest']),
            'root_kind': owner_module._text(value['root_kind']), 'root_ref': root_ref,
            'workspace_root': workspace}


def _input_refs(value):
    owner_module = _owner()
    if not isinstance(value, list) or not value or len(value) > 64:
        raise ConfigError('type_invalid')
    cleaned, seen = [], set()
    for item in value:
        owner_module._mapping(item, frozenset({'category', 'ref'}))
        category = owner_module._text(item['category'])
        if category not in owner_module.INPUT_CATEGORIES:
            raise ConfigError('type_invalid')
        ref = owner_module._ref(item['ref'])
        identity = (category, ref['path'], ref['sha256'])
        if identity in seen:
            raise ConfigError('identity_conflict')
        seen.add(identity)
        cleaned.append({'category': category, 'ref': ref})
    return cleaned


def _categories(value, kind):
    owner_module = _owner()
    fixed = {'review_control': owner_module.REVIEW_CATEGORIES,
             'verification_command': owner_module.AUTHOR_CATEGORIES}
    allowed = (fixed[kind],) if kind in fixed else (owner_module.AUTHOR_CATEGORIES, owner_module.REVIEW_CATEGORIES)
    if (not isinstance(value, list)
            or any(not isinstance(item, str) or item not in owner_module.INPUT_CATEGORIES for item in value)
            or tuple(sorted(value)) not in tuple(tuple(sorted(item)) for item in allowed)):
        raise ConfigError('required_category_mismatch')
    return list(value)


def _review_children(value, kind):
    owner_module = _owner()
    if not isinstance(value, list):
        raise ConfigError('type_invalid')
    if kind in ('model', 'verification_command'):
        if value:
            raise ConfigError('type_invalid')
        return []
    cleaned, seen = [], set()
    for item in value:
        owner_module._mapping(item, owner_module.CHILD_KEYS)
        child = {key: owner_module._text(item[key]) for key in
                 ('work_ref', 'role_instance_id', 'permission_set_id')}
        if child['work_ref'] in seen:
            raise ConfigError('identity_conflict')
        seen.add(child['work_ref'])
        cleaned.append(child)
    return cleaned


def _successor(value):
    owner_module = _owner()
    owner_module._mapping(value, owner_module.SUCCESSOR_KEYS)
    work_ref = owner_module._text(value['work_ref'])
    if not work_ref.startswith('step:') or len(work_ref) <= len('step:'):
        raise ConfigError('type_invalid')
    return {'work_ref': work_ref,
            'previous_registration_record_digest': owner_module._digest(value['previous_registration_record_digest']),
            'previous_work_spec_ref': owner_module._ref(value['previous_work_spec_ref']),
            'successor_work_spec_ref': owner_module._ref(value['successor_work_spec_ref'])}


def _successors(value):
    if not isinstance(value, list) or not value or len(value) > 64:
        raise ConfigError('type_invalid')
    cleaned, seen = [], set()
    for item in value:
        successor = _owner()._successor(item)
        if successor['work_ref'] in seen:
            raise ConfigError('identity_conflict')
        seen.add(successor['work_ref'])
        cleaned.append(successor)
    return cleaned


def validate_amendment_specs(previous, successor):
    owner_module = _owner()
    if not isinstance(previous, dict) or not isinstance(successor, dict):
        raise ConfigError('type_invalid')
    if previous.get('work_ref') != successor.get('work_ref'):
        raise ConfigError('work_ref_mismatch')
    for key in owner_module.WORK_SPEC_KEYS - owner_module.AMENDABLE_FIELDS:
        if previous.get(key) != successor.get(key):
            raise ConfigError('amend_field_change')
    return copy.deepcopy(successor)


def validate_work_spec(value):
    owner_module = _owner()
    owner_module._mapping(value, owner_module.WORK_SPEC_KEYS)
    if value['schema'] != owner_module.WORK_SPEC_SCHEMA:
        raise ConfigError('schema_unknown')
    kind = value['execution_kind']
    if kind not in owner_module.KINDS:
        raise ConfigError('type_invalid')
    work_ref = owner_module._text(value['work_ref'])
    if not work_ref.startswith('step:') or len(work_ref) <= len('step:'):
        raise ConfigError('type_invalid')
    refs = owner_module._input_refs(value['input_refs'])
    required = owner_module._categories(value['required_categories'], kind)
    categories = {item['category'] for item in refs}
    if categories != set(required) and not (set(required) == set(owner_module.REVIEW_CATEGORIES)
                                           and set(owner_module.AUTHOR_CATEGORIES) <= categories):
        raise ConfigError('required_category_mismatch')
    role = value['role_instance_id']
    if kind == 'model':
        role = owner_module._text(role)
    elif role is not None:
        raise ConfigError('type_invalid')
    check = value['verification_check_id']
    if kind == 'verification_command':
        check = owner_module._text(check)
    elif check is not None:
        raise ConfigError('type_invalid')
    return copy.deepcopy({'schema': owner_module.WORK_SPEC_SCHEMA,
        'project_id': owner_module._text(value['project_id']), 'work_ref': work_ref,
        'execution_kind': kind, 'candidate_ref': owner_module._ref(value['candidate_ref']),
        'handler_ref': owner_module._code(value['handler_ref']),
        'input_bundle_ref': owner_module._ref(value['input_bundle_ref']),
        'input_refs': refs, 'required_categories': required,
        'write_paths': owner_module._paths(value['write_paths']), 'role_instance_id': role,
        'execution_root_ref': owner_module.validate_execution_root_ref(value['execution_root_ref']),
        'acceptance_ref': owner_module._ref(value['acceptance_ref']),
        'review_children': owner_module._review_children(value['review_children'], kind),
        'verification_check_id': check})


def validate_launch_manifest(value):
    owner_module = _owner()
    owner_module._mapping(value, owner_module.MANIFEST_KEYS)
    if value['schema'] != owner_module.LAUNCH_MANIFEST_SCHEMA:
        raise ConfigError('schema_unknown')
    kind = value['execution_kind']
    if kind not in owner_module.KINDS:
        raise ConfigError('type_invalid')
    argv = value['argv']
    if not isinstance(argv, list) or not argv:
        raise ConfigError('type_invalid')
    argv = [owner_module._argv_text(item) for item in argv]
    artifacts = value['artifact_refs']
    if not isinstance(artifacts, dict):
        raise ConfigError('type_invalid')
    expected = owner_module.VERIFICATION_ARTIFACTS if kind == 'verification_command' else owner_module.MODEL_ARTIFACTS
    if set(artifacts) != expected:
        raise ConfigError('type_invalid')
    artifacts = {name: owner_module._ref(artifacts[name]) for name in sorted(expected)}
    profile = value['resolved_profile_digest']
    profile = None if profile is None else owner_module._digest(profile)
    if kind == 'verification_command':
        if profile is not None:
            raise ConfigError('type_invalid')
        check = owner_module._text(value['verification_check_id'])
    else:
        if profile is None or value['verification_check_id'] is not None:
            raise ConfigError('type_invalid')
        check = None
    pre = value['pre_head_identity']
    pre = None if pre is None else owner_module._head_identity(pre)
    return copy.deepcopy({'schema': owner_module.LAUNCH_MANIFEST_SCHEMA, 'execution_kind': kind,
        'resolved_work_spec_ref': owner_module._ref(value['resolved_work_spec_ref']),
        'session_id': owner_module._text(value['session_id']),
        'prompt_ref': owner_module._ref(value['prompt_ref']),
        'input_bundle_ref': owner_module._ref(value['input_bundle_ref']), 'argv': argv,
        'environment_spec_ref': owner_module._ref(value['environment_spec_ref']),
        'environment_digest': owner_module._digest(value['environment_digest']),
        'cwd': owner_module._text(value['cwd'], owner_module._MAX_PATH),
        'log_dir': owner_module._text(value['log_dir'], owner_module._MAX_PATH),
        'resolved_profile_digest': profile, 'artifact_refs': artifacts,
        'host_interpreter_ref': owner_module._ref(value['host_interpreter_ref']),
        'pre_head_identity': pre, 'verification_check_id': check})


def validate_execution_snapshot(value):
    owner_module = _owner()
    owner_module._mapping(value, owner_module.SNAPSHOT_KEYS)
    if value['schema'] != owner_module.SNAPSHOT_SCHEMA:
        raise ConfigError('schema_unknown')
    return copy.deepcopy({'schema': owner_module.SNAPSHOT_SCHEMA,
        'execution_root_ref': owner_module.validate_execution_root_ref(value['execution_root_ref']),
        'head_identity': owner_module._head_identity(value['head_identity']),
        'source_refs': owner_module._refs(value['source_refs']),
        'artifact_refs': owner_module._refs(value['artifact_refs']),
        'input_digest': owner_module._digest(value['input_digest'])})
