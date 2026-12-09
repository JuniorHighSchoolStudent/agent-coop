"""原 Popen 的只读观察 owner；stage 候选，未获实际 Windows EXEC 验证。

只借用调用者仍持有的原句柄；不重开 PID、不关闭句柄、不控制进程。
来源：950de59a stage 对账计划 §4；固定 CPython 3.12.14/64bit Windows。
"""
import ctypes
import hashlib
import os
import platform
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path


class _FileTime(ctypes.Structure):
    _fields_ = [('dwLowDateTime', ctypes.c_uint32),
                ('dwHighDateTime', ctypes.c_uint32)]


@dataclass(frozen=True)
class _Observation:
    pid: object = 'unknown'
    pid_creation_time: str = 'unknown'
    creation_time_status: str = 'observation_failed'
    identity_error: object = 'api_failed'
    win32_error: object = None
    exit_code: object = 'unknown'
    schema: str = 'owned-process-observation/1'
    source_kind: str = 'original_popen_handle'

    def payload(self):
        return asdict(self)


def _supported_runtime():
    return (os.name == 'nt' and sys.implementation.name == 'cpython'
            and sys.version_info[:3] == (3, 12, 14)
            and ctypes.sizeof(ctypes.c_void_p) == 8)


def _load_kernel32():
    """惰性加载真实普通绑定；import 本模块不触 DLL。"""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetProcessTimes.argtypes = [ctypes.c_void_p] + [
        ctypes.POINTER(_FileTime)] * 4
    kernel.GetProcessTimes.restype = ctypes.c_int
    kernel.GetExitCodeProcess.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel.GetExitCodeProcess.restype = ctypes.c_int
    return kernel


def _api_failure(pid):
    error = ctypes.get_last_error()
    return _Observation(pid=pid, win32_error=error,
                        identity_error='access_denied' if error == 5 else 'api_failed')


def observe_original(proc):
    """仅从原 Popen 的借用句柄构造内部不可变值，不接收序列化观察。"""
    if not _supported_runtime():
        error = 'platform_unsupported' if os.name != 'nt' else 'runtime_unsupported'
        return _Observation(identity_error=error)
    if not isinstance(proc, subprocess.Popen):
        return _Observation(identity_error='process_invalid')
    pid = getattr(proc, 'pid', None)
    if type(pid) is not int or pid <= 0:
        return _Observation(identity_error='process_invalid')
    handle = getattr(proc, '_handle', None)
    if handle is None or isinstance(handle, bool) or not isinstance(handle, int) or handle <= 0:
        return _Observation(pid=pid, identity_error='handle_missing')
    try:
        return _query_original(pid, handle)
    except (OSError, TypeError, ValueError, AttributeError):
        return _Observation(pid=pid, identity_error='api_failed')


def _query_original(pid, handle):
    kernel = _load_kernel32()
    created, exited, kernel_time, user_time = (_FileTime() for _ in range(4))
    code = ctypes.c_uint32()
    if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                  ctypes.byref(kernel_time), ctypes.byref(user_time)):
        return _api_failure(pid)
    if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
        return _api_failure(pid)
    creation = (created.dwHighDateTime << 32) | created.dwLowDateTime
    if not creation:
        return _Observation(pid=pid, identity_error='api_failed')
    return _Observation(pid=pid, pid_creation_time=str(creation),
                        creation_time_status='observed', identity_error=None,
                        exit_code=code.value)


def producer_identity():
    path = Path(__file__).resolve()
    return {'source_path': str(path),
            'source_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'python_implementation': platform.python_implementation(),
            'python_version': platform.python_version(),
            'handle_source': 'original_popen_handle'}
