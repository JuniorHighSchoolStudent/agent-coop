"""Independent non-blocking dashboard monitoring service."""
from __future__ import annotations

import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.error import HTTPError

from .dashboard_server import _maybe_open_browser, probe_coop_dashboard_api
from .layered_config_manager import default_project_config_path
from .onboarded_project_registry import build_dashboard_binding, register_onboarded_project
from .watchdog_runtime_telemetry import is_pid_alive

DASHBOARD_SERVICE_SCHEMA = "dashboard-monitoring-service/1"
_PACKAGE_ROOT = str(Path(__file__).resolve().parent.parent)


class DashboardServiceError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code

def default_service_state_path(home_dir: Path | None = None) -> Path:
    override = os.environ.get("AGENT_COOP_DASHBOARD_SERVICE_PATH")
    if override:
        return Path(override)
    base = Path(home_dir) if home_dir else Path.home()
    return base / ".agent-coop" / "dashboard-service.json"

def _service_file(service_state_path: Path | None) -> Path:
    if service_state_path is not None:
        return Path(service_state_path)
    return default_service_state_path()

def _read_service_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}

def _discard_temp(handle: int, tmp_name: str) -> None:
    try:
        os.close(handle)
    except OSError:
        pass
    try:
        os.unlink(tmp_name)
    except OSError:
        pass

def _atomic_write_json(path: Path, document: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    handle, tmp_name = tempfile.mkstemp(prefix=".dashboard-service-", dir=str(path.parent))
    try:
        os.write(handle, payload)
        os.close(handle)
        os.replace(tmp_name, path)
    except BaseException:
        _discard_temp(handle, tmp_name)
        raise

def _remove_state(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass

def _choose_service_port(preferred_port: int) -> int:
    if preferred_port > 0 and probe_coop_dashboard_api(preferred_port):
        return preferred_port
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if preferred_port > 0:
            try:
                sock.bind(("127.0.0.1", int(preferred_port)))
                return int(preferred_port)
            except OSError:
                sock.close()
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()

def _project_label(project_id: str | None, root: Path) -> str:
    if isinstance(project_id, str) and project_id.strip():
        return project_id.strip()
    return root.resolve().name or "project"

def _status_root(project_root: Path | None, stored: dict) -> Path:
    if project_root is not None:
        return Path(project_root)
    primary = stored.get("primary_root")
    if isinstance(primary, str) and primary.strip():
        return Path(primary)
    return Path(".")

def _mark_binding(label: str, root: Path, port: int, online: bool) -> dict:
    binding = build_dashboard_binding(label, root, int(port), probe_live=False)
    binding["server_running"] = bool(online)
    return binding

def _resolved_registry(registry_path: Path | None) -> Path | None:
    if registry_path is not None:
        return Path(registry_path)
    override = os.environ.get("AGENT_COOP_REGISTRY_PATH")
    return Path(override) if override else None

def _register_root(root: Path, project_id: str | None, port: int, registry_path: Path | None, project_config_path: Path | None) -> str:
    label = _project_label(project_id, root)
    cfg = project_config_path or default_project_config_path(root)
    register_onboarded_project(label, root, cfg, "observe", port if port > 0 else 8765, registry_path=registry_path)
    return label

def get_dashboard_service_status(project_root: Path | None = None, *, port: int | None = None, project_id: str | None = None, service_state_path: Path | None = None) -> dict:
    stored = _read_service_state(_service_file(service_state_path))
    stored_pid, stored_port = stored.get("pid"), stored.get("port")
    started_at = stored.get("started_at")
    check_port = int(port if port is not None else (stored_port or 8765))
    online = probe_coop_dashboard_api(check_port)
    pid_alive = is_pid_alive(stored_pid) if stored_pid else False
    root = _status_root(project_root, stored)
    binding = _mark_binding(_project_label(project_id, root), root, check_port, online)
    return {"schema": DASHBOARD_SERVICE_SCHEMA, "role": "independent_monitoring_service", "decoupled_from_dev_tasks": True, "online": online, "pid": stored_pid if online else None, "pid_alive": pid_alive, "port": check_port, "started_at": started_at if online else None, "dashboard_binding": binding}

def _reuse_running(label: str, root: Path, port: int, open_browser: bool) -> dict:
    binding = _mark_binding(label, root, port, True)
    if open_browser and os.environ.get("AGENT_COOP_NO_BROWSER") != "1":
        _maybe_open_browser(binding["dashboard_url"], True)
    return {"schema": DASHBOARD_SERVICE_SCHEMA, "role": "independent_monitoring_service", "decoupled_from_dev_tasks": True, "service_action": "reused_running", "online": True, "port": int(port), "dashboard_binding": binding}

def _child_argv(root: Path, port: int, global_config_path: Path | None, project_config_path: Path | None, candidates_path: Path | None) -> list[str]:
    argv = [sys.executable, "-B", "-m", "agent_coop", "dashboard", str(root), "--foreground", "--port", str(port), "--no-open"]
    for flag, value in (("--global-config", global_config_path), ("--project-config", project_config_path), ("--candidates", candidates_path)):
        if value is not None:
            argv.extend((flag, str(value)))
    return argv

def _child_env(ctrl_token: str, registry_path: Path | None) -> dict:
    env = os.environ.copy()
    previous = env.get("PYTHONPATH")
    env["PYTHONPATH"] = _PACKAGE_ROOT if not previous else _PACKAGE_ROOT + os.pathsep + previous
    env["AGENT_COOP_SERVICE_CONTROL_TOKEN"] = ctrl_token
    env["AGENT_COOP_NO_BROWSER"] = "1"
    if registry_path is not None:
        env["AGENT_COOP_REGISTRY_PATH"] = str(registry_path)
    return env

def _spawn_detached(argv: list[str], env: dict) -> subprocess.Popen:
    kwargs = {"cwd": _PACKAGE_ROOT, "env": env, "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(argv, **kwargs)

def _poll_probe(port: int, *, expect_online: bool, timeout_sec: float) -> bool:
    deadline = time.monotonic() + timeout_sec
    while True:
        online = probe_coop_dashboard_api(int(port), timeout_sec=0.25)
        if online is expect_online:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)

def _stop_child(child: subprocess.Popen) -> None:
    try:
        child.kill()
    except OSError:
        return
    try:
        child.wait(timeout=1.5)
    except subprocess.TimeoutExpired:
        return

def _launch_detached(resolved: Path, label: str, actual_port: int, open_browser: bool, registry_path: Path | None, service_state_path: Path | None, global_config_path: Path | None, project_config_path: Path | None, candidates_path: Path | None) -> dict:
    ctrl_token = secrets.token_urlsafe(24)
    child = _spawn_detached(_child_argv(resolved, actual_port, global_config_path, project_config_path, candidates_path), _child_env(ctrl_token, registry_path))
    if not _poll_probe(actual_port, expect_online=True, timeout_sec=5.0):
        _stop_child(child)
        raise DashboardServiceError("dashboard_service_start_timeout")
    started_at = time.time()
    _atomic_write_json(_service_file(service_state_path), {"schema": DASHBOARD_SERVICE_SCHEMA, "pid": child.pid, "port": actual_port, "control_token": ctrl_token, "started_at": started_at, "primary_root": str(resolved)})
    binding = _mark_binding(label, resolved, actual_port, True)
    if open_browser and os.environ.get("AGENT_COOP_NO_BROWSER") != "1":
        _maybe_open_browser(binding["dashboard_url"], True)
    return {"schema": DASHBOARD_SERVICE_SCHEMA, "role": "independent_monitoring_service", "decoupled_from_dev_tasks": True, "service_action": "started_detached", "online": True, "pid": child.pid, "pid_alive": True, "port": actual_port, "started_at": started_at, "dashboard_binding": binding}

def start_dashboard_service(project_root: Path, port: int = 8765, *, open_browser: bool = False, project_id: str | None = None, registry_path: Path | None = None, service_state_path: Path | None = None, global_config_path: Path | None = None, project_config_path: Path | None = None, candidates_path: Path | None = None) -> dict:
    resolved = Path(project_root).resolve()
    reg = _resolved_registry(registry_path)
    label = _register_root(resolved, project_id, port, reg, project_config_path)
    if port > 0 and probe_coop_dashboard_api(port):
        return _reuse_running(label, resolved, port, open_browser)
    actual_port = _choose_service_port(port)
    if actual_port != port:
        label = _register_root(resolved, project_id, actual_port, reg, project_config_path)
    return _launch_detached(resolved, label, actual_port, open_browser, reg, service_state_path, global_config_path, project_config_path, candidates_path)

def _post_shutdown(port: int, ctrl_token: str) -> bool:
    request = urllib.request.Request(
        f"http://127.0.0.1:{int(port)}/api/v1/service/shutdown", data=b"{}", method="POST",
        headers={"X-Coop-Service-Control-Token": ctrl_token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=1.5) as response:
            data = json.loads(response.read().decode("utf-8"))
            return response.status == 200 and isinstance(data, dict) and data.get("stopping") is True
    except (HTTPError, OSError, ValueError):
        return False

def _maybe_signal_stop(target_port: int, stored_port: object, stored_pid: object) -> None:
    if not stored_pid or target_port != stored_port or not is_pid_alive(stored_pid):
        return
    try:
        os.kill(int(stored_pid), signal.SIGTERM)
    except OSError:
        return
    _poll_probe(target_port, expect_online=False, timeout_sec=1.5)

def stop_dashboard_service(*, port: int | None = None, service_state_path: Path | None = None) -> dict:
    path = _service_file(service_state_path)
    stored = _read_service_state(path)
    stored_pid, stored_port = stored.get("pid"), stored.get("port")
    ctrl_token = stored.get("control_token")
    target_port = int(port if port is not None else (stored_port or 8765))
    same_port = stored_port is None or int(target_port) == int(stored_port)
    if not probe_coop_dashboard_api(target_port):
        if same_port:
            _remove_state(path)
        return {"schema": DASHBOARD_SERVICE_SCHEMA, "service_action": "already_stopped", "online": False, "port": target_port}
    shutdown_accepted = False
    if isinstance(ctrl_token, str) and ctrl_token:
        shutdown_accepted = _post_shutdown(target_port, ctrl_token)
        if shutdown_accepted:
            _poll_probe(target_port, expect_online=False, timeout_sec=2.5)
    if shutdown_accepted and probe_coop_dashboard_api(target_port):
        _maybe_signal_stop(target_port, stored_port, stored_pid)
    still_online = probe_coop_dashboard_api(target_port)
    if not still_online and same_port:
        _remove_state(path)
    action = "stopped" if not still_online else "stop_unowned_server_refused"
    return {"schema": DASHBOARD_SERVICE_SCHEMA, "service_action": action, "online": still_online, "port": target_port}
