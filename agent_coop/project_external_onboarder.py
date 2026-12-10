"""Read-only external project inspection and onboarding receipts."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

from agent_coop.fenced_workspace_commit import FencedEpochCoordinator
from agent_coop.project_swimlane_topology import discover_repository_business_domains
from .onboarded_project_registry import build_dashboard_binding, register_onboarded_project

PROJECT_SNAPSHOT_SCHEMA = "external-project-snapshot/1"
ONBOARDING_RECEIPT_SCHEMA = "external-project-onboarding-receipt/1"
STANDARD_DOC_CANDIDATES = ("AGENTS.md", "README.md", "WORKFLOW.md", "docs/design.md", "docs/roadmap.md")
_PYTHON_MARKERS = ("pyproject.toml", "setup.py", "pytest.ini", "tests")
_CONFIG_NAME = "project-config.json"
_SNAPSHOT_NAME = "project-snapshot.json"
_ONBOARD_WORK_REF = "external-project-onboard"
_ONBOARD_CLAIM = "onboard-snapshot"
_OTHER_GATES = (
    ("node", "package.json", ("npm", "test")),
    ("rust", "Cargo.toml", ("cargo", "test")),
    ("go", "go.mod", ("go", "test", "./...")),
)

class ExternalOnboardingError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code

def _require_directory(target_root: Path) -> Path:
    root = Path(target_root)
    if root.is_symlink() or not root.is_dir():
        raise ExternalOnboardingError("invalid_target_root")
    return root

def _git_line(root: Path, args: list[str]) -> str | None:
    command = ["git", "-C", str(root), *args]
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=10, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None

def _git_identity(root: Path) -> tuple[bool, str | None, str | None]:
    if not (root / ".git").exists():
        return False, None, None
    branch = _git_line(root, ["rev-parse", "--abbrev-ref", "HEAD"])
    head = _git_line(root, ["rev-parse", "HEAD"])
    if branch is None or head is None:
        return True, None, None
    return True, branch, head

def _uses_pytest(root: Path) -> bool:
    if (root / "pytest.ini").is_file():
        return True
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return False
    return "[tool.pytest" in pyproject.read_text(encoding="utf-8", errors="ignore")

def _python_gate(root: Path) -> list[str] | None:
    if not any((root / name).exists() for name in _PYTHON_MARKERS):
        return None
    if (root / "agent_coop").is_dir():
        return ["python", "-B", "-m", "agent_coop", "verify"]
    if _uses_pytest(root):
        return ["python", "-m", "pytest"]
    return ["python", "-m", "unittest", "discover"]

def _ecosystem_gates(root: Path) -> tuple[list[str], list[list[str]]]:
    ecosystems: list[str] = []
    commands: list[list[str]] = []
    python_gate = _python_gate(root)
    if python_gate is not None:
        ecosystems.append("python")
        commands.append(python_gate)
    for name, marker, command in _OTHER_GATES:
        if (root / marker).is_file():
            ecosystems.append(name)
            commands.append(list(command))
    return ecosystems, commands

def _detected_docs(root: Path) -> tuple[list[dict[str, str]], list[str]]:
    docs: list[dict[str, str]] = []
    protected: list[str] = []
    for relative in STANDARD_DOC_CANDIDATES:
        path = root / relative
        if not path.is_file():
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        docs.append({"path": relative, "sha256": digest})
        protected.append(relative)
    return docs, protected

def _existing_config(root: Path) -> tuple[bool, str | None]:
    candidates = (
        root / "coordination" / _CONFIG_NAME,
        root / ".git" / "agent-coop" / _CONFIG_NAME,
    )
    for path in candidates:
        if path.is_file():
            return True, str(path.resolve())
    return False, None

def inspect_external_project(target_root: Path) -> dict:
    root = _require_directory(target_root).resolve()
    is_git, branch, head = _git_identity(root)
    ecosystems, commands = _ecosystem_gates(root)
    docs, protected = _detected_docs(root)
    onboarded, config_path = _existing_config(root)
    lanes, stages = discover_repository_business_domains(root, commands)
    return {
        "schema": PROJECT_SNAPSHOT_SCHEMA,
        "project_id": root.name,
        "target_root": str(root),
        "is_git_repo": is_git,
        "git_branch": branch,
        "git_head": head,
        "detected_ecosystems": ecosystems,
        "recommended_gate_commands": commands,
        "detected_docs": docs,
        "protected_paths": protected,
        "already_onboarded": onboarded,
        "existing_config_path": config_path,
        "discovered_swimlanes": lanes,
        "discovered_workflow_stages": stages,
    }

def _resolve_project_id(project_id: str | None, inspection: dict) -> str:
    if isinstance(project_id, str) and project_id.strip():
        return project_id.strip()
    return str(inspection["project_id"])

def _output_dir(root: Path, mode: str, state_dir: Path | None) -> tuple[Path, bool]:
    if state_dir is not None:
        return Path(state_dir).resolve(), True
    if mode == "observe":
        if (root / ".git").is_dir():
            return root / ".git" / "agent-coop", True
        return root / ".agent-coop", False
    return root / "coordination", False

def _project_config(pid: str, mode: str, inspection: dict, dashboard_port: int) -> dict:
    return {
        "schema": "project-coop-config/1",
        "project_id": pid,
        "mode": mode,
        "gate_commands": inspection["recommended_gate_commands"],
        "protected_paths": inspection["protected_paths"],
        "swimlanes": inspection["discovered_swimlanes"],
        "workflow_stages": inspection["discovered_workflow_stages"],
        "quorum_min_reviewers": 3,
        "quorum_min_supervisors": 2,
        "dashboard_port": dashboard_port,
    }

def _json_bytes(payload: dict) -> bytes:
    text = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False)
    return (text + "\n").encode("utf-8")

def _atomic_replace(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".onboard-")
    try:
        stream = os.fdopen(handle, "wb")
    except BaseException:
        os.close(handle)
        os.unlink(tmp_name)
        raise
    try:
        with stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        os.unlink(tmp_name)
        raise
    os.replace(tmp_name, path)

def _write_wal_files(coord, root: Path, journal: Path, epoch: int, files: list[tuple[str, bytes]]) -> None:
    for relative, payload in files:
        coord.write_file(
            root, journal, work_ref=_ONBOARD_WORK_REF, claim_id=_ONBOARD_CLAIM,
            epoch=epoch, rel_path=relative, content_bytes=payload)

def _wal_publish(root: Path, out_dir: Path, files: list[tuple[str, bytes]]) -> None:
    journal = out_dir / ".runtime" / "onboard_wal"
    coord = FencedEpochCoordinator(journal_dir=journal)
    epoch = coord.reserve_next_inactive_epoch(_ONBOARD_WORK_REF, _ONBOARD_CLAIM)
    try:
        _write_wal_files(coord, root.resolve(), journal, epoch, files)
    finally:
        coord.revoke_token(_ONBOARD_WORK_REF, qualified_stop_proven=True)

def _relative_payloads(root: Path, payloads: tuple) -> list[tuple[str, bytes]]:
    resolved = root.resolve()
    return [
        (path.resolve().relative_to(resolved).as_posix(), _json_bytes(body))
        for path, body in payloads
    ]

def _publish(root, out_dir, payloads, *, use_wal: bool) -> None:
    if use_wal:
        _wal_publish(root, out_dir, _relative_payloads(root, payloads))
        return
    for path, body in payloads:
        _atomic_replace(path, _json_bytes(body))

def _receipt(pid, mode, root, cfg_path, snap_path, clean, config, inspection, binding, status, preserved) -> dict:
    return {
        "schema": ONBOARDING_RECEIPT_SCHEMA, "project_id": pid, "mode": mode,
        "target_root": str(root), "config_path": str(cfg_path), "snapshot_path": str(snap_path),
        "zero_tracked_tree_pollution": clean, "project_config": config, "inspection": inspection,
        "dashboard_binding": binding, "onboarding_status": status, "config_preserved": preserved,
    }

def _require_dashboard_port(dashboard_port: int) -> int:
    if type(dashboard_port) is int and 1024 <= dashboard_port <= 65535:
        return dashboard_port
    raise ExternalOnboardingError("dashboard_port_invalid")

def _load_existing_config(cfg_path: Path) -> dict:
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        data = None
    if not isinstance(data, dict):
        raise ExternalOnboardingError("invalid_existing_project_config")
    return data

def _reused_fields(project_id, existing, inspection, requested_port, mode):
    explicit = project_id.strip() if isinstance(project_id, str) and project_id.strip() else ""
    stored_id = existing.get("project_id")
    stored_ok = stored_id.strip() if isinstance(stored_id, str) and stored_id.strip() else ""
    pid = explicit or stored_ok or str(inspection["project_id"])
    stored_port = existing.get("dashboard_port")
    valid_port = stored_port if type(stored_port) is int and 1024 <= stored_port <= 65535 else 8765
    port = requested_port if requested_port is not None else valid_port
    stored_mode = existing.get("mode")
    return pid, port, stored_mode if stored_mode in ("observe", "active") else mode

def _bind_receipt(pid, mode, root, cfg_path, snap_path, clean, config, inspection, port, registry_path, status, preserved):
    register_onboarded_project(pid, root, cfg_path, mode, port, registry_path=registry_path)
    binding = build_dashboard_binding(pid, root, port)
    return _receipt(pid, mode, root, cfg_path, snap_path, clean, config, inspection, binding, status, preserved)

def onboard_external_project(target_root: Path, *, mode: str = "observe", project_id: str | None = None, state_dir: Path | None = None, force_update: bool = False, dashboard_port: int | None = None, registry_path: Path | None = None, reuse_existing: bool = True) -> dict:
    if mode not in ("observe", "active"):
        raise ExternalOnboardingError("invalid_onboarding_mode")
    requested_port = _require_dashboard_port(dashboard_port) if dashboard_port is not None else None
    inspection = inspect_external_project(target_root)
    root = Path(inspection["target_root"])
    out_dir, clean = _output_dir(root, mode, state_dir)
    cfg_path = out_dir / _CONFIG_NAME
    snap_path = out_dir / _SNAPSHOT_NAME
    existed = cfg_path.is_file()
    use_wal = mode == "active" and state_dir is None
    if existed and not force_update:
        if not reuse_existing:
            raise ExternalOnboardingError("already_onboarded")
        existing = _load_existing_config(cfg_path)
        pid, port, effective_mode = _reused_fields(project_id, existing, inspection, requested_port, mode)
        _publish(root, out_dir, ((snap_path, inspection),), use_wal=use_wal)
        return _bind_receipt(pid, effective_mode, root, cfg_path, snap_path, clean, existing, inspection, port, registry_path, "reused_existing", True)
    port = requested_port if requested_port is not None else 8765
    pid = _resolve_project_id(project_id, inspection)
    config = _project_config(pid, mode, inspection, port)
    _publish(root, out_dir, ((snap_path, inspection), (cfg_path, config)), use_wal=use_wal)
    status = "force_updated" if existed else "created"
    return _bind_receipt(pid, mode, root, cfg_path, snap_path, clean, config, inspection, port, registry_path, status, False)
