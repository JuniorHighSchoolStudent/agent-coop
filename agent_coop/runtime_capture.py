"""Runtime 有界捕获的单一 owner：pump/supervise/failure/terminate/close/write_logs。

范围：从 runtime 提取的采集内聚逻辑，外加逐流真实 EOF 记账与 ActualCapture 值。
EOF 仅在某 reader 的 read() 返回空时置真；线程结束、被截断或超限绝不冒充 EOF。
不持有业务/品牌/释放权限，也不写 Store。
"""
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ActualCapture:
    reader_eof: dict
    drained: bool
    failure: object
    stdout_ref: object
    stderr_ref: object
    stdout_sha256: object
    stderr_sha256: object
    utf8_valid: bool


_delivery = ContextVar('original_runtime_capture', default=None)


def deliver(proc, actual, callback):
    token = _delivery.set((proc, actual))
    try:
        callback(proc, actual)
    finally:
        _delivery.reset(token)


def is_original_delivery(proc, actual):
    bound = _delivery.get()
    return bound is not None and bound[0] is proc and bound[1] is actual


def collect(proc, timeout_seconds, output_limit_bytes):
    out = bytearray()
    err = bytearray()
    lock = threading.Lock()
    total = [0]
    exceeded = [False]
    reader_errors = []
    reader_eof = {'stdout': False, 'stderr': False}

    out_thread = threading.Thread(
        target=pump_stream,
        args=(proc.stdout, out, lock, total, exceeded, reader_errors,
              reader_eof, 'stdout', output_limit_bytes), daemon=True)
    err_thread = threading.Thread(
        target=pump_stream,
        args=(proc.stderr, err, lock, total, exceeded, reader_errors,
              reader_eof, 'stderr', output_limit_bytes), daemon=True)
    out_thread.start()
    err_thread.start()

    timed_out, parent_alive, readers_alive = supervise(
        proc, out_thread, err_thread, exceeded, timeout_seconds)
    failure = classify_failure(
        reader_errors, exceeded[0], parent_alive, timed_out, readers_alive,
        proc.returncode)
    close(proc.stdout)
    close(proc.stderr)
    drained = not (parent_alive or readers_alive or reader_errors or exceeded[0])
    return bytes(out), bytes(err), failure, drained, reader_eof


def pump_stream(stream, buf, lock, total, exceeded, reader_errors, reader_eof,
                key, output_limit_bytes):
    try:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                with lock:
                    reader_eof[key] = True
                return
            with lock:
                if exceeded[0]:
                    return
                room = output_limit_bytes - total[0]
                if room <= 0:
                    exceeded[0] = True
                    return
                take = chunk[:room]
                buf.extend(take)
                total[0] += len(take)
                if len(chunk) > room:
                    exceeded[0] = True
                    return
    except Exception as exc:
        reader_errors.append(exc)


def supervise(proc, out_thread, err_thread, exceeded, timeout_seconds):
    timed_out = False
    deadline = None if timeout_seconds is None else time.monotonic() + timeout_seconds
    while True:
        parent_alive = proc.poll() is None
        readers_alive = out_thread.is_alive() or err_thread.is_alive()
        if exceeded[0]:
            break
        if not parent_alive and not readers_alive:
            break
        if deadline is not None and time.monotonic() >= deadline:
            timed_out = True
            break
        time.sleep(0.02)

    if proc.poll() is None:
        terminate_tree(proc)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    parent_alive = proc.poll() is None

    grace_end = time.monotonic() + 5
    while (out_thread.is_alive() or err_thread.is_alive()) \
            and time.monotonic() < grace_end:
        time.sleep(0.02)
    readers_alive = out_thread.is_alive() or err_thread.is_alive()
    return timed_out, parent_alive, readers_alive


def classify_failure(reader_errors, exceeded, parent_alive, timed_out,
                     readers_alive, returncode):
    if reader_errors:
        return f'output reader error: {reader_errors[0]}'
    if exceeded:
        return 'output limit exceeded'
    if parent_alive:
        return 'termination failed (process still alive)'
    if timed_out or readers_alive:
        if readers_alive and returncode is not None:
            return ('timeout exceeded (parent exited, '
                    'output readers still alive)')
        return 'timeout exceeded'
    if returncode != 0:
        return f'exit code {returncode}'
    return None


def terminate_tree(proc):
    if proc.poll() is not None:
        return
    if os.name == 'nt':
        try:
            subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                           capture_output=True, timeout=15, shell=False)
        except Exception:
            pass
    else:
        try:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass


def close(pipe):
    try:
        pipe.close()
    except Exception:
        pass


def write_logs(log_dir, out_bytes, err_bytes):
    log_dir = Path(log_dir)
    stdout_path = log_dir / 'stdout.log'
    stderr_path = log_dir / 'stderr.log'
    if stdout_path.exists() or stderr_path.exists():
        raise ValueError(f'refusing to overwrite existing log files in {log_dir}')
    with stdout_path.open('xb') as stream:
        stream.write(out_bytes)
    with stderr_path.open('xb') as stream:
        stream.write(err_bytes)


def build_capture(log_dir, out_bytes, err_bytes, failure, drained, reader_eof):
    """把实际字节/EOF/失败构造为不可变 ActualCapture；raw refs 缺失时置 None。"""
    try:
        out_bytes.decode('utf-8')
        err_bytes.decode('utf-8')
        utf8_valid = True
    except UnicodeDecodeError:
        utf8_valid = False
    return ActualCapture(
        reader_eof={'stdout': bool(reader_eof.get('stdout')),
                    'stderr': bool(reader_eof.get('stderr'))},
        drained=bool(drained), failure=failure,
        stdout_ref=_reference(Path(log_dir) / 'stdout.log'),
        stderr_ref=_reference(Path(log_dir) / 'stderr.log'),
        stdout_sha256=hashlib.sha256(out_bytes).hexdigest(),
        stderr_sha256=hashlib.sha256(err_bytes).hexdigest(),
        utf8_valid=utf8_valid)


def _reference(path):
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    return {'path': str(Path(path).resolve()), 'sha256': hashlib.sha256(data).hexdigest()}


_TOKEN = object()
_PROOFS = {}


class PrestartFailure(Exception):
    """唯一 owner 生成的 Popen 前未启动证据；公开构造不接受 dict/boolean 认证。"""

    def __init__(self, token, payload_json):
        if token is not _TOKEN or not isinstance(payload_json, str):
            raise TypeError('prestart failure requires owner token')
        super().__init__('prestart_before_popen')
        self._prestart_token = _TOKEN
        self._prestart_payload_json = payload_json


class _PrestartBoundary:
    __slots__ = ('_custody', '_argv', '_cwd', '_log_dir', '_entered', '_closed',
                 '_context')

    def __init__(self, custody, argv, cwd, log_dir, context=None):
        self._custody = custody
        self._argv = list(argv)
        self._cwd = str(cwd)
        self._log_dir = str(log_dir)
        self._entered = False
        self._closed = False
        self._context = context

    def enter_popen(self):
        if self._entered:
            raise RuntimeError('popen boundary already entered')
        if self._closed:
            raise RuntimeError('popen boundary closed')
        self._entered = True


def _digest_text(value):
    return hashlib.sha256(str(value).encode('utf-8')).hexdigest()


def _producer_binding(function):
    from agent_coop import resource_policy
    return resource_policy.controller_binding(function)


def _custody_identity(custody):
    """Only exact C4/M wrapper objects; never duck-type, build inner or fake start."""
    from agent_coop import project_execution_custody as custody_module
    try:
        from agent_coop import pipeline_runtime as pipeline
    except Exception:
        pipeline = None
    store = permit = kind = None
    if type(custody) is custody_module.ProjectExecutionCustody:
        store, permit, kind = (custody.store, custody.permit_record_digest, 'c4')
    elif pipeline is not None and type(custody) in (
            pipeline._Custody, pipeline.ProductionCustody):
        store = getattr(custody, '_store', None)
        permit = getattr(custody, '_permit', None)
        inner = getattr(custody, '_inner_custody', None)
        if inner is not None:
            if type(inner) is not custody_module.ProjectExecutionCustody:
                return None
            if inner.store is not store:
                return None
            if inner.permit_record_digest != permit:
                return None
        kind = 'm_wrapper'
    else:
        return None
    if not isinstance(permit, str) or not permit:
        return None
    root = getattr(store, 'root', None)
    if root is None:
        return None
    return {'kind': kind,
            'type': type(custody).__module__ + '.' + type(custody).__qualname__,
            'permit_record_digest': permit,
            'store_root_digest': _digest_text(root)}


def _runtime_context(custody, argv, cwd, log_dir):
    """Locate the actual active run_bounded frame and bind its live locals."""
    try:
        from agent_coop import runtime as runtime_module
        function = runtime_module.run_bounded
        code = function.__code__
        globals_ = function.__globals__
    except Exception:
        return None
    frame = sys._getframe()
    while frame is not None:
        if frame.f_code is code and frame.f_globals is globals_:
            local = frame.f_locals
            if (local.get('custody') is custody and local.get('argv') is argv
                    and local.get('cwd') == cwd
                    and local.get('log_dir') == log_dir):
                try:
                    identity = _custody_identity(custody)
                except Exception:
                    return None
                if identity is None:
                    return None
                return {'producer_binding': _producer_binding(function),
                        'custody': identity}
        frame = frame.f_back
    return None


def _frame_binding(exc):
    tb = exc.__traceback__
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    if tb is None:
        return None
    code, path = tb.tb_frame.f_code, tb.tb_frame.f_code.co_filename
    try:
        sha256 = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        sha256 = None
    return {'path': path, 'sha256': sha256,
            'function': code.co_name, 'line': tb.tb_lineno}


def _prestart_payload(boundary, exc):
    payload = {
        'schema': 'project-prestart-capture/1',
        'boundary': 'before_popen_call', 'conclusion': 'not_started',
        'custody': boundary._context['custody'],
        'producer_binding': boundary._context['producer_binding'],
        'argv_digest': _digest_text(json.dumps(boundary._argv, sort_keys=True,
                                                separators=(',', ':'))),
        'cwd_digest': _digest_text(boundary._cwd),
        'log_dir_digest': _digest_text(boundary._log_dir),
        'exception_type': type(exc).__module__ + '.' + type(exc).__qualname__,
        'exception_frame': _frame_binding(exc)}
    encoded = json.dumps(payload, sort_keys=True, separators=(',', ':'))
    payload['capture_digest'] = hashlib.sha256(encoded.encode('utf-8')).hexdigest()
    return payload


@contextmanager
def prestart_boundary(custody, argv, cwd, log_dir):
    """Only an actual active run_bounded frame may mint an opaque prestart proof."""
    context = _runtime_context(custody, argv, cwd, log_dir)
    boundary = _PrestartBoundary(custody, argv, cwd, log_dir, context)
    try:
        yield boundary
    except (KeyboardInterrupt, SystemExit, GeneratorExit):
        raise
    except PrestartFailure:
        raise
    except BaseException as exc:
        if boundary._entered or boundary._context is None:
            raise
        payload = _prestart_payload(boundary, exc)
        encoded = json.dumps(payload, sort_keys=True, separators=(',', ':'))
        failure = PrestartFailure(_TOKEN, encoded)
        _PROOFS[id(failure)] = (failure, encoded)
        raise failure from exc
    finally:
        boundary._closed = True


def prestart_payload(exc):
    if type(exc) is not PrestartFailure:
        raise TypeError('not an original prestart failure')
    if getattr(exc, '_prestart_token', None) is not _TOKEN:
        raise ValueError('prestart proof unavailable')
    stored = _PROOFS.get(id(exc))
    if stored is None or stored[0] is not exc:
        raise ValueError('prestart proof unavailable')
    return json.loads(stored[1])
