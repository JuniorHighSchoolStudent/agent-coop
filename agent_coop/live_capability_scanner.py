"""Bind runtime capability parameters and track backend pool capacity."""

from collections.abc import Mapping, Sequence
from threading import RLock

from agent_coop.capability_discovery_allocator import normalize_discovered_catalog


ALLOWED_EFFORTS = ("low", "medium", "high", "xhigh")


class CapabilityParameterError(ValueError):
    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


def _clean_identifier(value, code):
    if not isinstance(value, str):
        raise CapabilityParameterError(code)
    clean = value.strip()
    if not clean or clean.lower() == "unknown":
        raise CapabilityParameterError(code)
    return clean


def _efforts(value, *, required=False):
    raw = value or ()
    if isinstance(raw, (str, bytes)):
        raise CapabilityParameterError("invalid_supported_efforts")
    try:
        iterator = iter(raw)
    except TypeError as exc:
        raise CapabilityParameterError("invalid_supported_efforts") from exc
    result = []
    for item in iterator:
        if not isinstance(item, str) or item.strip() not in ALLOWED_EFFORTS:
            raise CapabilityParameterError("invalid_supported_efforts")
        effort = item.strip()
        if effort not in result:
            result.append(effort)
    if required and not result:
        raise CapabilityParameterError("invalid_supported_efforts")
    return tuple(result)


def _resolve_effort(profile, supported, requested):
    if requested is not None:
        if not isinstance(requested, str):
            raise CapabilityParameterError("unsupported_reasoning_effort")
        effort = requested.strip()
        if not effort or not supported or effort not in supported:
            raise CapabilityParameterError("unsupported_reasoning_effort")
        return effort
    if not supported:
        return None
    default = profile.get("default_effort")
    if default is not None:
        if not isinstance(default, str) or default.strip() not in supported:
            raise CapabilityParameterError("unsupported_reasoning_effort")
        return default.strip()
    if len(supported) == 1:
        return supported[0]
    raise CapabilityParameterError("ambiguous_reasoning_effort")


def _string_sequence(value, code, *, allow_empty=False):
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise CapabilityParameterError(code)
    if not allow_empty and not value:
        raise CapabilityParameterError(code)
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise CapabilityParameterError(code)
    return tuple(value)


def compile_model_invocation_params(
    profile: Mapping,
    *,
    session_id: str,
    requested_effort: str | None = None,
    extra_isolation_flags: tuple[str, ...] = ("--setting-sources", "none"),
) -> dict:
    if not isinstance(profile, Mapping):
        raise CapabilityParameterError("invalid_profile_field")
    runtime = _clean_identifier(profile.get("runtime_id"), "invalid_profile_field")
    model = _clean_identifier(
        profile.get("exact_model_id") or profile.get("model_id"),
        "invalid_profile_field",
    )
    permission = _clean_identifier(
        profile.get("permission_set_id"), "invalid_profile_field"
    )
    session = _clean_identifier(session_id, "invalid_session_id")
    if not isinstance(extra_isolation_flags, (tuple, list)):
        raise CapabilityParameterError("invalid_isolation_flags")
    flags = _string_sequence(extra_isolation_flags, "invalid_isolation_flags", allow_empty=True)
    supported = _efforts(profile.get("supported_efforts"))
    resolved = _resolve_effort(profile, supported, requested_effort)
    launch = profile.get("launch_argv")
    argv = (runtime,) if launch is None else _string_sequence(launch, "invalid_profile_field")
    argv += ("--model", model, "--session-id", session)
    if resolved is not None:
        argv += ("--reasoning-effort", resolved)
    argv += flags
    return {
        "runtime_id": runtime,
        "exact_model_id": model,
        "permission_set_id": permission,
        "session_id": session,
        "reasoning_effort": resolved,
        "argv": argv,
    }


def _expand_entry(entry):
    supported = _efforts(entry.get("supported_efforts"), required=True)
    base = entry.get("profile_id") or (
        f"{entry.get('runtime_id')}:{entry.get('model_id') or entry.get('exact_model_id')}:"
        f"{entry.get('permission_set_id')}"
    )
    base = base.strip()
    tiers = entry.get("effort_tiers") or {}
    costs = entry.get("effort_credit_multipliers") or {}
    siblings = []
    for effort in supported:
        sibling = dict(entry)
        sibling.update(
            profile_id=f"{base}:{effort}",
            supported_efforts=(effort,),
            default_effort=effort,
            tier=tiers.get(effort, entry.get("tier") or entry.get("capability_tier")),
            credit_multiplier=costs.get(effort, entry.get("credit_multiplier")),
        )
        for key in ("expand_efforts", "effort_tiers", "effort_credit_multipliers"):
            sibling.pop(key, None)
        siblings.append(sibling)
    return siblings


def expand_discovered_runtime_catalog(
    raw_descriptors: list[dict], *, family_map: dict[str, str]
) -> list[dict]:
    expanded = []
    for entry in raw_descriptors:
        if entry.get("expand_efforts") is True or isinstance(entry.get("effort_tiers"), Mapping):
            expanded.extend(_expand_entry(entry))
        else:
            expanded.append(dict(entry))
    return normalize_discovered_catalog(expanded, family_map=family_map)


def _positive_int(value):
    return type(value) is int and value >= 1


def _pool_id(value, code="invalid_pool_concurrency"):
    return _clean_identifier(value, code)


def _check_time(now_ts):
    if type(now_ts) is not int:
        raise CapabilityParameterError("invalid_pool_concurrency")


class AdaptivePoolConcurrencyTracker:
    def __init__(
        self,
        configured_limits: Mapping[str, int] | None = None,
        *,
        default_limit: int = 4,
        recovery_threshold: int = 2,
        disabled_pools: Sequence[str] = (),
    ):
        if not _positive_int(default_limit) or not _positive_int(recovery_threshold):
            raise CapabilityParameterError("invalid_pool_concurrency")
        if configured_limits is not None and not isinstance(configured_limits, Mapping):
            raise CapabilityParameterError("invalid_pool_concurrency")
        if isinstance(disabled_pools, (str, bytes)):
            raise CapabilityParameterError("invalid_pool_concurrency")
        self._configured = {}
        for pool, limit in (configured_limits or {}).items():
            pid = _pool_id(pool)
            if not _positive_int(limit):
                raise CapabilityParameterError("invalid_pool_concurrency")
            self._configured[pid] = limit
        self._default = default_limit
        self._threshold = recovery_threshold
        self._pools = {}
        self._disabled = {_pool_id(pool) for pool in (disabled_pools or ())}
        self._lock = RLock()

    def _state(self, pid):
        if pid not in self._pools:
            ceiling = self._configured.get(pid, self._default)
            self._pools[pid] = {
                "ceiling": ceiling,
                "adaptive_limit": ceiling,
                "clean_streak": 0,
                "cooldown_until": 0,
                "hard_paused": False,
                "administratively_disabled": pid in self._disabled,
            }
        return self._pools[pid]

    def record_parallel_probe(self, backend_pool_id: str, verified_parallel_slots: int, *, now_ts: int) -> int:
        pid = _pool_id(backend_pool_id)
        _check_time(now_ts)
        if not _positive_int(verified_parallel_slots):
            raise CapabilityParameterError("invalid_pool_concurrency")
        with self._lock:
            state = self._state(pid)
            unthrottled = state["adaptive_limit"] >= state["ceiling"]
            configured = self._configured.get(pid)
            ceiling = verified_parallel_slots
            if configured is not None:
                ceiling = min(configured, ceiling)
            state["ceiling"] = ceiling
            if unthrottled or state["adaptive_limit"] > ceiling:
                state["adaptive_limit"] = ceiling
            return ceiling

    def record_rate_limit(
        self, backend_pool_id: str, *, now_ts: int,
        cooldown_seconds: int = 30, hard_pause: bool = False,
    ) -> dict:
        pid = _pool_id(backend_pool_id)
        _check_time(now_ts)
        if type(cooldown_seconds) is not int or cooldown_seconds < 0:
            raise CapabilityParameterError("invalid_pool_concurrency")
        if type(hard_pause) is not bool:
            raise CapabilityParameterError("invalid_pool_concurrency")
        with self._lock:
            state = self._state(pid)
            state["adaptive_limit"] = max(1, state["adaptive_limit"] // 2)
            state["clean_streak"] = 0
            state["cooldown_until"] = now_ts + cooldown_seconds
            state["hard_paused"] = bool(hard_pause and cooldown_seconds > 0)
            return {"backend_pool_id": pid, **{
                key: state[key] for key in (
                    "adaptive_limit", "ceiling", "cooldown_until", "hard_paused"
                )
            }}

    def record_success(self, backend_pool_id: str, *, now_ts: int) -> int:
        pid = _pool_id(backend_pool_id)
        _check_time(now_ts)
        with self._lock:
            state = self._state(pid)
            if now_ts >= state["cooldown_until"]:
                state["hard_paused"] = False
                state["clean_streak"] += 1
                if state["clean_streak"] >= self._threshold and state["adaptive_limit"] < state["ceiling"]:
                    state["adaptive_limit"] += 1
                    state["clean_streak"] = 0
            return self.limit_for_pool(pid, now_ts=now_ts)

    def set_pool_enabled(self, backend_pool_id: str, enabled: bool) -> dict:
        pid = _pool_id(backend_pool_id)
        if type(enabled) is not bool:
            raise CapabilityParameterError("invalid_pool_concurrency")
        with self._lock:
            state = self._state(pid)
            if enabled:
                self._disabled.discard(pid)
            else:
                self._disabled.add(pid)
            state["administratively_disabled"] = not enabled
            return {
                "backend_pool_id": pid,
                "enabled": enabled,
                "administratively_disabled": not enabled,
                "adaptive_limit": 0 if not enabled else state["adaptive_limit"],
                "ceiling": state["ceiling"],
            }

    def limit_for_pool(self, backend_pool_id: str, *, now_ts: int) -> int:
        pid = _pool_id(backend_pool_id)
        _check_time(now_ts)
        with self._lock:
            state = self._state(pid)
            if state["administratively_disabled"]:
                return 0
            if state["hard_paused"] and now_ts < state["cooldown_until"]:
                return 0
            return state["adaptive_limit"]

    def effective_limits(
        self, pool_ids=(), *, now_ts: int,
        active_in_flight: Mapping[str, int] | None = None,
    ) -> dict[str, int]:
        _check_time(now_ts)
        if active_in_flight is not None and not isinstance(active_in_flight, Mapping):
            raise CapabilityParameterError("invalid_in_flight_count")
        in_flight = {}
        for pool, count in (active_in_flight or {}).items():
            pid = _pool_id(pool, "invalid_in_flight_count")
            if type(count) is not int or count < 0:
                raise CapabilityParameterError("invalid_in_flight_count")
            in_flight[pid] = in_flight.get(pid, 0) + count
        requested = {_pool_id(pool) for pool in pool_ids}
        with self._lock:
            pools = set(self._pools) | requested | set(in_flight)
            return {
                pid: max(0, self.limit_for_pool(pid, now_ts=now_ts) - in_flight.get(pid, 0))
                for pid in sorted(pools)
            }
