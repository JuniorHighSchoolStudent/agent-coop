"""Configuration and evaluation of backend pool gates."""

import hashlib
import json
from collections.abc import Mapping, Sequence, Set

POOL_GATE_POLICY_SCHEMA = "pool-gate-policy/1"
POOL_GATE_FIELDS = ("enforce_pool_gates", "default_pool_enabled", "pool_gates")


class PoolGatePolicyError(ValueError):
    def __init__(self, code: str, message: str = ""):
        self.code = code
        super().__init__(message or code)


class PoolGateBlockedError(RuntimeError):
    def __init__(self, code: str, *, backend_pool_id: str | None = None,
                 reason: str | None = None, message: str = ""):
        self.code = code
        self.backend_pool_id = backend_pool_id
        self.reason = reason
        super().__init__(message or reason or code)


def normalize_pool_gates(pool_gates: Mapping | None) -> dict[str, dict]:
    if pool_gates is None:
        return {}
    if not isinstance(pool_gates, Mapping):
        raise PoolGatePolicyError("pool_gates_invalid")
    result = {}
    for raw_pool, raw_cfg in pool_gates.items():
        if not isinstance(raw_pool, str):
            raise PoolGatePolicyError("pool_gates_invalid")
        pid = raw_pool.strip()
        if not pid or pid == "unknown" or pid in result:
            raise PoolGatePolicyError("pool_gates_invalid")
        if type(raw_cfg) is bool:
            entry = {"enabled": raw_cfg, "reason": None}
        elif isinstance(raw_cfg, Mapping):
            if set(raw_cfg) - {"enabled", "reason"} or type(raw_cfg.get("enabled")) is not bool:
                raise PoolGatePolicyError("pool_gates_invalid")
            reason = raw_cfg.get("reason")
            if reason is not None and not isinstance(reason, str):
                raise PoolGatePolicyError("pool_gates_invalid")
            entry = {"enabled": raw_cfg["enabled"],
                     "reason": (reason.strip() or None) if isinstance(reason, str) else None}
        else:
            raise PoolGatePolicyError("pool_gates_invalid")
        result[pid] = entry
    return dict(sorted(result.items()))


def normalize_pool_gate_policy(policy: Mapping | None, *, strict_unknown_fields: bool = False) -> dict:
    if policy is None:
        policy = {}
    if not isinstance(policy, Mapping):
        raise PoolGatePolicyError("invalid_pool_gate_policy")
    if strict_unknown_fields:
        if set(policy) - (set(POOL_GATE_FIELDS) | {"schema"}):
            raise PoolGatePolicyError("unknown_pool_gate_field")
        if "schema" in policy and policy["schema"] not in (
                POOL_GATE_POLICY_SCHEMA, "user-model-selection-policy/1"):
            raise PoolGatePolicyError("invalid_pool_gate_policy")
    enforce = policy.get("enforce_pool_gates", True)
    default_enabled = policy.get("default_pool_enabled", True)
    if type(enforce) is not bool or type(default_enabled) is not bool:
        raise PoolGatePolicyError("invalid_pool_gate_policy")
    canonical = {"default_pool_enabled": default_enabled,
                 "enforce_pool_gates": enforce,
                 "pool_gates": normalize_pool_gates(policy.get("pool_gates"))}
    payload = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return {**canonical, "gate_policy_digest": hashlib.sha256(payload.encode("utf-8")).hexdigest()}


def _override_pools(value):
    if isinstance(value, (str, bytes)) or not isinstance(value, (Sequence, Set)):
        raise PoolGatePolicyError("pool_gates_invalid")
    result = []
    for pool in value:
        if not isinstance(pool, str) or not pool.strip() or pool.strip() == "unknown":
            raise PoolGatePolicyError("pool_gates_invalid")
        result.append(pool.strip())
    return result


def apply_pool_gate_overrides(policy: Mapping | None, *, enable_pools: Sequence[str] = (),
                              disable_pools: Sequence[str] = (),
                              enforce_pool_gates: bool | None = None,
                              default_pool_enabled: bool | None = None,
                              override_reason: str = "cli_override") -> dict:
    enabled = _override_pools(enable_pools)
    disabled = _override_pools(disable_pools)
    if set(enabled) & set(disabled):
        raise PoolGatePolicyError("conflicting_pool_gate_override")
    for value in (enforce_pool_gates, default_pool_enabled):
        if value is not None and type(value) is not bool:
            raise PoolGatePolicyError("invalid_pool_gate_policy")
    if policy is not None and not isinstance(policy, Mapping):
        raise PoolGatePolicyError("invalid_pool_gate_policy")
    merged = dict(policy) if policy is not None else {}
    norm = normalize_pool_gate_policy(merged)
    gates = dict(norm["pool_gates"])
    reason = (override_reason.strip() or None) if isinstance(override_reason, str) else None
    for pool in enabled:
        gates[pool] = {"enabled": True, "reason": reason}
    for pool in disabled:
        gates[pool] = {"enabled": False, "reason": reason}
    merged["pool_gates"] = dict(sorted(gates.items()))
    merged["enforce_pool_gates"] = (norm["enforce_pool_gates"] if enforce_pool_gates is None
                                    else enforce_pool_gates)
    merged["default_pool_enabled"] = (norm["default_pool_enabled"] if default_pool_enabled is None
                                      else default_pool_enabled)
    return merged


def evaluate_pool_gate(backend_pool_id: str | None, policy: Mapping | None) -> dict:
    norm = normalize_pool_gate_policy(policy)
    pid = backend_pool_id.strip() if isinstance(backend_pool_id, str) else ""
    if not pid or pid == "unknown":
        allowed = not norm["enforce_pool_gates"]
        return {"backend_pool_id": backend_pool_id, "configured_enabled": False,
                "enforce_pool_gates": norm["enforce_pool_gates"], "allowed": allowed,
                "gate_status": "gate_bypassed_disabled_pool" if allowed else "blocked_by_pool_gate",
                "reason": "unknown_backend_pool", "gate_policy_digest": norm["gate_policy_digest"]}
    entry = norm["pool_gates"].get(pid)
    configured = entry["enabled"] if entry is not None else norm["default_pool_enabled"]
    reason = entry["reason"] if entry is not None else (
        None if configured else "disabled_by_default_pool_policy")
    allowed = configured or not norm["enforce_pool_gates"]
    status = ("open" if configured else
              "gate_bypassed_disabled_pool" if allowed else "blocked_by_pool_gate")
    return {"backend_pool_id": pid, "configured_enabled": configured,
            "enforce_pool_gates": norm["enforce_pool_gates"], "allowed": allowed,
            "gate_status": status, "reason": reason or (None if configured else "disabled_by_pool_gate"),
            "gate_policy_digest": norm["gate_policy_digest"]}


def disabled_pools_from_policy(policy: Mapping | None,
                               known_pools: Sequence[str] | Set[str] = ()) -> frozenset[str]:
    norm = normalize_pool_gate_policy(policy)
    candidates = set(norm["pool_gates"]) | {
        p.strip() for p in (known_pools or ())
        if isinstance(p, str) and p.strip() and p.strip() != "unknown"}
    return frozenset(p for p in candidates if not evaluate_pool_gate(p, norm)["allowed"])


def require_pool_dispatch_allowed(backend_pool_id: str | None, policy: Mapping | None) -> dict:
    verdict = evaluate_pool_gate(backend_pool_id, policy)
    if not verdict["allowed"]:
        raise PoolGateBlockedError("blocked_by_pool_gate",
                                   backend_pool_id=verdict["backend_pool_id"],
                                   reason=verdict["reason"])
    return verdict
