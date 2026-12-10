"""Discover runtime capabilities using caller-provided policies and probes."""

import hashlib
import json
import os
from collections.abc import Mapping, Sequence

from agent_coop.capability_discovery_allocator import (
    AllocationHoldError, allocate_diverse_topology,
)
from agent_coop.pool_gate_policy import evaluate_pool_gate, normalize_pool_gate_policy
from agent_coop.preflight_probe_builder import (
    build_verified_profile_record, classify_probe_outcome,
)

_READONLY = "readonly_zero_shell_zero_write"
_WRITE = "verified_isolated_worktree_write"
_TIERS = frozenset(("tier_s1", "tier_s", "tier_s2", "tier_e1", "tier_e2", "tier_e3"))
_ACTIONABLE = frozenset((
    "runtime_not_installed", "catalog_probe_failed", "unauthenticated",
    "origin_family_unclassified", "capability_tier_unclassified",
    "handshake_only_not_role_verified", "permission_probe_mismatch",
    "semantic_probe_error", "invalid_probe_flag", "disabled_by_pool_gate",
))


def resolve_runtime_executable(
    executable_names: Sequence[str] | str, *, explicit_path: str | None = None,
    extra_search_dirs: Sequence[str] = (), env_path: str | None = None,
    file_exists_fn=None,
) -> str | None:
    exists = file_exists_fn if file_exists_fn is not None else os.path.isfile
    if explicit_path is not None:
        path = explicit_path.strip()
        return path if exists(path) else None
    if isinstance(executable_names, str):
        names = (executable_names,) if executable_names else ()
    else:
        names = tuple(executable_names)
    path_value = os.environ.get("PATH", "") if env_path is None else env_path
    path_dirs = (directory for directory in path_value.split(os.pathsep) if directory)
    for directory in (*extra_search_dirs, *path_dirs):
        for name in names:
            candidate = os.path.join(directory, name)
            if exists(candidate):
                return candidate
    return None


def resolve_model_lineage(
    model_id: str, *, exact_family_map: Mapping[str, str] | None = None,
    prefix_family_rules: Sequence[tuple[str, str]] = (),
    runtime_reported_family: str | None = None,
    trust_runtime_reported: bool = False,
) -> str | None:
    model = model_id.strip()
    if exact_family_map is not None:
        exact = exact_family_map.get(model)
        if exact is not None:
            return exact
    matches = [(prefix, family) for prefix, family in prefix_family_rules
               if model.startswith(prefix)]
    if matches:
        return max(matches, key=lambda rule: len(rule[0]))[1]
    if trust_runtime_reported and isinstance(runtime_reported_family, str):
        reported = runtime_reported_family.strip()
        if reported and reported.lower() != "unknown":
            return reported
    return None


def _quarantine(profiles, runtime_id, model_id, code, hint, pool_id=None):
    item = {
        "runtime_id": runtime_id, "model_id": model_id,
        "dispatch_eligible": False, "exclusion_code": code,
        "remediation_hint": hint,
    }
    if pool_id is not None:
        item["account_group_id"] = pool_id
    profiles.append(item)


def _find_executable(spec, env_path, extra_search_dirs, file_exists_fn):
    return resolve_runtime_executable(
        spec.get("executable_names", ()), explicit_path=spec.get("explicit_path"),
        extra_search_dirs=extra_search_dirs, env_path=env_path,
        file_exists_fn=file_exists_fn,
    )


def _tier_for(tier_policy, model_id, permission):
    exact = tier_policy.get("exact_tiers") or {}
    key = (model_id, permission)
    if key in exact:
        return exact[key]
    return exact.get(model_id)


def _effort_variants(item, tier, tier_policy):
    efforts = tuple(item.get("supported_efforts") or ())
    if item.get("expand_efforts") is True and len(efforts) > 1:
        tiers = tier_policy.get("effort_tiers") or {}
        return [(effort, (effort,), effort, tiers.get(effort, tier))
                for effort in efforts]
    return [(None, efforts, item.get("default_effort"), tier)]


def _classify(item, result, pool_id, model_id, permission):
    semantic_err = item["is_error"] if "is_error" in item else item.get("semantic_error", False)
    obs_model = item.get("observed_model") if "observed_model" in item else item.get("observed_model_id")
    return classify_probe_outcome(
        auth_ok=result.get("auth_ok"), handshake_rc=item.get("handshake_rc"),
        readonly_invocation_rc=item.get("readonly_invocation_rc"),
        isolated_write_rc=item.get("isolated_write_rc"),
        executable_sha256=result.get("executable_sha256"), account_group_id=pool_id,
        raw_output_sha256=item.get("raw_output_sha256"), exact_model_id=model_id,
        permission_set_id=permission, semantic_error=semantic_err,
        observed_model_id=obs_model,
    )


def _make_record(cls, context, item, variant):
    suffix, efforts, default_effort, tier = variant
    base = item.get("profile_id") or ":".join((
        context["runtime_id"], context["pool_id"],
        context["model_id"], context["permission"],
    ))
    profile_id = f"{base}:{suffix}" if suffix is not None else base
    record = build_verified_profile_record(
        classification=cls, profile_id=profile_id, runtime_id=context["runtime_id"],
        runtime_version=context["runtime_version"], origin_family=context["family"],
        exact_model_id=context["model_id"], account_group_id=context["pool_id"],
        permission_set_id=context["permission"], tier=tier,
        executable_sha256=context["executable_sha256"],
        raw_output_sha256=item.get("raw_output_sha256"),
        credit_multiplier=item.get("credit_multiplier", context["multiplier"]),
        recorded_at=context["now_ts"], ttl_seconds=context["ttl_seconds"],
        launch_argv=item.get("launch_argv") or (context["executable"],),
    )
    record["backend_pool_id"] = context["pool_id"]
    record["supported_efforts"] = efforts
    record["default_effort"] = default_effort
    raw_source = item.get("model_source")
    record["model_source"] = raw_source.strip() if isinstance(raw_source, str) and raw_source.strip() else "official"
    obs = item.get("observed_model") if "observed_model" in item else item.get("observed_model_id")
    if isinstance(obs, str) and obs.strip():
        record["observed_model_id"] = obs.strip()
    if isinstance(item.get("invocation_mode"), str) and item["invocation_mode"].strip():
        record["invocation_mode"] = item["invocation_mode"].strip()
    return record


def _process_variants(item, result, context, tier_policy, output):
    model_id = context["model_id"]
    permission = context["permission"]
    tier = _tier_for(tier_policy, model_id, permission)
    cls = None
    for variant in _effort_variants(item, tier, tier_policy):
        if variant[3] not in _TIERS:
            _quarantine(output["quarantined_profiles"], context["runtime_id"],
                        model_id, "capability_tier_unclassified",
                        "assign_verified_task_tier_or_run_benchmark", context["pool_id"])
            continue
        if cls is None:
            cls = _classify(item, result, context["pool_id"], model_id, permission)
        flag = {_READONLY: "dispatch_readonly", _WRITE: "dispatch_write"}.get(permission)
        code = cls.get("exclusion_code")
        if code is not None or flag is None or cls.get(flag) is not True:
            _quarantine(output["quarantined_profiles"], context["runtime_id"],
                        model_id, code or "permission_probe_mismatch",
                        "check_runtime_health", context["pool_id"])
            continue
        output["dispatchable_profiles"].append(_make_record(cls, context, item, variant))


def _process_model(item, result, context, lineage_policy, tier_policy, output):
    model_id = item.get("model_id")
    family = resolve_model_lineage(
        model_id, exact_family_map=lineage_policy.get("exact_map"),
        prefix_family_rules=lineage_policy.get("prefix_rules", ()),
        runtime_reported_family=item.get("reported_family"),
        trust_runtime_reported=bool(lineage_policy.get("trust_runtime_reported", False)),
    )
    if family is None:
        _quarantine(output["quarantined_profiles"], context["runtime_id"], model_id,
                    "origin_family_unclassified", "declare_model_lineage_in_project_config",
                    context["pool_id"])
        return
    model_context = dict(context, model_id=model_id, family=family,
                         permission=item.get("permission_set_id"))
    _process_variants(item, result, model_context, tier_policy, output)


def _process_runtime(spec, probe_driver, lineage_policy, tier_policy, settings, output):
    rid = spec["runtime_id"]
    if settings["pool_gate"] is not None and spec.get("account_group_id") is not None:
        if not evaluate_pool_gate(spec.get("account_group_id"), settings["pool_gate"])["allowed"]:
            _quarantine(output["quarantined_profiles"], rid, None,
                        "disabled_by_pool_gate", "enable_pool_in_selection_policy",
                        spec.get("account_group_id"))
            return
    executable = _find_executable(spec, settings["env_path"],
                                  settings["extra_search_dirs"], settings["exists"])
    if executable is None:
        _quarantine(output["quarantined_profiles"], rid, None,
                    "runtime_not_installed", "install_or_add_search_dir")
        return
    try:
        result = probe_driver(spec, executable)
    except Exception:
        _quarantine(output["quarantined_profiles"], rid, None,
                    "catalog_probe_failed", "check_runtime_health")
        return
    output["discovered_executables"][rid] = result.get("executable_sha256")
    pool_id = spec.get("account_group_id") or result.get("account_group_id")
    if settings["pool_gate"] is not None and not evaluate_pool_gate(pool_id, settings["pool_gate"])["allowed"]:
        _quarantine(output["quarantined_profiles"], rid, None,
                    "disabled_by_pool_gate", "enable_pool_in_selection_policy", pool_id)
        return
    if result.get("auth_ok") is not True:
        _quarantine(output["quarantined_profiles"], rid, None,
                    "unauthenticated", "authenticate_runtime_account", pool_id)
        return
    context = {
        "runtime_id": rid, "pool_id": pool_id,
        "runtime_version": result.get("runtime_version"),
        "executable_sha256": result.get("executable_sha256"),
        "executable": executable,
        "multiplier": spec.get("default_credit_multiplier", 0.5),
        "now_ts": settings["now_ts"], "ttl_seconds": settings["ttl_seconds"],
    }
    for item in result.get("models") or ():
        _process_model(item, result, context, lineage_policy, tier_policy, output)


def discover_user_environment(
    adapter_specs: Sequence[Mapping], *, probe_driver, lineage_policy: Mapping,
    tier_policy: Mapping, now_ts: int, ttl_seconds: int = 3600,
    policy_digest: str = "policy-v1", env_path: str | None = None,
    extra_search_dirs: Sequence[str] = (), file_exists_fn=None,
    pool_gate_policy: Mapping | None = None,
) -> dict:
    output = {
        "discovered_executables": {}, "dispatchable_profiles": [],
        "quarantined_profiles": [],
    }
    settings = {
        "env_path": env_path, "extra_search_dirs": extra_search_dirs,
        "exists": file_exists_fn, "now_ts": now_ts,
        "ttl_seconds": ttl_seconds,
        "pool_gate": None if pool_gate_policy is None else normalize_pool_gate_policy(pool_gate_policy),
    }
    for spec in adapter_specs:
        _process_runtime(spec, probe_driver, lineage_policy, tier_policy, settings, output)
    digest_data = dict(output, policy_digest=policy_digest)
    encoded = json.dumps(digest_data, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False).encode("utf-8")
    return dict(output, snapshot_digest=hashlib.sha256(encoded).hexdigest(),
                policy_digest=policy_digest, recorded_at=now_ts,
                expires_at=now_ts + ttl_seconds)


def should_refresh_capability_snapshot(
    snapshot: Mapping | None, *, now_ts: int, expected_policy_digest: str,
    current_executables: Mapping[str, str | None],
) -> tuple[bool, str]:
    if not snapshot:
        return True, "snapshot_missing"
    if type(now_ts) is not int or now_ts >= snapshot.get("expires_at", 0):
        return True, "snapshot_expired"
    if snapshot.get("policy_digest") != expected_policy_digest:
        return True, "policy_digest_changed"
    previous = snapshot.get("discovered_executables") or {}
    active = {key: value for key, value in current_executables.items()
              if value is not None}
    if any(key not in previous for key in active):
        return True, "newly_installed_runtime_detected"
    if previous != active:
        return True, "executable_binary_changed"
    return False, "snapshot_fresh"


def inspect_environment_readiness(
    snapshot: Mapping, *, exec_roles: tuple[str, ...] = ("EXEC-E1",),
    audit_roles: tuple[str, ...] = ("REVIEW-SPEC", "REVIEW-QUALITY", "SUP"),
    now_ts: int = 1000, pool_concurrency_limits: Mapping[str, int] | None = None,
    **allocator_options,
) -> dict:
    profiles = snapshot.get("dispatchable_profiles") or ()
    families = sorted({profile["origin_family"] for profile in profiles})
    pools = sorted({profile["backend_pool_id"] for profile in profiles})
    try:
        allocation = allocate_diverse_topology(
            profiles, exec_roles=exec_roles, audit_roles=audit_roles,
            now_ts=now_ts, pool_concurrency_limits=pool_concurrency_limits,
            **allocator_options,
        )
    except AllocationHoldError as err:
        actionable = [item for item in snapshot.get("quarantined_profiles", ())
                      if item.get("exclusion_code") in _ACTIONABLE]
        return {"ready": False, "hold_code": err.code, "distinct_families": families,
                "backend_pools": pools, "sample_allocation": None,
                "actionable_quarantined": actionable}
    return {"ready": True, "hold_code": None, "distinct_families": families,
            "backend_pools": pools, "sample_allocation": allocation,
            "actionable_quarantined": []}
