"""User selection filters and role capability requirements."""

import hashlib
import json
import math
from collections.abc import Mapping, Sequence, Set

from .pool_gate_policy import (
    POOL_GATE_FIELDS, PoolGatePolicyError, disabled_pools_from_policy,
    evaluate_pool_gate, normalize_pool_gate_policy,
)

SELECTION_POLICY_SCHEMA = "user-model-selection-policy/1"
SELECTION_RESULT_SCHEMA = "user-model-selection-result/1"
AUDIT_RANK = {"tier_s1": 3, "tier_s": 2, "tier_s2": 1}
ALL_TIERS = frozenset({"tier_s1", "tier_s", "tier_s2", "tier_e1", "tier_e2", "tier_e3"})
RANKING_PREFERENCES = ("capability_first", "cost_first")
_FILTER_FIELDS = (
    "include_pools", "exclude_pools", "include_families", "exclude_families",
    "include_models", "exclude_models", "exclude_model_prefixes",
)


class SelectionPolicyError(ValueError):
    def __init__(self, code, message=""):
        self.code = code
        super().__init__(message or code)


def normalize_pool_usage_weights(weights: Mapping | None) -> dict[str, float]:
    if weights is None:
        return {}
    if not isinstance(weights, Mapping):
        raise SelectionPolicyError("pool_usage_weights_invalid")
    result = {}
    for pool, weight in weights.items():
        if not isinstance(pool, str) or not pool.strip() or pool.strip() == "unknown":
            raise SelectionPolicyError("pool_usage_weights_invalid")
        try:
            valid = (isinstance(weight, (int, float)) and not isinstance(weight, bool)
                     and math.isfinite(weight) and weight >= 0.0)
        except OverflowError:
            valid = False
        if not valid:
            raise SelectionPolicyError("pool_usage_weights_invalid")
        result[pool.strip()] = float(weight)
    return result


def normalize_prior_pool_usage(prior: Mapping | None) -> dict[str, int]:
    if prior is None:
        return {}
    if not isinstance(prior, Mapping):
        raise SelectionPolicyError("prior_pool_usage_invalid")
    result = {}
    for pool, count in prior.items():
        if (not isinstance(pool, str) or not pool.strip() or pool.strip() == "unknown"
                or type(count) is not int or count < 0):
            raise SelectionPolicyError("prior_pool_usage_invalid")
        result[pool.strip()] = count
    return result


def pool_pressure_metrics(
    usage: Mapping[str, int], weights: Mapping[str, float], prior_usage: Mapping[str, int]
) -> tuple[float, float, float]:
    peak = round(max(((prior_usage.get(p, 0) + c) / weights.get(p, 1.0)
                      for p, c in usage.items() if c > 0), default=0.0), 6)
    inc = round(sum(((2 * prior_usage.get(p, 0) + c + 1) * c / 2.0)
                    / weights.get(p, 1.0) for p, c in usage.items() if c > 0), 6)
    bonus = round(sum(weights.get(p, 1.0) * c for p, c in usage.items() if c > 0), 6)
    return -peak, -inc, bonus


def is_protected_audit_seat(seat: str) -> bool:
    return seat in ("SUP", "REVIEW") or seat.startswith(("SUP-", "REVIEW-"))


def _string(value):
    if not isinstance(value, str) or not value.strip() or value.strip() == "unknown":
        raise SelectionPolicyError("invalid_selection_policy")
    return value.strip()


def _strings(value):
    if isinstance(value, (str, bytes)) or not isinstance(value, (Sequence, Set)):
        raise SelectionPolicyError("invalid_selection_policy")
    return frozenset(_string(item) for item in value)


def _tier_mapping(value, tiers, *, audit=False):
    if not isinstance(value, Mapping):
        raise SelectionPolicyError("invalid_selection_policy")
    result = {}
    for key, tier in value.items():
        key = _string(key)
        if not isinstance(tier, str) or tier not in tiers:
            raise SelectionPolicyError("invalid_selection_policy")
        if audit and is_protected_audit_seat(key) and AUDIT_RANK[tier] < 2:
            raise SelectionPolicyError("auditor_capability_floor_violation")
        result[key] = tier
    return result


def validate_selection_policy(policy: Mapping | None) -> dict:
    norm = {key: frozenset() for key in _FILTER_FIELDS}
    norm.update(allowed_model_sources=None, model_tier_overrides={},
                audit_role_min_tiers={}, ranking_preference="capability_first",
                pool_usage_weights={}, enforce_pool_gates=True,
                default_pool_enabled=True, pool_gates={})
    if policy is None:
        return norm
    if not isinstance(policy, Mapping):
        raise SelectionPolicyError("invalid_selection_policy")
    if set(policy) - (set(norm) | {"schema"}):
        raise SelectionPolicyError("unknown_selection_policy_field")
    if "schema" in policy and policy["schema"] != SELECTION_POLICY_SCHEMA:
        raise SelectionPolicyError("invalid_selection_policy")
    try:
        gates = normalize_pool_gate_policy(policy)
    except PoolGatePolicyError as err:
        raise SelectionPolicyError(err.code, str(err)) from None
    norm.update({key: gates[key] for key in POOL_GATE_FIELDS})
    for key in _FILTER_FIELDS:
        if key in policy:
            norm[key] = _strings(policy[key])
    sources = policy.get("allowed_model_sources")
    norm["allowed_model_sources"] = None if sources is None else _strings(sources)
    norm["model_tier_overrides"] = _tier_mapping(
        policy.get("model_tier_overrides", {}), ALL_TIERS)
    norm["audit_role_min_tiers"] = _tier_mapping(
        policy.get("audit_role_min_tiers", {}), AUDIT_RANK, audit=True)
    norm["pool_usage_weights"] = normalize_pool_usage_weights(policy.get("pool_usage_weights"))
    preference = policy.get("ranking_preference", "capability_first")
    if preference not in RANKING_PREFERENCES:
        raise SelectionPolicyError("invalid_selection_policy")
    norm["ranking_preference"] = preference
    return norm


def resolve_audit_role_min_rank(
    audit_roles, role_min_tiers: Mapping[str, str] | None = None
) -> dict[str, int]:
    tiers = _tier_mapping({} if role_min_tiers is None else role_min_tiers,
                          AUDIT_RANK, audit=True)
    result = {}
    for seat in audit_roles:
        key = seat if seat in tiers else max(
            (key for key in tiers if seat.startswith(key)), key=len, default=None)
        rank = AUDIT_RANK[tiers[key]] if key is not None else (
            2 if is_protected_audit_seat(seat) else 1)
        if is_protected_audit_seat(seat) and rank < 2:
            raise SelectionPolicyError("auditor_capability_floor_violation")
        result[seat] = rank
    return result


def _digest(norm):
    serializable = {key: sorted(value) if isinstance(value, frozenset) else value
                    for key, value in norm.items()}
    payload = json.dumps(serializable, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _filtered(value, norm, kind):
    included, excluded = norm[f"include_{kind}"], norm[f"exclude_{kind}"]
    return bool(included and value not in included) or value in excluded


def _reason(profile, model, pool, norm):
    if not evaluate_pool_gate(pool, norm)["allowed"]:
        return "disabled_by_pool_gate"
    sources = norm["allowed_model_sources"]
    if sources is not None and (profile.get("model_source") or "official") not in sources:
        return "excluded_by_model_source"
    if _filtered(pool, norm, "pools"):
        return "excluded_by_pool_filter"
    if pool in norm["pool_usage_weights"] and norm["pool_usage_weights"][pool] == 0.0:
        return "excluded_by_zero_pool_weight"
    family = profile.get("origin_family") or profile.get("declared_family")
    if _filtered(family, norm, "families"):
        return "excluded_by_family_filter"
    observed = str(profile.get("observed_model_id") or "")
    if any(model.startswith(prefix) or observed.startswith(prefix)
           for prefix in norm["exclude_model_prefixes"]):
        return "excluded_by_model_prefix"
    if _filtered(model, norm, "models"):
        return "excluded_by_model_filter"
    return None


def apply_user_selection_policy(
    profiles, policy: Mapping | None, *,
    audit_roles=("REVIEW-SPEC", "REVIEW-QUALITY", "SUP")
) -> dict:
    profiles = list(profiles)
    norm = validate_selection_policy(policy)
    min_ranks = resolve_audit_role_min_rank(audit_roles, norm["audit_role_min_tiers"])
    selected, deselected = [], []
    for profile in profiles:
        model = profile.get("model_id") or profile.get("exact_model_id") or ""
        pool = profile.get("backend_pool_id") or profile.get("account_group_id")
        reason = _reason(profile, model, pool, norm)
        if reason:
            deselected.append({
                "profile_id": profile.get("profile_id"),
                "model_id": profile.get("model_id") or profile.get("exact_model_id"),
                "backend_pool_id": pool,
                "model_source": profile.get("model_source", "official"),
                "deselection_reason": reason,
            })
            continue
        candidate = dict(profile)
        override = norm["model_tier_overrides"].get(model)
        if override is not None:
            candidate.update(tier=override, capability_tier=override)
        selected.append(candidate)
    known = [p.get("backend_pool_id") or p.get("account_group_id") for p in profiles]
    return {"schema": SELECTION_RESULT_SCHEMA,
            "selection_policy_digest": _digest(norm),
            "selected_profiles": selected, "deselected_profiles": deselected,
            "audit_role_min_rank": min_ranks,
            "pool_usage_weights": dict(norm["pool_usage_weights"]),
            "pool_gate_policy": {key: dict(norm[key]) if key == "pool_gates" else norm[key]
                                 for key in POOL_GATE_FIELDS},
            "disabled_pools": sorted(disabled_pools_from_policy(norm, known)),
            "prefer_higher_capability": norm["ranking_preference"] == "capability_first"}
