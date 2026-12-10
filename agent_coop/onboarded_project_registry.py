"""Onboarded project registry and loopback dashboard binding."""
from __future__ import annotations

import json
import os
import socket
import tempfile
import urllib.parse
from pathlib import Path

ONBOARDED_REGISTRY_SCHEMA = "onboarded-projects-registry/1"


def default_registry_path(home_dir: Path | None = None) -> Path:
    override = os.environ.get("AGENT_COOP_REGISTRY_PATH")
    if override:
        return Path(override)
    base = Path(home_dir) if home_dir is not None else Path.home()
    return base / ".agent-coop" / "onboarded-projects.json"


def probe_loopback_dashboard_running(port: int = 8765, timeout_sec: float = 0.2) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout_sec):
            return True
    except OSError:
        return False


def build_dashboard_binding(project_id: str, target_root: Path, port: int = 8765, *, probe_live: bool = True) -> dict:
    resolved = Path(target_root).resolve()
    quoted = urllib.parse.quote(project_id, safe="")
    live = probe_loopback_dashboard_running(int(port)) if probe_live else False
    return {
        "host": "127.0.0.1",
        "port": int(port),
        "project_id": project_id,
        "target_root": str(resolved),
        "dashboard_url": f"http://127.0.0.1:{int(port)}/?project={quoted}",
        "archify_workflow_url": f"http://127.0.0.1:{int(port)}/archify/workflow?project={quoted}",
        "server_running": live,
        "start_server_command": f'python -m agent_coop dashboard --project "{resolved}" --port {int(port)}',
    }


def _registry_file(registry_path: Path | None) -> Path:
    if registry_path is None:
        return default_registry_path()
    return Path(registry_path)


def _coerce_projects(payload: object) -> dict:
    if not isinstance(payload, dict):
        return {}
    nested = payload.get("projects")
    if isinstance(nested, dict):
        return dict(nested)
    if payload.get("schema") is not None or not payload:
        return {}
    if all(isinstance(value, dict) for value in payload.values()):
        return dict(payload)
    return {}


def _load_projects(reg: Path) -> dict:
    try:
        payload = json.loads(reg.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    return _coerce_projects(payload)


def _discard_temp(handle: int, tmp_name: str) -> None:
    try:
        os.close(handle)
    except OSError:
        pass
    try:
        os.unlink(tmp_name)
    except OSError:
        pass


def _atomic_write(reg: Path, document: dict) -> None:
    reg.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    handle, tmp_name = tempfile.mkstemp(prefix=".registry-", dir=str(reg.parent))
    try:
        os.write(handle, text.encode("utf-8"))
        os.fsync(handle)
        os.close(handle)
        os.replace(tmp_name, reg)
    except BaseException:
        _discard_temp(handle, tmp_name)
        raise


def _write_registry(reg: Path, projects: dict) -> None:
    _atomic_write(reg, {"schema": ONBOARDED_REGISTRY_SCHEMA, "projects": projects})


def _stored_entry(project_id: str, target_root: Path, config_path: Path, mode: str, dashboard_port: int) -> dict:
    return {
        "project_id": project_id,
        "target_root": str(Path(target_root).resolve()),
        "config_path": str(Path(config_path).resolve()),
        "mode": mode,
        "dashboard_port": int(dashboard_port),
    }


def register_onboarded_project(project_id: str, target_root: Path, config_path: Path, mode: str, dashboard_port: int = 8765, *, registry_path: Path | None = None) -> dict:
    reg = _registry_file(registry_path)
    projects = _load_projects(reg)
    entry = _stored_entry(project_id, target_root, config_path, mode, dashboard_port)
    projects[project_id] = entry
    _write_registry(reg, projects)
    return entry


def _usable_root(raw: object) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    root = Path(raw)
    if root.is_symlink() or not root.is_dir():
        return None
    return str(root.resolve())


def _public_entry(entry: object) -> dict | None:
    if not isinstance(entry, dict):
        return None
    resolved = _usable_root(entry.get("target_root"))
    project_id = entry.get("project_id")
    if resolved is None or not isinstance(project_id, str) or not project_id.strip():
        return None
    public = dict(entry)
    public["project_id"] = project_id
    public["target_root"] = resolved
    return public


def _collapse(entries: list[dict]) -> list[dict]:
    positions: dict[str, int] = {}
    collapsed: list[dict] = []
    for entry in entries:
        root = entry["target_root"]
        slot = positions.get(root)
        if slot is None:
            positions[root] = len(collapsed)
            collapsed.append(entry)
            continue
        collapsed[slot] = entry
    return collapsed


def _synthetic_entry(project_id: str, resolved: str) -> dict:
    return {
        "project_id": project_id,
        "target_root": resolved,
        "config_path": "",
        "mode": "",
        "dashboard_port": 8765,
    }


def _place_primary(entries: list[dict], primary_root: Path | None) -> list[dict]:
    if primary_root is None or not Path(primary_root).is_dir():
        return entries
    resolved = str(Path(primary_root).resolve())
    matched = [entry for entry in entries if entry["target_root"] == resolved]
    name = Path(resolved).name or "project"
    primary = dict(matched[-1]) if matched else _synthetic_entry(name, resolved)
    rest = [entry for entry in entries if entry["target_root"] != resolved]
    return [primary, *rest]


def list_registered_projects(*, registry_path: Path | None = None, primary_root: Path | None = None) -> list[dict]:
    projects = _load_projects(_registry_file(registry_path))
    listed = [item for item in (_public_entry(row) for row in projects.values()) if item is not None]
    return _place_primary(_collapse(listed), primary_root)


def resolve_registered_project(selector: str | None, primary_root: Path, *, registry_path: Path | None = None) -> dict:
    entries = list_registered_projects(registry_path=registry_path, primary_root=primary_root)
    if selector is None or not str(selector).strip():
        return entries[0]
    wanted = str(selector).strip()
    for entry in entries:
        if entry["project_id"] == wanted:
            return entry
    raise ValueError("unknown_registered_project")
