"""Profile pin 与权限闭集：从 adapters 自然迁出的共享 owner。

本模块不导入 ``grok_adapter``/``adapters``，避免循环；canonical/reparse 检查沿原
``agent_coop.paths`` owner，弱化检查不被复制。``profile_pin``/``same_profile_pin``/
``canonical_path``/``validate_permissions`` 保留旧 adapters 的准确函数名、签名与语义，
CodeBuddy/Kimi v1 行为不变；grok 仅新增既有 ``agent_file``/``agent_file_sha256`` 绑定
（原 7key + 2），不造 rules/prompt_file 之类新 profile 键。
"""
import os
from pathlib import Path

PERMISSION_SCOPE = 'cli_tool_filter_not_os_sandbox'
_FORBIDDEN_RULE_CHARS = frozenset('*?[](){},!')

_PIN_KEYS = ('adapter', 'model', 'tools', 'executable', 'executable_sha256',
             'entry', 'entry_sha256')
_AGENT_PIN_KEYS = ('agent_file', 'agent_file_sha256')
_PIN_PATH_KEYS = frozenset({'executable', 'entry', 'agent_file'})
_PIN_HEX = frozenset('0123456789abcdef')
_AGENT_ADAPTERS = frozenset({'kimi', 'grok'})


def canonical_path(path):
    """原始 reparse 检查后以 resolve(strict=False).as_posix() 作为规范字符串。

    Windows 仅接受本地盘符绝对路径，盘符统一大写，拒绝 UNC 与设备路径；
    其余组件拼写保留 resolve 返回原样，不整体 lower/casefold。
    """
    from .paths import _reject_reparse_chain
    target = Path(path).absolute()
    _reject_reparse_chain(target)
    resolved = target.resolve(strict=False)
    if os.name == 'nt':
        drive = resolved.drive
        if len(drive) != 2 or drive[1] != ':' or not drive[0].isalpha():
            raise ValueError(
                'only local drive-letter absolute Windows paths are supported')
        return drive[0].upper() + ':' + resolved.as_posix()[2:]
    return resolved.as_posix()


def profile_pin(profile, missing_code):
    """返回 (pin, code)；code 为 None 表示成功。

    codebuddy/kimi 语义与旧 adapters 一致；grok 在 7 个基础键之外还要求既有
    ``agent_file``/``agent_file_sha256``，native executable/entry 允许与 agent_file
    诚实指向同一 FileRef，此处不施加额外唯一性限制。
    """
    if not isinstance(profile, dict):
        return None, 'profile_invalid'
    adapter = profile.get('adapter')
    keys = _PIN_KEYS + (_AGENT_PIN_KEYS if adapter in _AGENT_ADAPTERS else ())
    if any(key not in profile for key in keys):
        return None, missing_code
    if adapter not in ('codebuddy', 'kimi', 'grok'):
        return None, 'profile_invalid'
    model = profile['model']
    if adapter == 'kimi':
        if model is not None:
            return None, 'profile_invalid'
    elif not isinstance(model, str) or not model:
        return None, 'profile_invalid'
    tools = profile['tools']
    if (not isinstance(tools, list)
            or any(not isinstance(item, str) or not item for item in tools)
            or len(set(tools)) != len(tools)):
        return None, 'profile_invalid'
    path_keys = ('executable', 'entry') + (
        ('agent_file',) if adapter in _AGENT_ADAPTERS else ())
    for key in path_keys:
        value = profile[key]
        if not isinstance(value, str) or not Path(value).is_absolute():
            return None, 'profile_invalid'
        try:
            canonical_path(value)
        except (OSError, TypeError, ValueError):
            return None, 'profile_invalid'
    hash_keys = ('executable_sha256', 'entry_sha256') + (
        ('agent_file_sha256',) if adapter in _AGENT_ADAPTERS else ())
    for key in hash_keys:
        value = profile[key]
        if (not isinstance(value, str) or len(value) != 64
                or any(char not in _PIN_HEX for char in value)):
            return None, 'profile_invalid'
    pin = {}
    for key in keys:
        value = profile[key]
        if key in _PIN_PATH_KEYS:
            value = canonical_path(value)
        pin[key] = value
    return pin, None


def same_profile_pin(left, right):
    for key, value in left.items():
        other = right.get(key)
        if key in _PIN_PATH_KEYS:
            try:
                same = canonical_path(value) == canonical_path(other)
            except (OSError, TypeError, ValueError):
                return False
            if not same:
                return False
        elif value != other:
            return False
    return True


def _validate_canonical_field(value, label):
    if not isinstance(value, str) or not value:
        raise ValueError(f'{label} must be a non-empty string')
    if canonical_path(value) != value:
        raise ValueError(f'{label} must be the canonical absolute path: {value!r}')
    return value


def _validate_file_rule(path):
    for char in path:
        if ord(char) < 32 or ord(char) == 127:
            raise ValueError(f'control character in write rule: {ord(char)}')
        if char in _FORBIDDEN_RULE_CHARS:
            raise ValueError(f'forbidden character in write rule: {char!r}')
    return path


def validate_permissions(profile):
    """permissions 闭集校验，语义等同旧 adapters._validate_permissions。"""
    permissions = profile.get('permissions')
    if not isinstance(permissions, dict):
        raise ValueError('permissions are required')
    if set(permissions) != {'schema', 'scope', 'root', 'write_files',
                            'environment'}:
        raise ValueError(
            'permissions must contain exactly schema, scope, root, '
            'write_files, environment')
    schema = permissions.get('schema')
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != 1:
        raise ValueError('permissions.schema must be the integer 1')
    if permissions.get('scope') != PERMISSION_SCOPE:
        raise ValueError(f'permissions.scope must be {PERMISSION_SCOPE}')
    _validate_canonical_field(permissions.get('root'), 'permissions.root')
    write_files = permissions.get('write_files')
    if not isinstance(write_files, list):
        raise ValueError('permissions.write_files must be a list')
    for path in write_files:
        _validate_canonical_field(path, 'permissions.write_files entry')
        _validate_file_rule(path)
    environment = permissions.get('environment')
    if not isinstance(environment, dict) or set(environment) != {'inherit', 'set'}:
        raise ValueError(
            'permissions.environment must contain exactly inherit and set')
    tools = list(profile.get('tools') or [])
    write_tools = [tool for tool in tools if tool in ('Write', 'Edit')]
    if write_files and set(write_tools) != {'Write', 'Edit'}:
        raise ValueError('write_files require both Write and Edit tools')
    if not write_files and write_tools:
        raise ValueError('read-only profile must not declare write_files')
    return permissions


# 旧 adapters 私有名兼容别名；shared writer 接线时可原样替换导入。
_validate_permissions = validate_permissions
