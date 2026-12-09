"""PC2/C4 纯编译桥：legacy launcher 输入、正式 profile 重编与声明投影。

范围：``compile_verification``/``compile_model`` 及不写 Store 的 compile-prep——
从正式 pin/当前 C1 重编 legacy profile，以及从已批准 input_bundle 投影 declared
能力证据。复用原始 profile_launch/adapters 与既有证据 owner，不复制 launcher。
"""
import copy
import json
import os

from agent_coop import adapters, resource_policy
from agent_coop import project_execution_contracts as contracts
from agent_coop.authority_guard import ConfigError
from agent_coop.profile_launch import compile_launch
from agent_coop.store import canonical_digest

_HEX = frozenset('0123456789abcdef')
_PRODUCER_KEYS = frozenset({'path', 'sha256', 'code_sha256'})
_HOST_KEYS = frozenset({'path', 'sha256'})
_ARTIFACT_NAMES = ('executable', 'entry', 'package', 'config', 'agent_artifact')
_IDENTITY_ARTIFACTS = ('executable', 'entry')
_LEGACY_KEYS = ('adapter', 'model', 'executable', 'entry',
                'executable_sha256', 'entry_sha256', 'tools', 'permissions')
_ADAPTERS = ('codebuddy', 'grok', 'kimi')
_AGENT_ADAPTERS = frozenset({'grok', 'kimi'})


def _text(value, code='type_invalid'):
    if not isinstance(value, str) or not value:
        raise ConfigError(code)
    try:
        value.encode('utf-8')
    except UnicodeEncodeError as exc:
        raise ConfigError(code) from exc
    return value


def _digest(value, code='type_invalid'):
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in _HEX for char in value)):
        raise ConfigError(code)
    return value


def _command(value):
    if not isinstance(value, list) or not value:
        raise ConfigError('command_shape_invalid')
    result = []
    for item in value:
        if not isinstance(item, str) or not item:
            raise ConfigError('command_shape_invalid')
        result.append(item)
    return result


def _environment(value):
    if not isinstance(value, dict):
        raise ConfigError('environment_invalid')
    result = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key or not isinstance(item, str):
            raise ConfigError('environment_invalid')
        result[key] = item
    return result


def _host(value):
    if not isinstance(value, dict) or set(value) != _HOST_KEYS:
        raise ConfigError('host_interpreter_invalid')
    path = _text(value['path'], 'host_interpreter_invalid')
    _digest(value['sha256'], 'host_interpreter_invalid')
    return {'path': path, 'sha256': value['sha256']}


def _producer(value):
    if not isinstance(value, dict) or set(value) != _PRODUCER_KEYS:
        raise ConfigError('producer_binding_invalid')
    _text(value['path'], 'producer_binding_invalid')
    _digest(value['sha256'], 'producer_binding_invalid')
    _digest(value['code_sha256'], 'producer_binding_invalid')
    return copy.deepcopy(value)


def _approved_check(policy, check_id):
    if not isinstance(policy, dict):
        raise ConfigError('verification_policy_invalid')
    checks = policy.get('verification_checks')
    if not isinstance(checks, list):
        raise ConfigError('verification_policy_invalid')
    matched = [item for item in checks
               if isinstance(item, dict) and item.get('check_id') == check_id]
    if len(matched) != 1:
        raise ConfigError('verification_check_unapproved')
    return matched[0]


def compile_verification(policy, work_spec, *, argv, environment,
                         host_interpreter_ref):
    """把已收 R check 编译成精确命令；不构造模型身份、不认 caller shell 串。"""
    if not isinstance(work_spec, dict):
        raise ConfigError('work_spec_invalid')
    check_id = _text(work_spec.get('verification_check_id'),
                     'verification_check_missing')
    check = _approved_check(policy, check_id)
    command = _command(argv)
    env = _environment(environment)
    host = _host(host_interpreter_ref)
    if adapters.canonical_path(command[0]) != adapters.canonical_path(
            host['path']):
        raise ConfigError('host_interpreter_mismatch')
    digest = canonical_digest(command)
    approved = _digest(check.get('command_digest'),
                       'verification_check_unapproved')
    if approved != digest:
        raise ConfigError('command_not_approved')
    return {
        'argv': command,
        'environment': env,
        'command_digest': digest,
        'producer_binding': _producer(check.get('producer_binding')),
    }


def _legacy_profile(resolved, runtime_profile):
    """核 caller legacy profile 与已编 resolved profile 身份一致；拒绝 override。"""
    if not isinstance(resolved, dict):
        raise ConfigError('resolved_profile_invalid')
    if not isinstance(runtime_profile, dict):
        raise ConfigError('runtime_profile_invalid')
    for key in _LEGACY_KEYS:
        if key not in runtime_profile:
            raise ConfigError('runtime_profile_invalid')
    if runtime_profile['model'] != resolved.get('model'):
        raise ConfigError('model_override_forbidden')
    tools = runtime_profile.get('tools')
    if (not isinstance(tools, list)
            or sorted(tools) != sorted(resolved.get('tools') or [])):
        raise ConfigError('tools_override_forbidden')
    permissions = runtime_profile.get('permissions')
    if (not isinstance(permissions, dict)
            or permissions.get('root') != resolved.get('cwd')):
        raise ConfigError('execution_root_override_forbidden')
    digests = resolved.get('artifact_digests')
    if not isinstance(digests, dict) or set(digests) != set(_ARTIFACT_NAMES):
        raise ConfigError('artifact_unproven')
    for name in _IDENTITY_ARTIFACTS:
        pinned = digests.get(name)
        if not isinstance(pinned, dict):
            raise ConfigError('artifact_unproven')
        if runtime_profile.get(name) != pinned.get('path'):
            raise ConfigError('artifact_override_forbidden')
        if runtime_profile.get(name + '_sha256') != pinned.get('sha256'):
            raise ConfigError('artifact_override_forbidden')
    return copy.deepcopy(runtime_profile)


def _approved_write_paths(bundle, pin, work_spec):
    """WorkSpec 只能收窄准确 C1 pin 选中的文件权限，不从任务目标推授权。"""
    identity = pin.get('candidate_identity') or {}
    permissions = [item for item in bundle['global_config']['permission_sets']
                   if item['id'] == identity.get('permission_set_id')]
    if len(permissions) != 1:
        raise ConfigError('write_permission_unproven')
    approved = {adapters.canonical_path(path)
                for path in permissions[0]['write_files']}
    selected = work_spec.get('write_paths')
    if not isinstance(selected, list):
        raise ConfigError('write_paths_not_admitted')
    for path in selected:
        if (not isinstance(path, str) or not path
                or adapters.canonical_path(path) not in approved):
            raise ConfigError('write_paths_not_admitted')
    return [adapters.canonical_path(path) for path in selected]


def compile_model(bundle, pin, execution_root_ref, work_spec, *,
                  runtime_profile, prompt, session_id, environment):
    """由正式 C1 bundle/pin 展开 resolved profile，桥接成既有 legacy profile。"""
    if not isinstance(work_spec, dict):
        raise ConfigError('work_spec_invalid')
    # 显式新输入合同：正式 manifest 读取/模型重编时独立从受信 prompt/WorkSpec 重核。
    from agent_coop import review_inputs
    review_inputs.require_prompt_plan(work_spec, prompt)
    _text(prompt, 'prompt_invalid')
    _text(session_id, 'session_invalid')
    env = _environment(environment)
    resolved = compile_launch(bundle, pin, execution_root_ref)
    legacy = _legacy_profile(resolved, runtime_profile)
    if legacy['permissions'].get('write_files') != _approved_write_paths(bundle, pin, work_spec):
        raise ConfigError('write_paths_override_forbidden')
    argv = adapters.command(legacy, prompt, session_id)
    return {
        'runtime_profile': legacy,
        'resolved_profile': copy.deepcopy(resolved),
        'argv': list(argv),
        'environment': env,
    }


def read_model_profile(store, permit_record_digest):
    """从正式 pin/当前 C1 reader 重编并核 manifest.resolved_profile_digest。"""
    from agent_coop import project_execution_read as reader
    state = store.read()
    permit = reader.permit_context(store, state, permit_record_digest, False)
    manifest = permit['launch_manifest']
    work_spec = permit['work_spec']
    if manifest.get('execution_kind') != 'model':
        raise ConfigError('model_profile_unavailable')
    observation = reader.document(permit['permit_record'])['observation']
    pin = reader.find_pin(state, _digest(observation.get('pin_digest')))
    bundle = reader.current_bundle(store, state, work_spec)
    resolved = compile_launch(bundle, pin, work_spec['execution_root_ref'])
    if (manifest.get('resolved_profile_digest')
            != resolved.get('profile_digest')):
        raise ConfigError('resolved_profile_digest_mismatch')
    environment_spec_ref = manifest.get('environment_spec_ref')
    if environment_spec_ref is None:
        raise ConfigError('environment_spec_invalid')
    legacy = legacy_from_pin(bundle, pin, resolved, work_spec,
                             environment_spec_ref=environment_spec_ref)
    prompt = resource_policy.read_ref(
        contracts._ref(manifest.get('prompt_ref'))).decode('utf-8')
    from agent_coop import review_inputs
    review_inputs.require_prompt_plan(
        work_spec, prompt,
        resolved_work_spec_ref=manifest.get('resolved_work_spec_ref'))
    compiled = compile_model(
        bundle, pin, work_spec['execution_root_ref'], work_spec,
        runtime_profile=legacy, prompt=prompt,
        session_id=manifest.get('session_id'),
        environment=environment_from_spec(environment_spec_ref))
    return copy.deepcopy(compiled['runtime_profile'])


def legacy_from_pin(bundle, pin, resolved, work_spec, *,
                   environment_spec_ref=None):
    """C1 pin → legacy profile；adapter 只取 C1 runtime 明确 ID，预算取 M owner。

    ``environment_spec_ref`` 为 0 时保留旧纯 legacy 行为（不 ambient 继承）；
    给出已准 Ref 时以其严格闭合正文作为 ``permissions.environment``，不按
    C1 ``resolved.env`` 键派生，也不写入任何默认/未知键。
    """
    identity = pin.get('candidate_identity')
    if not isinstance(identity, dict):
        raise ConfigError('candidate_unproven')
    config = bundle.get('global_config') or {}
    runtime = next((item for item in config.get('runtime_profiles') or ()
                    if isinstance(item, dict)
                    and item.get('id') == identity.get('runtime_profile_id')),
                   None)
    if runtime is None:
        raise ConfigError('runtime_profile_unavailable')
    adapter = runtime.get('runtime')
    if adapter not in _ADAPTERS:
        raise ConfigError('adapter_unavailable')
    artifacts = pin.get('artifact_digests')
    if not isinstance(artifacts, dict) or set(artifacts) != set(_ARTIFACT_NAMES):
        raise ConfigError('artifact_unproven')
    if resolved.get('artifact_digests') != artifacts:
        raise ConfigError('artifact_identity_mismatch')
    for name in _ARTIFACT_NAMES:
        resource_policy.read_ref(contracts._ref(artifacts[name]))
    from agent_coop import pipeline_runtime
    timeout_seconds, output_limit_bytes = (
        pipeline_runtime._verification_budget(work_spec))
    write_files = _approved_write_paths(bundle, pin, work_spec)
    if environment_spec_ref is None:
        environment = {'inherit': sorted(
            (resolved.get('env') or {}).keys()), 'set': {}}
    else:
        environment = _validated_environment_spec(environment_spec_ref)
    scope = {'schema': 1, 'scope': 'cli_tool_filter_not_os_sandbox',
             'root': resolved.get('cwd'), 'write_files': write_files,
             'environment': environment}
    legacy = {'adapter': adapter, 'model': identity.get('model'),
              'executable': artifacts['executable']['path'],
              'executable_sha256': artifacts['executable']['sha256'],
              'entry': artifacts['entry']['path'],
              'entry_sha256': artifacts['entry']['sha256'],
              'tools': list(resolved.get('tools') or []),
              'permissions': scope, 'max_turns': None,
              'timeout_seconds': timeout_seconds,
              'output_limit_bytes': output_limit_bytes}
    if adapter in _AGENT_ADAPTERS:
        agent = artifacts['agent_artifact']
        legacy['agent_file'] = agent['path']
        legacy['agent_file_sha256'] = agent['sha256']
    return legacy


def _validated_environment_spec(ref):
    """严格闭合 ``{inherit, set}`` 正文；只核形态，不按 PATH/SYSTEMROOT 存在改判。"""
    from agent_coop import project_execution_read as reader
    spec = reader.read_json_ref(ref)
    if not isinstance(spec, dict) or set(spec) != {'inherit', 'set'}:
        raise ConfigError('environment_spec_invalid')
    inherit = spec['inherit']
    values = spec['set']
    if not isinstance(inherit, list) or not isinstance(values, dict):
        raise ConfigError('environment_spec_invalid')
    for name in inherit:
        if not isinstance(name, str) or not name:
            raise ConfigError('environment_spec_invalid')
    if len(set(inherit)) != len(inherit):
        raise ConfigError('environment_spec_invalid')
    for name, item in values.items():
        if not isinstance(name, str) or not name or not isinstance(item, str):
            raise ConfigError('environment_spec_invalid')
    return copy.deepcopy(spec)


def environment_from_spec(ref):
    spec = _validated_environment_spec(ref)
    env = {name: os.environ[name] for name in spec['inherit']
           if name in os.environ}
    env.update(spec['set'])
    return env


def _role(bundle, role_instance_id):
    for item in (bundle.get('role_spec') or {}).get('role_instances') or ():
        if (isinstance(item, dict)
                and item.get('role_instance_id') == role_instance_id):
            return item
    return None


def _reject_constant(value):
    raise ValueError('non-finite number rejected')


def _unique_keys(items):
    result = {}
    for key, item in items:
        if key in result:
            raise ValueError('duplicate key rejected')
        result[key] = item
    return result


def _declared_body(data):
    try:
        return json.loads(data, parse_constant=_reject_constant,
                          object_pairs_hook=_unique_keys)
    except (ValueError, TypeError):
        return None


def declared_records(state, work_spec, identity, bundle):
    """从已批准 input_bundle 识别 declared 能力正文；普通输入跳过，缺则 HOLD。"""
    from agent_coop import global_config_evidence, store_probe
    from agent_coop import project_execution_read as reader
    bundle_doc = reader.read_json_ref(work_spec.get('input_bundle_ref'))
    if (not isinstance(bundle_doc, dict)
            or bundle_doc.get('schema') != 'project-input-bundle/1'
            or bundle_doc.get('project_id') != work_spec.get('project_id')):
        raise ConfigError('input_bundle_unproven')
    inputs = bundle_doc.get('inputs')
    if not isinstance(inputs, list):
        raise ConfigError('input_bundle_unproven')
    role = _role(bundle, work_spec.get('role_instance_id'))
    required = set(role.get('required_capabilities') or ()) if role else set()
    if not required:
        raise ConfigError('role_capabilities_unproven')
    stored = store_probe.read_capability_evidence(state)
    selected, seen = [], set()
    for ref in inputs:
        anchor = contracts._ref(ref)
        try:
            data = resource_policy.read_ref(anchor)
        except (OSError, ValueError, TypeError) as exc:
            raise ConfigError('input_unavailable') from exc
        body = _declared_body(data)
        if not isinstance(body, dict):
            continue
        if body.get('schema') != 'capability-evidence-record/1':
            continue
        global_config_evidence.validate_capability_evidence_record(body)
        if body['evidence_tier'] != 'declared':
            continue
        if body['capability_kind'] not in required:
            continue
        scope = body['scope']
        if (scope['applicability'] != 'profile'
                or scope['profile_id'] != identity.get('capability_profile_id')
                or scope['runtime_identity_id'] != identity.get(
                    'runtime_identity_id')):
            continue
        if body['declarer']['declarer_role'] not in (
                'config-author', 'registered-owner'):
            raise ConfigError('declared_declarer_invalid')
        match = [row for row in stored
                 if isinstance(row, dict) and row.get('document') == body]
        if len(match) != 1:
            raise ConfigError('declared_evidence_uncommon')
        if body['evidence_id'] in seen:
            continue
        seen.add(body['evidence_id'])
        selected.append(copy.deepcopy(body))
    if not selected:
        raise ConfigError('declared_evidence_missing')
    return selected


__all__ = [
    'compile_model', 'compile_verification', 'read_model_profile',
    'legacy_from_pin', 'environment_from_spec', 'declared_records']
