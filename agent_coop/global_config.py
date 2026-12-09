"""解释器观测与配置文档 schema 的纯校验。

不读取环境、用户 CLI 配置或 Store，也不启动进程。
"""

from pathlib import PureWindowsPath

from .authority_guard import ConfigError
from .global_config_structures import validate_structure_document
from .paths import canonical_absolute

_FORBIDDEN_ARGV0 = frozenset(('py', 'python', 'python3'))


def _reject(code):
    return {'decision': 'reject', 'code': code}


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _canonical(path):
    try:
        return canonical_absolute(path)
    except (TypeError, ValueError, OSError):
        return None


def _forbidden_argv0(argv0):
    return isinstance(argv0, str) and argv0.casefold() in _FORBIDDEN_ARGV0


def _windowsapps_component(path):
    texts = []
    if isinstance(path, str) and path:
        texts.append(path)
    canonical = _canonical(path)
    if canonical is not None:
        texts.append(canonical)
    for text in texts:
        for part in PureWindowsPath(text).parts:
            if part.casefold() == 'windowsapps':
                return True
    return False


def _same_hex(left, right):
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    return left.casefold() == right.casefold()


def _launcher_rejected(observed, interpreter):
    argv0 = observed.get('argv0')
    executable = observed.get('executable')
    if _forbidden_argv0(argv0):
        return True
    if observed.get('discovered_by') != 'pinned-executable':
        return True
    if _windowsapps_component(argv0) or _windowsapps_component(executable):
        return True
    pinned = interpreter.get('executable')
    argv0_path, executable_path = _canonical(argv0), _canonical(executable)
    return pinned is None or argv0_path is None or executable_path is None or argv0_path != pinned or executable_path != pinned


def match_interpreter(document, observed):
    """返回 match 或 reject。失败结果没有 argv，缺键时不抛 KeyError。"""
    interpreter = _mapping(_mapping(document).get('interpreter'))
    observed = _mapping(observed)
    if _launcher_rejected(observed, interpreter):
        return _reject('interpreter_launcher_forbidden')
    distribution = interpreter.get('distribution')
    launch = interpreter.get('launch')
    if distribution != 'anaconda' or launch != 'pinned-executable-only':
        return _reject('interpreter_distribution_invalid')
    if observed.get('version') != interpreter.get('version'):
        return _reject('interpreter_version_mismatch')
    if not _same_hex(observed.get('sha256'), interpreter.get('sha256')):
        return _reject('interpreter_digest_mismatch')
    return {'decision': 'match', 'code': 'interpreter_match'}


def validate_document(document):
    """纯入口。失败抛 ConfigError，成功结果不含 active、bundle、argv、release。"""
    return validate_structure_document(document)


def validate_configuration_set(global_config, role_spec, assignment, acceptance_evidence):
    """四参数纯入口，委派配置集合交叉校验。"""
    from .global_config_set import validate_configuration_set as _validate

    return _validate(global_config, role_spec, assignment, acceptance_evidence)
