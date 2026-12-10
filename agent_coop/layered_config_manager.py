"""Layered global and project configuration with fail-closed validation."""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

from .capability_discovery_allocator import AllocationHoldError, allocate_diverse_topology
from .fenced_workspace_commit import FencedEpochCoordinator, FencingError
from .pool_gate_policy import PoolGatePolicyError, normalize_pool_gates
from .project_swimlane_topology import ProjectSwimlaneError, validate_swimlane_declarations
from .user_selection_policy import (
    SELECTION_POLICY_SCHEMA, SelectionPolicyError, apply_user_selection_policy,
    normalize_pool_usage_weights, validate_selection_policy,
)

GLOBAL_USER_CONFIG_SCHEMA = "user-global-config/1"
PROJECT_COOP_CONFIG_SCHEMA = "project-coop-config/1"
EFFECTIVE_CONFIG_VIEW_SCHEMA = "effective-layered-config/1"
_DICT_FIELDS = ("pool_gates", "pool_usage_weights", "pool_concurrency_limits", "audit_role_min_tiers")
_POLICY_ERRORS = (SelectionPolicyError, PoolGatePolicyError)
_HOLD_ERRORS = (AllocationHoldError, SelectionPolicyError, PoolGatePolicyError, ValueError)
_SOURCES = frozenset({"official", "custom"})
_MODES = frozenset({"observe", "active"})
_PREFS = frozenset({"capability_first", "cost_first"})
_IN_FLIGHT = "existing_attempts_keep_pinned_version"


class LayeredConfigError(ValueError):
    def __init__(self, code: str, message: str = ""):
        self.code = code
        super().__init__(message or code)


def default_global_config_path(home_dir: Path | None = None) -> Path:
    base = Path(home_dir) if home_dir is not None else Path.home()
    return base / ".agent-coop" / "user-config.json"


def default_project_config_path(project_root: Path) -> Path:
    root = Path(project_root)
    coord_cfg = root / "coordination" / "project-config.json"
    obs_cfg = root / ".git" / "agent-coop" / "project-config.json"
    if coord_cfg.is_file():
        return coord_cfg
    if obs_cfg.is_file():
        return obs_cfg
    return coord_cfg


def _defaults(project_root: Path) -> dict:
    name = Path(project_root).resolve().name or "project"
    return {
        "enforce_pool_gates": True, "default_pool_enabled": True, "pool_gates": {},
        "pool_usage_weights": {}, "pool_concurrency_limits": {}, "allowed_model_sources": None,
        "audit_role_min_tiers": {"REVIEW": "tier_s1", "SUP": "tier_s1"},
        "ranking_preference": "capability_first", "project_id": name, "mode": "observe",
        "gate_commands": [], "protected_paths": [], "watchdog_idle_timeout_sec": 60.0,
        "watchdog_wall_timeout_sec": 300.0, "quorum_min_reviewers": 3,
        "quorum_min_supervisors": 2, "dashboard_port": 8765,
        "swimlanes": [], "workflow_stages": [],
    }


_FIELDS = frozenset(_defaults(Path("project")))


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical_digest(payload: dict) -> str:
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return _digest(text.encode("utf-8"))


def _read_layer(path: Path, schema: str) -> tuple[dict, str | None]:
    if not path.is_file():
        return {}, None
    raw = path.read_bytes()
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise LayeredConfigError("config_json_invalid") from None
    if not isinstance(data, dict):
        raise LayeredConfigError("config_not_object")
    if data.get("schema") not in (None, schema):
        raise LayeredConfigError("invalid_config_schema")
    return data, _digest(raw)


def _merge_layer(base: dict, provenance: dict, overlay: Mapping, source: str) -> None:
    for key, value in overlay.items():
        if key == "schema":
            continue
        if key not in _FIELDS:
            raise LayeredConfigError("unknown_config_field")
        if key in _DICT_FIELDS and isinstance(value, Mapping) and isinstance(base.get(key), dict):
            merged = dict(base[key])
            merged.update(value)
            base[key] = merged
        else:
            base[key] = value
        provenance[key] = source


def _invoke(fn, value):
    try:
        return fn(value)
    except _POLICY_ERRORS as err:
        raise LayeredConfigError(err.code) from None


def _limits(value) -> dict:
    if not isinstance(value, Mapping):
        raise LayeredConfigError("pool_concurrency_limits_invalid")
    result = {}
    for key, limit in value.items():
        if not isinstance(key, str) or not key.strip() or type(limit) is not int or limit < 0:
            raise LayeredConfigError("pool_concurrency_limits_invalid")
        result[key.strip()] = limit
    return result


def _sources(value):
    if value is None:
        return None
    if isinstance(value, str) or not isinstance(value, list) or not value:
        raise LayeredConfigError("allowed_model_sources_invalid")
    if any(item not in _SOURCES for item in value):
        raise LayeredConfigError("allowed_model_sources_invalid")
    return list(value)


def _token(part) -> str:
    if not isinstance(part, str) or not part.strip():
        raise LayeredConfigError("gate_commands_invalid")
    return part


def _argv(value) -> list:
    if isinstance(value, str) or not isinstance(value, list):
        raise LayeredConfigError("gate_commands_invalid")
    commands = []
    for item in value:
        if isinstance(item, str) or not isinstance(item, list) or not item:
            raise LayeredConfigError("gate_commands_invalid")
        commands.append([_token(part) for part in item])
    return commands


def _rel(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise LayeredConfigError("protected_paths_invalid")
    text = value.strip()
    drive, _rest = os.path.splitdrive(text)
    parts = text.replace("\\", "/").split("/")
    absolute = bool(drive or text.startswith(("/", "\\")) or Path(text).is_absolute())
    if absolute or any(part in ("", ".", "..") for part in parts):
        raise LayeredConfigError("protected_paths_invalid")
    return text


def _paths(value) -> list:
    if isinstance(value, str) or not isinstance(value, list):
        raise LayeredConfigError("protected_paths_invalid")
    return [_rel(item) for item in value]


def _finite(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise LayeredConfigError("watchdog_timeout_invalid")
    return float(value)


def _timeouts(eff: dict) -> None:
    idle, wall = _finite(eff["watchdog_idle_timeout_sec"]), _finite(eff["watchdog_wall_timeout_sec"])
    if idle <= 0 or wall < idle:
        raise LayeredConfigError("watchdog_timeout_invalid")
    eff["watchdog_idle_timeout_sec"] = idle
    eff["watchdog_wall_timeout_sec"] = wall


def _int_low(value, low: int, code: str) -> int:
    if type(value) is not int or value < low:
        raise LayeredConfigError(code)
    return value


def _port(value) -> int:
    if type(value) is not int or not 1024 <= value <= 65535:
        raise LayeredConfigError("dashboard_port_invalid")
    return value


def _text(value, code: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise LayeredConfigError(code)
    return value.strip()


def _choice(value, allowed, code: str):
    if value not in allowed:
        raise LayeredConfigError(code)
    return value


def _selection_policy(eff: dict) -> dict:
    policy = {
        "schema": SELECTION_POLICY_SCHEMA,
        "enforce_pool_gates": eff["enforce_pool_gates"],
        "default_pool_enabled": eff["default_pool_enabled"],
        "pool_gates": eff["pool_gates"],
        "pool_usage_weights": eff["pool_usage_weights"],
        "allowed_model_sources": eff["allowed_model_sources"],
        "audit_role_min_tiers": eff["audit_role_min_tiers"],
        "ranking_preference": eff["ranking_preference"],
    }
    try:
        validate_selection_policy(policy)
    except _POLICY_ERRORS as err:
        raise LayeredConfigError(err.code) from None
    return policy


def _swimlanes_cfg(lanes, stages):
    try:
        return validate_swimlane_declarations(lanes, stages)
    except ProjectSwimlaneError as err:
        raise LayeredConfigError(err.code) from None


def _validate(raw: dict) -> dict:
    eff = dict(raw)
    tiers = eff["audit_role_min_tiers"]
    if not isinstance(tiers, Mapping):
        raise LayeredConfigError("invalid_selection_policy")
    eff["audit_role_min_tiers"] = dict(tiers)
    eff["pool_gates"] = _invoke(normalize_pool_gates, eff["pool_gates"])
    eff["pool_usage_weights"] = _invoke(normalize_pool_usage_weights, eff["pool_usage_weights"])
    eff["pool_concurrency_limits"] = _limits(eff["pool_concurrency_limits"])
    eff["allowed_model_sources"] = _sources(eff["allowed_model_sources"])
    eff["project_id"] = _text(eff["project_id"], "project_id_invalid")
    eff["mode"] = _choice(eff["mode"], _MODES, "mode_invalid")
    eff["ranking_preference"] = _choice(eff["ranking_preference"], _PREFS, "invalid_selection_policy")
    eff["gate_commands"] = _argv(eff["gate_commands"])
    eff["protected_paths"] = _paths(eff["protected_paths"])
    _timeouts(eff)
    eff["quorum_min_reviewers"] = _int_low(eff["quorum_min_reviewers"], 2, "quorum_invalid")
    eff["quorum_min_supervisors"] = _int_low(eff["quorum_min_supervisors"], 1, "quorum_invalid")
    eff["dashboard_port"] = _port(eff["dashboard_port"])
    eff["swimlanes"], eff["workflow_stages"] = _swimlanes_cfg(eff["swimlanes"], eff["workflow_stages"])
    _selection_policy(eff)
    return eff


def _compose(project_root: Path, global_raw: Mapping, project_raw: Mapping):
    effective = _defaults(project_root)
    provenance = {key: "default" for key in effective}
    _merge_layer(effective, provenance, global_raw, "global")
    _merge_layer(effective, provenance, project_raw, "project")
    return _validate(effective), provenance


def _locate(project_root, global_config_path, project_config_path):
    root = Path(project_root)
    g_path = default_global_config_path() if global_config_path is None else Path(global_config_path)
    p_path = default_project_config_path(root) if project_config_path is None else Path(project_config_path)
    return root, g_path, p_path


def _view(root, g_path, p_path, g_sha, p_sha, effective, provenance) -> dict:
    return {
        "schema": EFFECTIVE_CONFIG_VIEW_SCHEMA, "project_root": str(root.resolve()),
        "global_path": str(g_path), "project_path": str(p_path),
        "global_exists": g_path.is_file(), "project_exists": p_path.is_file(),
        "global_sha256": g_sha, "project_sha256": p_sha, "effective": effective,
        "provenance": provenance, "selection_policy": _selection_policy(effective),
        "effective_digest": _canonical_digest(effective),
    }


def load_effective_config(project_root: Path, *, global_config_path: Path | None = None,
                          project_config_path: Path | None = None) -> dict:
    root, g_path, p_path = _locate(project_root, global_config_path, project_config_path)
    global_raw, g_sha = _read_layer(g_path, GLOBAL_USER_CONFIG_SCHEMA)
    project_raw, p_sha = _read_layer(p_path, PROJECT_COOP_CONFIG_SCHEMA)
    effective, provenance = _compose(root, global_raw, project_raw)
    return _view(root, g_path, p_path, g_sha, p_sha, effective, provenance)


def _scope_body(path: Path, schema: str) -> dict:
    data, _sha = _read_layer(path, schema)
    return {key: value for key, value in data.items() if key != "schema"}


def _apply_mapping(updated: dict, key: str, value: Mapping) -> None:
    current = updated.get(key)
    merged = dict(current) if isinstance(current, Mapping) else {}
    for sub, sub_val in value.items():
        if sub_val is None:
            merged.pop(sub, None)
        else:
            merged[sub] = sub_val
    if merged:
        updated[key] = merged
    else:
        updated.pop(key, None)


def _apply_patch(document: Mapping, patch: Mapping) -> dict:
    updated = {key: value for key, value in document.items() if key != "schema"}
    for key, value in patch.items():
        if key == "schema":
            continue
        if key not in _FIELDS:
            raise LayeredConfigError("unknown_config_field")
        if value is None:
            updated.pop(key, None)
        elif key in _DICT_FIELDS and isinstance(value, Mapping):
            _apply_mapping(updated, key, value)
        else:
            updated[key] = value
    return updated


def _changed(old_eff, old_prov, new_eff, new_prov) -> list:
    rows = []
    for key in sorted(set(old_eff) | set(new_eff)):
        if old_eff.get(key) == new_eff.get(key) and old_prov.get(key) == new_prov.get(key):
            continue
        rows.append({
            "field": key, "old_value": old_eff.get(key), "new_value": new_eff.get(key),
            "old_source": old_prov.get(key), "new_source": new_prov.get(key),
        })
    return rows


def _allocation(candidates, policy, effective, exec_roles, audit_roles) -> dict:
    try:
        selected = apply_user_selection_policy(list(candidates), policy, audit_roles=tuple(audit_roles))
        alloc = allocate_diverse_topology(
            selected["selected_profiles"], exec_roles=tuple(exec_roles), audit_roles=tuple(audit_roles),
            now_ts=0, pool_concurrency_limits=effective["pool_concurrency_limits"] or None,
            audit_role_min_rank=selected["audit_role_min_rank"],
            prefer_higher_capability=effective["ranking_preference"] == "capability_first",
            pool_usage_weights=selected["pool_usage_weights"],
            pool_gate_policy=selected["pool_gate_policy"])
    except _HOLD_ERRORS as err:
        return {"ok": False, "allocation": None, "hold_reason": getattr(err, "code", str(err))}
    return {"ok": True, "allocation": alloc, "hold_reason": None}


def _scope_pair(g_path, p_path, target_scope, updated):
    if target_scope == "global":
        return updated, _scope_body(p_path, PROJECT_COOP_CONFIG_SCHEMA)
    return _scope_body(g_path, GLOBAL_USER_CONFIG_SCHEMA), updated


def _preview_body(target_scope, t_path, base_sha, current, new_eff, new_prov, policy) -> dict:
    return {
        "ok": True, "target_scope": target_scope, "target_path": str(t_path), "base_sha256": base_sha,
        "changed_fields": _changed(current["effective"], current["provenance"], new_eff, new_prov),
        "next_effective": new_eff, "next_provenance": new_prov, "next_selection_policy": policy,
        "next_effective_digest": _canonical_digest(new_eff), "allocation_preview": None,
        "in_flight_policy": _IN_FLIGHT,
    }


def preview_config_patch(project_root: Path, patch: Mapping, *, target_scope: str = "project",
                         global_config_path: Path | None = None, project_config_path: Path | None = None,
                         candidates: list[dict] | None = None,
                         exec_roles: tuple[str, ...] = ("EXEC-E1", "EXEC-E2"),
                         audit_roles: tuple[str, ...] = ("REVIEW-SPEC", "REVIEW-QUALITY", "SUP")) -> dict:
    if target_scope not in ("global", "project"):
        raise LayeredConfigError("invalid_target_scope")
    if not isinstance(patch, Mapping) or not patch:
        raise LayeredConfigError("empty_config_patch")
    schema = GLOBAL_USER_CONFIG_SCHEMA if target_scope == "global" else PROJECT_COOP_CONFIG_SCHEMA
    if "schema" in patch and patch["schema"] not in (None, schema):
        raise LayeredConfigError("invalid_config_schema")
    root, g_path, p_path = _locate(project_root, global_config_path, project_config_path)
    current = load_effective_config(root, global_config_path=g_path, project_config_path=p_path)
    t_path = g_path if target_scope == "global" else p_path
    base_sha = current["global_sha256"] if target_scope == "global" else current["project_sha256"]
    updated = _apply_patch(_scope_body(t_path, schema), patch)
    global_raw, project_raw = _scope_pair(g_path, p_path, target_scope, updated)
    new_eff, new_prov = _compose(root, global_raw, project_raw)
    policy = _selection_policy(new_eff)
    body = _preview_body(target_scope, t_path, base_sha, current, new_eff, new_prov, policy)
    if candidates is not None:
        body["allocation_preview"] = _allocation(candidates, policy, new_eff, exec_roles, audit_roles)
    return body


def _dump_scope(body: Mapping, schema: str) -> bytes:
    payload = {key: value for key, value in body.items() if key != "schema"}
    payload["schema"] = schema
    return (json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _inside(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _atomic_replace(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".cfg-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _fenced_write(root: Path, journal: Path, rel_path: str, content: bytes) -> None:
    coord = FencedEpochCoordinator(journal_dir=journal)
    work_ref, claim_id = "layered-config", "layered-config-claim"
    epoch = coord.reserve_next_inactive_epoch(work_ref, claim_id)
    try:
        coord.write_file(root, journal, work_ref=work_ref, claim_id=claim_id, epoch=epoch,
                         rel_path=rel_path, content_bytes=content)
    finally:
        coord.revoke_token(work_ref, qualified_stop_proven=True)


def _journal_for(t_path: Path, journal_dir) -> Path:
    if journal_dir is None:
        return t_path.parent / ".runtime" / "config_wal"
    return Path(journal_dir)


def _persist(root: Path, t_path: Path, content: bytes, journal_dir) -> None:
    if not _inside(root, t_path):
        _atomic_replace(t_path, content)
        return
    resolved = root.resolve()
    rel = t_path.resolve().relative_to(resolved)
    journal = _journal_for(t_path, journal_dir)
    try:
        _fenced_write(resolved, journal, rel.as_posix(), content)
    except FencingError:
        if ".git" not in rel.parts:
            raise
        _atomic_replace(t_path, content)


def apply_config_patch(project_root: Path, patch: Mapping, *, target_scope: str = "project",
                       expected_sha256: str | None = None, require_cas: bool = True,
                       global_config_path: Path | None = None, project_config_path: Path | None = None,
                       journal_dir: Path | None = None) -> dict:
    preview = preview_config_patch(project_root, patch, target_scope=target_scope,
                                   global_config_path=global_config_path,
                                   project_config_path=project_config_path)
    if require_cas and expected_sha256 != preview["base_sha256"]:
        raise LayeredConfigError("config_cas_conflict")
    schema = GLOBAL_USER_CONFIG_SCHEMA if target_scope == "global" else PROJECT_COOP_CONFIG_SCHEMA
    t_path = Path(preview["target_path"])
    content = _dump_scope(_apply_patch(_scope_body(t_path, schema), patch), schema)
    root = Path(project_root).resolve()
    _persist(root, t_path, content, journal_dir)
    reloaded = load_effective_config(root, global_config_path=global_config_path,
                                     project_config_path=project_config_path)
    new_sha = reloaded["global_sha256"] if target_scope == "global" else reloaded["project_sha256"]
    return {
        "applied": True, "target_scope": target_scope, "target_path": str(t_path),
        "previous_sha256": preview["base_sha256"], "applied_sha256": new_sha,
        "changed_fields": preview["changed_fields"], "effective_config": reloaded,
    }
