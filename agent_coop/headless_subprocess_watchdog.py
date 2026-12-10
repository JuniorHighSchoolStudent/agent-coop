import math
import os
import pathlib
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Mapping
from contextlib import ExitStack, contextmanager

from .headless_isolation_policy import (
    DEFAULT_HEADLESS_ENV, WatchdogConfigError, WatchdogTamperError,
    build_headless_env, compile_headless_argv, diff_protected_paths,
    is_link_or_reparse, sha256_file, snapshot_protected_paths,
)
from .watchdog_runtime_telemetry import record_watched_finish, record_watched_start

_is_link = is_link_or_reparse
_sha256 = sha256_file
_diff_protected = diff_protected_paths


class WatchdogExecutionError(RuntimeError):
    def __init__(self, code: str, outcome: dict, message: str = ""):
        super().__init__(message or code)
        self.code = code
        self.outcome = outcome


@contextmanager
def _managed_tempdir(prefix):
    path = tempfile.mkdtemp(prefix=prefix)
    try:
        yield path
    finally:
        for attempt in range(5):
            try:
                shutil.rmtree(path)
                break
            except OSError:
                if attempt == 4:
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    time.sleep(0.03)


def _resolve_paths(cwd, scratch, artifact_arg):
    workdir = scratch
    if scratch is None and cwd is not None:
        try:
            workdir = os.fspath(cwd)
            if "\x00" in os.fsdecode(workdir) or not os.path.isdir(workdir) or is_link_or_reparse(workdir):
                raise WatchdogConfigError("invalid_cwd")
        except (TypeError, ValueError, OSError) as exc:
            raise WatchdogConfigError("invalid_cwd") from exc
    artifact = None
    if artifact_arg is not None:
        try:
            artifact = os.fsdecode(os.fspath(artifact_arg))
            if not artifact.strip() or "\x00" in artifact:
                raise WatchdogConfigError("invalid_artifact_path")
            if not os.path.isabs(artifact):
                artifact = os.path.join(os.fsdecode(workdir or os.getcwd()), artifact)
        except (TypeError, ValueError, OSError) as exc:
            raise WatchdogConfigError("invalid_artifact_path") from exc
    return workdir, artifact


def _valid_artifact(artifact, validator) -> bool:
    if artifact is None:
        return True
    try:
        if not os.path.lexists(artifact) or _is_link(artifact) or not os.path.isfile(artifact):
            return False
        raw = pathlib.Path(artifact).read_bytes()
        if not raw:
            return False
        return True if validator is None else validator(raw) is True
    except Exception:
        return False


def terminate_process_tree(proc) -> tuple[bool, bool]:
    if proc.poll() is not None:
        return (False, True)
    if os.name == "nt":
        res = subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
        )
        if proc.poll() is None:
            proc.kill()
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    return (True, proc.poll() is not None and (os.name != "nt" or res.returncode == 0))


def _validate_timeouts(idle, wall, poll, grace):
    for value, allow_zero in ((idle, False), (wall, False), (poll, False), (grace, True)):
        try:
            valid = not isinstance(value, bool) and math.isfinite(value) and (value >= 0 if allow_zero else value > 0)
        except (TypeError, ValueError, OverflowError):
            valid = False
        if not valid:
            raise WatchdogConfigError("invalid_timeout")


def _artifact_stat(artifact):
    try:
        if artifact is not None and os.path.isfile(artifact):
            st = os.stat(artifact)
            return st.st_size, st.st_mtime_ns
    except OSError:
        pass
    return None


def _monitor(proc, readers, artifact, validator, idle, wall, poll, grace):
    start = last_activity = time.monotonic()
    sizes = (0, 0, None)
    artifact_seen = None
    while True:
        now = time.monotonic()
        current = tuple(os.fstat(reader.fileno()).st_size for reader in readers) + (_artifact_stat(artifact),)
        if current != sizes:
            sizes, last_activity = current, now
        if proc.poll() is not None:
            return "completed", False, True, False, start
        if artifact is not None and _valid_artifact(artifact, validator):
            if artifact_seen is None:
                artifact_seen = now
            if now - artifact_seen >= grace:
                killed, proven = terminate_process_tree(proc)
                return "completed", killed, proven, True, start
        else:
            artifact_seen = None
        if now - start >= wall or now - last_activity >= idle:
            status = "wall_timed_out" if now - start >= wall else "idle_stalled"
            killed, proven = terminate_process_tree(proc)
            return status, killed, proven, False, start
        time.sleep(poll)


def _arm_runtime_telemetry(proc, argv, workdir, idle, wall):
    start = time.time()
    run_id = f"wd-{proc.pid}-{int(start * 1000)}"
    try:
        record_watched_start(run_id=run_id, pid=proc.pid, argv=argv, cwd=workdir, idle_timeout_sec=idle, wall_timeout_sec=wall)
    except Exception:
        return run_id
    return run_id


def _publish_watchdog_finish(result, outcome):
    try:
        record_watched_finish(
            run_id=result[7], status=outcome["status"], returncode=outcome["returncode"],
            elapsed_sec=outcome["elapsed_sec"], qualified_stop_proven=outcome["qualified_stop_proven"],
        )
    except Exception:
        return


def _launch_and_monitor(argv, env, workdir, io_dir, payload, artifact, validator, idle, wall, poll, grace, stack):
    out_path = os.path.join(io_dir, "stdout.bin")
    err_path = os.path.join(io_dir, "stderr.bin")
    for path in (out_path, err_path):
        open(path, "wb").close()
    readers = [stack.enter_context(open(path, "rb")) for path in (out_path, err_path)]
    with ExitStack() as handles:
        stdin = subprocess.DEVNULL
        if payload is not None:
            in_path = os.path.join(io_dir, "stdin.bin")
            with open(in_path, "wb") as stream:
                stream.write(bytes(payload))
            stdin = handles.enter_context(open(in_path, "rb"))
        outputs = [handles.enter_context(open(path, "wb")) for path in (out_path, err_path)]
        kwargs = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        proc = subprocess.Popen(argv, stdin=stdin, stdout=outputs[0], stderr=outputs[1], cwd=workdir, env=env, **kwargs)
        run_id = _arm_runtime_telemetry(proc, argv, workdir, idle, wall)
    try:
        status, killed, proven, reaped, start = _monitor(proc, readers, artifact, validator, idle, wall, poll, grace)
        return proc, readers, status, killed, proven, reaped, start, run_id
    finally:
        if proc.poll() is None:
            terminate_process_tree(proc)


def _outcome(result, artifact, validator, command, scratch):
    proc, readers, status, killed, proven, reaped, start = result[:7]
    if reaped and not proven:
        status = "stop_unproven"
    if status == "completed" and not reaped and proc.returncode != 0:
        status = "nonzero_exit"
    if status == "completed" and artifact is not None and not _valid_artifact(artifact, validator):
        status = "artifact_invalid"
    try:
        stdout_bytes = readers[0].read()
        stderr_bytes = readers[1].read()
    finally:
        for reader in readers:
            reader.close()
    return {"status": status, "returncode": proc.returncode, "stdout_bytes": stdout_bytes,
            "stderr_bytes": stderr_bytes, "elapsed_sec": time.monotonic() - start,
            "killed_tree": killed, "reaped_after_artifact": reaped, "qualified_stop_proven": proven,
            "argv": command, "scratch_cwd": scratch}


def run_watched_headless_subprocess(argv, *, stdin_bytes=None, idle_timeout_sec=60.0, wall_timeout_sec=300.0, poll_interval_sec=0.05, isolation_flags=(), base_env=None, blocked_env_keys=(), forced_env=None, cwd=None, use_isolated_scratch_cwd=True, completion_artifact_path=None, artifact_validator=None, artifact_grace_sec=0.3, protected_paths=()) -> dict:
    _validate_timeouts(idle_timeout_sec, wall_timeout_sec, poll_interval_sec, artifact_grace_sec)
    if stdin_bytes is not None and not isinstance(stdin_bytes, (bytes, bytearray, memoryview)):
        raise WatchdogConfigError("invalid_stdin_payload")
    if artifact_validator is not None and not callable(artifact_validator):
        raise WatchdogConfigError("invalid_probe_callbacks")
    if type(use_isolated_scratch_cwd) is not bool or (use_isolated_scratch_cwd and cwd is not None):
        raise WatchdogConfigError("ambiguous_cwd_policy")
    command = compile_headless_argv(argv, isolation_flags=isolation_flags)
    env = build_headless_env(base_env, blocked_env_keys=blocked_env_keys, forced_env=forced_env)
    before = snapshot_protected_paths(protected_paths, reject_root_links=True)
    with ExitStack() as stack:
        scratch = stack.enter_context(_managed_tempdir(prefix="agcoop_wd_")) if use_isolated_scratch_cwd else None
        io_dir = stack.enter_context(_managed_tempdir(prefix="agcoop_io_"))
        workdir, artifact = _resolve_paths(cwd, scratch, completion_artifact_path)
        result = _launch_and_monitor(
            command, env, workdir, io_dir, stdin_bytes, artifact, artifact_validator,
            idle_timeout_sec, wall_timeout_sec, poll_interval_sec, artifact_grace_sec, stack,
        )
        outcome = _outcome(result, artifact, artifact_validator, command, scratch)
        _publish_watchdog_finish(result, outcome)
        after = snapshot_protected_paths(protected_paths, reject_root_links=False)
        drifted = _diff_protected(before, after)
        if drifted:
            raise WatchdogTamperError("workspace_tamper_detected", drifted, outcome=outcome)
        return outcome


def make_watched_probe_driver(argv_builder, response_parser, *, idle_timeout_sec=15.0, wall_timeout_sec=45.0, poll_interval_sec=0.05, isolation_flags=(), blocked_env_keys=(), forced_env=None, protected_paths=()):
    if not callable(argv_builder) or not callable(response_parser):
        raise WatchdogConfigError("invalid_probe_callbacks")
    _validate_timeouts(idle_timeout_sec, wall_timeout_sec, poll_interval_sec, 0.0)
    compile_headless_argv(("probe",), isolation_flags=isolation_flags)
    build_headless_env({}, blocked_env_keys=blocked_env_keys, forced_env=forced_env)
    snapshot_protected_paths(protected_paths, reject_root_links=True)
    def _driver(spec, executable):
        outcome = run_watched_headless_subprocess(
            argv_builder(spec, executable), idle_timeout_sec=idle_timeout_sec,
            wall_timeout_sec=wall_timeout_sec, poll_interval_sec=poll_interval_sec,
            isolation_flags=isolation_flags, blocked_env_keys=blocked_env_keys,
            forced_env=forced_env, protected_paths=protected_paths,
        )
        if outcome["status"] != "completed":
            raise WatchdogExecutionError(outcome["status"], outcome)
        raw_parsed = response_parser(spec, executable, outcome)
        if not isinstance(raw_parsed, Mapping):
            raise WatchdogExecutionError("invalid_probe_response", outcome)
        parsed = dict(raw_parsed)
        if parsed.get("executable_sha256") is None:
            parsed["executable_sha256"] = _sha256(executable)
        return parsed
    return _driver
