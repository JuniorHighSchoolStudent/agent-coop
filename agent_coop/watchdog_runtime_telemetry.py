"""层 5 被动看门狗运行遥测：锁自由旁路，失败不打断被观察的开发任务。"""

import ctypes
import json
import os
import time
from pathlib import Path

WATCHDOG_TELEMETRY_SCHEMA = "watchdog-runtime-telemetry/1"
_RECENT_EVENT_CAP = 25
WATCHDOG_TIMEOUT_STATUSES = frozenset({"idle_stalled", "wall_timed_out", "idle_timeout", "wall_timeout"})
_TIMEOUT_STATUSES = WATCHDOG_TIMEOUT_STATUSES
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259


def default_telemetry_path(home_dir: Path | None = None) -> Path:
    override = os.environ.get("AGENT_COOP_WATCHDOG_TELEMETRY_PATH")
    if override:
        return Path(override)
    base = Path(home_dir) if home_dir is not None else Path.home()
    return base / ".agent-coop" / "watchdog-telemetry.json"


def is_pid_alive(pid: int) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    if os.name == "nt":
        try:
            return _windows_pid_alive(pid)
        except OSError:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _windows_pid_alive(pid: int) -> bool:
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
    kernel.GetExitCodeProcess.restype = ctypes.c_int
    kernel.GetExitCodeProcess.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
    kernel.CloseHandle.restype = ctypes.c_int
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False
    code = ctypes.c_ulong()
    try:
        queried = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        return bool(queried) and int(code.value) == _STILL_ACTIVE
    finally:
        kernel.CloseHandle(handle)


def _blank_state() -> dict:
    return {"schema": WATCHDOG_TELEMETRY_SCHEMA, "active": [], "recent_events": []}


def _cap_recent(state: dict) -> None:
    events = state["recent_events"]
    if len(events) > _RECENT_EVENT_CAP:
        del events[:-_RECENT_EVENT_CAP]


def _entries(value) -> list:
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, dict)]


def _load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _blank_state()
    except (UnicodeError, ValueError):
        return _blank_state()
    if not isinstance(data, dict):
        return _blank_state()
    return {
        "schema": WATCHDOG_TELEMETRY_SCHEMA,
        "active": _entries(data.get("active")),
        "recent_events": _entries(data.get("recent_events")),
    }


def _store_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = json.dumps(state, ensure_ascii=False, sort_keys=True).encode("utf-8")
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        temporary.write_bytes(blob)
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _reap_dead_active(state: dict) -> None:
    now = time.time()
    live = []
    for entry in state["active"]:
        if is_pid_alive(entry.get("pid")):
            live.append(entry)
            continue
        moved = dict(entry)
        moved["status"] = "orphaned_process_exited"
        moved["finished_at"] = now
        state["recent_events"].append(moved)
    state["active"] = live
    _cap_recent(state)


def _append_active(state, run_id, pid, argv, cwd, idle_timeout_sec, wall_timeout_sec) -> None:
    head = ""
    try:
        if argv:
            head = Path(argv[0]).name
    except (TypeError, ValueError, OSError):
        head = ""
    state["active"].append({
        "run_id": str(run_id),
        "pid": int(pid),
        "command_head": head,
        "cwd": str(cwd or ""),
        "started_at": time.time(),
        "idle_timeout_sec": float(idle_timeout_sec),
        "wall_timeout_sec": float(wall_timeout_sec),
    })


def _append_finish(state, run_id, status, returncode, elapsed_sec, qualified_stop_proven) -> None:
    token = str(run_id)
    state["active"] = [entry for entry in state["active"] if str(entry.get("run_id", "")) != token]
    state["recent_events"].append({
        "run_id": token,
        "status": str(status),
        "returncode": None if returncode is None else int(returncode),
        "elapsed_sec": round(float(elapsed_sec), 3),
        "finished_at": time.time(),
        "qualified_stop_proven": bool(qualified_stop_proven),
    })
    _cap_recent(state)


def _live_processes(active, now: float) -> list:
    live = []
    for entry in active:
        if not is_pid_alive(entry.get("pid")):
            continue
        item = dict(entry)
        try:
            elapsed = max(0.0, now - float(item.get("started_at")))
        except (TypeError, ValueError, OverflowError):
            elapsed = 0.0
        item["elapsed_sec"] = round(elapsed, 2)
        live.append(item)
    return live


def _observer_snapshot(active, events) -> dict:
    now = time.time()
    live_active = _live_processes(active, now)
    recent_events = list(events)
    recent_timeouts = [event for event in recent_events if event.get("status") in _TIMEOUT_STATUSES]
    if live_active:
        execution_state = "running"
    elif recent_timeouts:
        execution_state = "watchdog_intervened"
    else:
        execution_state = "idle"
    return {
        "schema": WATCHDOG_TELEMETRY_SCHEMA,
        "execution_state": execution_state,
        "active_count": len(live_active),
        "active_processes": live_active,
        "recent_events": recent_events,
        "recent_timeout_kills": len(recent_timeouts),
    }


def record_watched_start(*, run_id: str, pid: int, argv: tuple[str, ...] | list[str], cwd: str | None, idle_timeout_sec: float, wall_timeout_sec: float, telemetry_path: Path | None = None) -> None:
    try:
        path = default_telemetry_path() if telemetry_path is None else Path(telemetry_path)
        state = _load_state(path)
        _reap_dead_active(state)
        _append_active(state, run_id, pid, argv, cwd, idle_timeout_sec, wall_timeout_sec)
        _store_state(path, state)
    except (OSError, ValueError, TypeError, OverflowError):
        return


def record_watched_finish(*, run_id: str, status: str, returncode: int | None, elapsed_sec: float, qualified_stop_proven: bool = False, telemetry_path: Path | None = None) -> None:
    try:
        path = default_telemetry_path() if telemetry_path is None else Path(telemetry_path)
        state = _load_state(path)
        _append_finish(state, run_id, status, returncode, elapsed_sec, qualified_stop_proven)
        _store_state(path, state)
    except (OSError, ValueError, TypeError, OverflowError):
        return


def read_dev_execution_telemetry(*, telemetry_path: Path | None = None) -> dict:
    try:
        path = default_telemetry_path() if telemetry_path is None else Path(telemetry_path)
        if not path.is_file():
            return _observer_snapshot([], [])
        state = _load_state(path)
        return _observer_snapshot(state["active"], state["recent_events"])
    except (OSError, ValueError, TypeError, OverflowError):
        return _observer_snapshot([], [])
