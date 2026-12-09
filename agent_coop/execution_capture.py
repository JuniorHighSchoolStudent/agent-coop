"""只读资源释放资格：物理完整捕获，以及与 native exit 一致的 legacy 失败原文。

不改 capture、不写 Store、不放宽业务 exit 0。native 是严格 loader 原行的 observation。
"""
from . import project_execution_custody as custody
from . import terminal_provenance as provenance


def legacy_exit_failure(exit_code):
    """runtime_capture.classify_failure 对非零 returncode 的原 producer 文字。"""
    if type(exit_code) is not int or exit_code == 0:
        return None
    return f'exit code {exit_code}'


def release_complete(capture, native):
    """drained、双 EOF、utf-8、raw 与 native 身份/exit 同时成立才可释放。"""
    if not isinstance(capture, dict):
        return False
    try:
        proven = provenance.validate_native_stop(native)
    except (TypeError, ValueError):
        return False
    failure = capture.get('failure')
    if failure is None:
        return _physical_complete(capture)
    expected = legacy_exit_failure(proven.get('exit_code'))
    if expected is None or failure != expected:
        return False
    viewed = dict(capture)
    viewed['failure'] = None
    return _physical_complete(viewed)


def _physical_complete(capture):
    try:
        if not custody.capture_complete(capture):
            return False
        custody.verify_raw(capture)
    except (KeyError, TypeError, ValueError, OSError, custody.ConfigError):
        return False
    return True
