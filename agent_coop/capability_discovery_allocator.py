"""Normalize discovered capabilities and jointly balance independent seats."""
import math
from collections import Counter
from collections.abc import Mapping

from .pool_gate_policy import PoolGatePolicyError, evaluate_pool_gate, normalize_pool_gate_policy
from .user_selection_policy import (
    normalize_pool_usage_weights, normalize_prior_pool_usage, pool_pressure_metrics,
)

EXEC_RANK = {"tier_e1": 3, "tier_e2": 2, "tier_e3": 1}
AUDIT_RANK = {"tier_s1": 3, "tier_s": 2, "tier_s2": 1}
ROLE_RANK = {"EXEC-E1": 3, "EXEC-E2": 2, "EXEC-E3": 1}
TIERS = frozenset({*AUDIT_RANK, *EXEC_RANK})
HANDSHAKE_EVIDENCE = frozenset({
    "observed_catalog", "verified_readonly_invocation", "verified_isolated_write",
})

class AllocationHoldError(RuntimeError):
    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code

def _valid_string(value):
    return isinstance(value, str) and bool(value.strip()) and value.strip() != "unknown"

def _required_string(value, field):
    if not _valid_string(value):
        raise ValueError(f"{field}_invalid")
    return value.strip()

def _pool_of(candidate: dict) -> str:
    value = (candidate.get("backend_pool_id") or candidate.get("account_group_id")
             or candidate.get("runtime_id"))
    if not _valid_string(value):
        raise ValueError("backend_pool_unknown")
    return value.strip()

def _normalize_entry(entry, family_map):
    candidate = dict(entry)
    runtime = _required_string(entry.get("runtime_id"), "runtime_id")
    model = _required_string(entry.get("model_id") or entry.get("exact_model_id"), "model_id")
    permission = _required_string(entry.get("permission_set_id"), "permission_set_id")
    family = family_map.get(model)
    if family is None:
        family = entry.get("declared_family") or entry.get("origin_family")
    if not _valid_string(family):
        raise ValueError("origin_family_unknown")
    tier = entry.get("tier") or entry.get("capability_tier")
    if not isinstance(tier, str) or tier not in TIERS:
        raise ValueError("capability_tier_invalid")
    efforts = tuple(entry.get("supported_efforts") or ())
    profile = entry.get("profile_id")
    if profile is None:
        profile = f"{runtime}:{model}:{permission}:{tier}:{efforts!r}"
    candidate.update(runtime_id=runtime, model_id=model, exact_model_id=model,
                     permission_set_id=permission, origin_family=family.strip(),
                     backend_pool_id=_pool_of({**entry, "runtime_id": runtime}),
                     tier=tier, capability_tier=tier, supported_efforts=efforts,
                     profile_id=_required_string(profile, "profile_id"))
    for field in ("available", "quota_exhausted", "expires_at", "credit_multiplier"):
        candidate[field] = entry.get(field)
    candidate["handshake_passed"] = (
        entry["handshake_passed"] is True if "handshake_passed" in entry
        else entry.get("evidence_tier") in HANDSHAKE_EVIDENCE)
    return candidate

def normalize_discovered_catalog(raw_entries: list[dict], *, family_map: dict[str, str]) -> list[dict]:
    normalized, profiles = [], set()
    for entry in raw_entries:
        candidate = _normalize_entry(entry, family_map)
        profile = candidate["profile_id"]
        if profile in profiles:
            raise ValueError("duplicate_profile_id")
        profiles.add(profile)
        normalized.append(candidate)
    return sorted(normalized, key=_profile_id)

def _eligible(candidate, now_ts, max_credit_multiplier, denylisted_models,
              denylisted_profiles=frozenset()):
    family = candidate.get("origin_family")
    model = candidate.get("model_id") or candidate.get("exact_model_id")
    if not _valid_string(family) or not _valid_string(model):
        return False
    try:
        _pool_of(candidate)
    except ValueError:
        return False
    if candidate.get("available") is not True or candidate.get("quota_exhausted") is not False:
        return False
    if candidate.get("handshake_passed") is not True:
        return False
    expiry = candidate.get("expires_at")
    if type(expiry) is not int or expiry <= now_ts:
        return False
    cost = candidate.get("credit_multiplier")
    if isinstance(cost, bool) or not isinstance(cost, (int, float)):
        return False
    if not math.isfinite(cost) or not 0 <= cost <= max_credit_multiplier:
        return False
    return (model.strip() not in denylisted_models
            and candidate.get("profile_id", "").strip() not in denylisted_profiles)

def _canonical(candidate):
    result = dict(candidate)
    result["origin_family"] = candidate["origin_family"].strip()
    result["model_id"] = (candidate.get("model_id") or candidate.get("exact_model_id")).strip()
    result["backend_pool_id"] = _pool_of(candidate)
    return result

def _tier(candidate):
    return candidate.get("tier") or candidate.get("capability_tier")

def _profile_id(candidate):
    return str(candidate.get("profile_id") or "")

def _is_audit(candidate, prior_tainted_families, req=2):
    return (AUDIT_RANK.get(_tier(candidate), 0) >= req
            and candidate.get("permission_set_id") == "readonly_zero_shell_zero_write"
            and candidate.get("evidence_tier") == "verified_readonly_invocation"
            and candidate["origin_family"] not in prior_tainted_families)

def _execution_options(pool, role):
    return [candidate for candidate in pool if (
        EXEC_RANK.get(_tier(candidate), 0) >= ROLE_RANK[role]
        and candidate.get("permission_set_id") == "verified_isolated_worktree_write"
        and candidate.get("evidence_tier") == "verified_isolated_write")]

def _ranking(selected, exec_roles, usage, prefer_higher_capability=True, weights=None, prior=None):
    execution, audits = selected[:len(exec_roles)], selected[len(exec_roles):]
    exact = sum(EXEC_RANK[_tier(candidate)] == ROLE_RANK[role]
                for role, candidate in zip(exec_roles, execution))
    audit_score = sum(AUDIT_RANK.get(_tier(candidate), 0) for candidate in audits)
    cost_score = -round(sum(candidate["credit_multiplier"] for candidate in selected), 6)
    tail = (audit_score, cost_score) if prefer_higher_capability else (cost_score, audit_score)
    families = len({candidate["origin_family"] for candidate in execution})
    if weights or prior:
        return (families, *pool_pressure_metrics(usage, weights or {}, prior or {}), exact, *tail)
    return (families, -max(usage.values(), default=0), len(usage),
            len({candidate["backend_pool_id"] for candidate in audits}), exact, *tail)

def _extend_state(state, candidate, exec_count, cap, pool_caps):
    index, selected, used_profiles, execution_families, audit_families, usage = state
    if candidate["profile_id"] in used_profiles:
        return None
    family, backend = candidate["origin_family"], candidate["backend_pool_id"]
    limit = pool_caps[backend] if (pool_caps is not None and backend in pool_caps) else cap
    if limit is not None and usage.get(backend, 0) >= limit:
        return None
    if index >= exec_count and family in execution_families | audit_families:
        return None
    next_usage = dict(usage)
    next_usage[backend] = next_usage.get(backend, 0) + 1
    if index < exec_count:
        execution_families = execution_families | {family}
    else:
        audit_families = audit_families | {family}
    return (index + 1, selected + (candidate,), used_profiles | {candidate["profile_id"]},
            execution_families, audit_families, next_usage)

def _search(options, exec_roles, cap, pool_caps=None, first_only=False,
            prefer_higher_capability=True, weights=None, prior=None):
    stack = [(0, (), frozenset(), frozenset(), frozenset(), {})]
    best = best_score = best_ids = None
    while stack:
        state = stack.pop()
        index, selected, _, _, _, usage = state
        if index == len(options):
            if first_only:
                return selected
            score = _ranking(selected, exec_roles, usage, prefer_higher_capability, weights, prior)
            ids = tuple(_profile_id(candidate) for candidate in selected)
            if best_score is None or score > best_score or (score == best_score and ids < best_ids):
                best, best_score, best_ids = selected, score, ids
            continue
        for candidate in options[index]:
            next_state = _extend_state(state, candidate, len(exec_roles), cap, pool_caps)
            if next_state is not None:
                stack.append(next_state)
    return best

def _standby_key(candidate, usage, prefer_higher_capability=True, weights=None, prior=None):
    weights, prior = weights or {}, prior or {}
    pool = candidate["backend_pool_id"]
    if weights.get(pool) == 0.0:
        return (float("inf"), _profile_id(candidate))
    load = usage.get(pool, 0)
    if weights or prior:
        load = round((prior.get(pool, 0) + load + 1) / weights.get(pool, 1.0), 6)
    rank, cost = -AUDIT_RANK.get(_tier(candidate), 0), candidate["credit_multiplier"]
    tail = (rank, cost) if prefer_higher_capability else (cost, rank)
    return (load, *tail, _profile_id(candidate))

def _audit_standbys(pool, occupied_families, usage, prefer_higher_capability=True,
                    weights=None, prior=None):
    best = {}
    for candidate in pool:
        family = candidate["origin_family"]
        if (family in occupied_families or AUDIT_RANK.get(_tier(candidate), 0) < 2
                or (weights or {}).get(candidate["backend_pool_id"]) == 0.0):
            continue
        key = _standby_key(candidate, usage, prefer_higher_capability, weights, prior)
        if family not in best or key < best[family][0]:
            best[family] = (key, family, candidate)
    return [candidate for _, _, candidate in sorted(best.values())]

def _allocation_result(selected, exec_roles, audit_roles, prior_tainted, audit_pool,
                       prefer_higher_capability=True, weights=None, prior=None):
    weights, prior = weights or {}, prior or {}
    execution, audits = selected[:len(exec_roles)], selected[len(exec_roles):]
    execution_families = {candidate["origin_family"] for candidate in execution}
    audit_families = {candidate["origin_family"] for candidate in audits}
    tainted = frozenset(prior_tainted | execution_families)
    usage = dict(Counter(candidate["backend_pool_id"] for candidate in selected))
    cumulative = {p: prior.get(p, 0) + usage.get(p, 0) for p in sorted(set(prior) | set(usage))
                  if prior.get(p, 0) + usage.get(p, 0) > 0}
    pressure = {p: round(c / weights.get(p, 1.0), 6) for p, c in cumulative.items()
                if weights.get(p, 1.0) > 0}
    return {
        "exec_assignments": dict(zip(exec_roles, execution)),
        "audit_assignments": dict(zip(audit_roles, audits)),
        "tainted_families": tainted,
        "distinct_family_count": len(execution_families | audit_families),
        "backend_pool_usage": usage,
        "cumulative_backend_pool_usage": cumulative,
        "weighted_pool_pressure": pressure,
        "unoccupied_audit_standbys": _audit_standbys(
            audit_pool, tainted | audit_families, usage, prefer_higher_capability, weights, prior),
    }

def _pool_limits(cap, limits):
    if cap is not None and (type(cap) is not int or cap < 1):
        raise ValueError("max_per_backend_pool_invalid")
    if limits is None:
        return None
    if not isinstance(limits, Mapping):
        raise ValueError("pool_concurrency_limits_invalid")
    for key, value in limits.items():
        if not _valid_string(key) or type(value) is not int or value < 0:
            raise ValueError("pool_concurrency_limits_invalid")
    return {key.strip(): value for key, value in limits.items()}

def _stripped_set(items):
    return {item.strip() for item in (items or ()) if isinstance(item, str) and item.strip()}

def _select_topology(options, exec_roles, cap, pool_caps, prefer_higher_capability=True,
                     weights=None, prior=None):
    selected = _search(options, exec_roles, cap, pool_caps,
                       prefer_higher_capability=prefer_higher_capability,
                       weights=weights, prior=prior)
    if selected is not None:
        return selected
    if (cap is not None or pool_caps) and _search(options, exec_roles, None, None, True) is not None:
        raise AllocationHoldError("backend_pool_capacity_exceeded")
    raise AllocationHoldError("execution_pool_starved_or_quorum_conflict")

def _audit_options(pool, audit_roles, floors, tainted):
    if floors is not None and not isinstance(floors, Mapping):
        raise ValueError("audit_role_min_rank_invalid")
    options = []
    for seat in audit_roles:
        protected = seat in ("SUP", "REVIEW") or seat.startswith(("SUP-", "REVIEW-"))
        req = (floors or {}).get(seat, 2 if protected else 1)
        if type(req) is not int or not 1 <= req <= 3:
            raise ValueError("audit_role_min_rank_invalid")
        if protected and req < 2:
            raise ValueError("auditor_capability_floor_violation")
        options.append([candidate for candidate in pool if _is_audit(candidate, tainted, req)])
    families = {candidate["origin_family"] for group in options for candidate in group}
    if audit_roles and (any(not group for group in options) or len(families) < len(audit_roles)):
        raise AllocationHoldError("insufficient_cross_family_audit_pool")
    return options

def _prepare_pool(candidates, now_ts, max_credit_multiplier, denylisted_models,
                  denylisted_profiles, pool_gate_policy):
    pool = [_canonical(candidate) for candidate in candidates if _eligible(
        candidate, now_ts, max_credit_multiplier, denylisted_models, denylisted_profiles)]
    if pool_gate_policy is not None:
        gate_norm = normalize_pool_gate_policy(pool_gate_policy)
        pool = [candidate for candidate in pool
                if evaluate_pool_gate(candidate["backend_pool_id"], gate_norm)["allowed"]]
    return pool

def allocate_diverse_topology(
    candidates: list[dict], *,
    exec_roles: tuple[str, ...] = ("EXEC-E1", "EXEC-E2", "EXEC-E3"),
    audit_roles: tuple[str, ...] = ("REVIEW-SPEC", "REVIEW-QUALITY", "SUP"),
    now_ts: int = 1000, max_credit_multiplier: float = 0.85,
    denylisted_models: frozenset[str] = frozenset(),
    denylisted_profiles: frozenset[str] = frozenset(),
    prior_tainted_families: frozenset[str] = frozenset(),
    max_per_backend_pool: int | None = None,
    pool_concurrency_limits: Mapping[str, int] | None = None,
    audit_role_min_rank: Mapping[str, int] | None = None,
    prefer_higher_capability: bool = True,
    pool_usage_weights: Mapping[str, float] | None = None,
    prior_pool_usage: Mapping[str, int] | None = None,
    pool_gate_policy: Mapping | None = None,
) -> dict:
    for role in exec_roles:
        if role not in ROLE_RANK:
            raise ValueError(f"unknown_exec_role: {role}")
    if isinstance(max_credit_multiplier, bool) or not isinstance(max_credit_multiplier, (int, float)) or (
        not math.isfinite(max_credit_multiplier) or max_credit_multiplier < 0
    ):
        raise ValueError("max_credit_multiplier_invalid")
    pool_caps = _pool_limits(max_per_backend_pool, pool_concurrency_limits)
    weights = normalize_pool_usage_weights(pool_usage_weights)
    prior = normalize_prior_pool_usage(prior_pool_usage)
    zero_caps = {p: 0 for p, w in weights.items() if w == 0.0}
    if zero_caps:
        pool_caps = {**(pool_caps or {}), **zero_caps}
    denylisted_models, denylisted_profiles = map(
        _stripped_set, (denylisted_models, denylisted_profiles))
    tainted = _stripped_set(prior_tainted_families)
    pool = _prepare_pool(candidates, now_ts, max_credit_multiplier, denylisted_models,
                         denylisted_profiles, pool_gate_policy)
    audits = _audit_options(pool, audit_roles, audit_role_min_rank, tainted)
    options = [_execution_options(pool, role) for role in exec_roles] + audits
    selected = _select_topology(options, exec_roles, max_per_backend_pool, pool_caps,
                                prefer_higher_capability, weights, prior)
    audit_pool = [candidate for candidate in pool if _is_audit(candidate, tainted)]
    return _allocation_result(selected, exec_roles, audit_roles, tainted, audit_pool,
                              prefer_higher_capability, weights, prior)
