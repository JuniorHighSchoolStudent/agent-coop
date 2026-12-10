"""Audit quorum selection and relay epoch allocation."""

import math

from agent_coop.family_quorum_policy import AUDIT_SEATS
from agent_coop.pool_gate_policy import evaluate_pool_gate, normalize_pool_gate_policy

AUDIT_TIERS = {"tier_s1": 3, "tier_s": 2, "tier_s2": 1}
EXEC_TIERS = {"tier_e1": 3, "tier_e2": 2, "tier_e3": 1}
ROLE_TO_EXEC_TIER = {"EXEC-E1": "tier_e1", "EXEC-E2": "tier_e2", "EXEC-E3": "tier_e3"}
IDENTITY_KEYS = ("origin_family", "actor_id", "session_id")
TAINT_KEYS = ("families", "actors", "sessions")


class QuorumHoldError(RuntimeError):
    def __init__(self, code, message=""):
        super().__init__(message or code)
        self.code = code


def _identity_value(candidate, key):
    if not isinstance(candidate, dict):
        return None
    raw = candidate.get(key)
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    return text if text not in ("", "unknown") else None


def _pool_value(record):
    if not isinstance(record, dict):
        return None
    for key in ("backend_pool_id", "backend_pool", "account_group_id"):
        val = _identity_value(record, key)
        if val is not None:
            return val
    return None


def _clean_str_set(items) -> frozenset:
    return frozenset(s for v in (items or ()) if isinstance(v, str) and (s := v.strip()) and s != "unknown")


def _finite_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _effective_audit_rank(record) -> tuple[bool, int]:
    if not isinstance(record, dict):
        return False, 0
    present = [record[k] for k in ("capability_tier", "tier") if k in record]
    if not present:
        return False, 0
    return True, min(AUDIT_TIERS.get(v, 0) for v in present)


def _identity_reason(candidate):
    if _identity_value(candidate, "origin_family") is None:
        return "unknown_origin_identity"
    for key in IDENTITY_KEYS[1:]:
        if key in candidate and _identity_value(candidate, key) is None:
            return "unknown_origin_identity"
    return None


def _candidate_actor_reason(candidate, tainted, occupied):
    if not isinstance(candidate, dict) or "actor_id" not in candidate:
        return None
    actor = _identity_value(candidate, "actor_id")
    if actor is None:
        return "unknown_candidate_identity"
    if actor in tainted:
        return "tainted_author_origin"
    return "sibling_family_occupied" if actor in occupied else None


def _base_reason(candidate, now_ts, ceiling, denylisted):
    if not _finite_number(ceiling) or ceiling < 0:
        return "cost_ceiling_exceeded"
    if candidate.get("profile_id") in denylisted:
        return "denylisted"
    if candidate.get("available") is not True:
        return "candidate_unavailable"
    if candidate.get("quota_exhausted") is not False:
        return "quota_exhausted"
    if candidate.get("handshake_passed") is not True:
        return "handshake_failed"
    expiry = candidate.get("expires_at")
    if type(expiry) is not int or expiry <= now_ts:
        return "observation_stale"
    credit = candidate.get("credit_multiplier")
    if not _finite_number(credit) or credit < 0 or credit > ceiling:
        return "cost_ceiling_exceeded"
    return None


def _origin_reason(candidate, families, actors, sessions, occupied_families, occupied_sessions):
    family = _identity_value(candidate, "origin_family")
    optional = {_identity_value(candidate, key) for key in IDENTITY_KEYS[1:]}
    optional.discard(None)
    if family in families or optional & (set(actors) | set(sessions)):
        return "tainted_author_origin"
    if family in occupied_families or optional & set(occupied_sessions):
        return "sibling_family_occupied"
    return None


def _slot_reason(candidate, role_slot, audit_seats, min_audit_rank=2):
    if role_slot in audit_seats:
        has_tier, rank = _effective_audit_rank(candidate)
        if not has_tier or rank < min_audit_rank:
            return "capability_insufficient"
        if candidate.get("permission_set_id") != "readonly_zero_shell_zero_write":
            return "readonly_evidence_required"
        if candidate.get("evidence_tier") != "verified_readonly_invocation":
            return "readonly_evidence_required"
        return None
    present = [candidate[k] for k in ("tier", "capability_tier")
               if isinstance(candidate, dict) and k in candidate]
    if not present or len(set(present)) > 1:
        return "capability_insufficient"
    tier = present[0]
    if tier not in EXEC_TIERS or EXEC_TIERS[tier] < EXEC_TIERS[ROLE_TO_EXEC_TIER[role_slot]]:
        return "capability_insufficient"
    if candidate.get("permission_set_id") != "verified_isolated_worktree_write":
        return "write_isolation_unverified"
    return None if candidate.get("evidence_tier") == "verified_isolated_write" else "write_isolation_unverified"


def _validate_floor(rank, seats, audit_seats):
    if type(rank) is not int or not 1 <= rank <= 3:
        raise ValueError("invalid_audit_rank")
    if rank < 2 and any(seat in audit_seats and (seat == "SUP" or seat.startswith("SUP-") or seat == "REVIEW" or seat.startswith("REVIEW-")) for seat in seats):
        raise ValueError("auditor_capability_floor_violation")


def is_candidate_eligible(candidate, role_slot, *, now_ts=1000, max_credit_multiplier=0.85,
                          denylisted_profiles=frozenset(), tainted_families=frozenset(),
                          tainted_actors=frozenset(), tainted_sessions=frozenset(),
                          occupied_families=frozenset(), occupied_actors=frozenset(),
                          occupied_sessions=frozenset(), audit_seats=AUDIT_SEATS,
                          min_audit_rank=2, pool_gate_policy=None) -> tuple[bool, str]:
    """Return eligibility and its reason for one role slot."""
    _validate_floor(min_audit_rank, (role_slot,), audit_seats)
    if role_slot not in audit_seats and role_slot not in ROLE_TO_EXEC_TIER:
        return False, "unknown_role_slot"
    gate_norm = normalize_pool_gate_policy(pool_gate_policy) if pool_gate_policy is not None else None
    if gate_norm is not None and not evaluate_pool_gate(_pool_value(candidate), gate_norm)["allowed"]:
        return False, "disabled_by_pool_gate"
    sets = tuple(_clean_str_set(value) for value in (
        tainted_families, tainted_actors, tainted_sessions,
        occupied_families, occupied_actors, occupied_sessions, denylisted_profiles))
    tf, ta, ts, of, oa, os, denied = sets
    reason = _candidate_actor_reason(candidate, ta, oa)
    if reason is None and isinstance(candidate, dict) and "profile_id" in candidate:
        pid = _identity_value(candidate, "profile_id")
        reason = "unknown_candidate_identity" if pid is None else "tainted_author_origin" if pid in ta else "sibling_family_occupied" if pid in oa else None
    if reason is None:
        reason = _identity_reason(candidate)
    if reason is None:
        reason = _base_reason(candidate, now_ts, max_credit_multiplier, denied)
    if reason is None:
        reason = _origin_reason(candidate, tf, ta, ts, of, os)
    if reason is None:
        reason = _slot_reason(candidate, role_slot, audit_seats, min_audit_rank)
    return (reason is None, reason or "ok")


def _tainted_sets(origins):
    source = origins if isinstance(origins, dict) else {}
    return tuple(_clean_str_set(source.get(key, ())) for key in TAINT_KEYS)


def _normalized_record(source):
    record = dict(source)
    for key in IDENTITY_KEYS:
        record[key] = _identity_value(source, key)
    if isinstance(source.get("profile_id"), str):
        record["profile_id"] = source["profile_id"].strip()
    return record


def _vote_ok(vote, seat, audit_seats, tainted, seen, denylisted=frozenset(),
             min_audit_rank=2, require_explicit_vote_tier=False, gate_norm=None):
    if seat not in audit_seats or not isinstance(vote, dict) or vote.get("verdict") != "PASS":
        return False
    if gate_norm is not None and not evaluate_pool_gate(_pool_value(vote), gate_norm)["allowed"]:
        return False
    has_tier, rank = _effective_audit_rank(vote)
    if has_tier and rank < min_audit_rank:
        return False
    if not has_tier and (require_explicit_vote_tier or min_audit_rank > 2):
        return False
    identity = tuple(_identity_value(vote, key) for key in IDENTITY_KEYS)
    if None in identity:
        return False
    if any(value in blocked or value in prior for value, blocked, prior in zip(identity, tainted, seen)):
        return False
    pid = _identity_value(vote, "profile_id")
    return "profile_id" not in vote or (pid is not None and pid not in tainted[1] and pid not in seen[1] and pid not in denylisted)


def _validated_existing(existing, seats, tainted, denylisted, min_audit_rank=2,
                        require_explicit_vote_tier=False, gate_norm=None):
    kept, seen = {}, (set(), set(), set())
    for seat, vote in dict(existing or {}).items():
        if not _vote_ok(vote, seat, seats, tainted, seen, denylisted,
                        min_audit_rank, require_explicit_vote_tier, gate_norm):
            continue
        kept[seat] = _normalized_record(vote)
        for value, group in zip(tuple(_identity_value(vote, key) for key in IDENTITY_KEYS), seen):
            group.add(value)
        pid = _identity_value(vote, "profile_id")
        if pid is not None:
            seen[1].add(pid)
    return kept, seen


def _sort_key(candidate):
    credit = candidate.get("credit_multiplier")
    if isinstance(credit, bool) or not isinstance(credit, (int, float)):
        credit = float("inf")
    return (-_effective_audit_rank(candidate)[1], credit, str(candidate.get("profile_id")))


def _pick_candidate(ordered, seat, policy, occupied, seats):
    for candidate in ordered:
        ok, _ = is_candidate_eligible(candidate, seat, occupied_families=occupied[0],
            occupied_actors=occupied[1], occupied_sessions=occupied[2], audit_seats=seats, **policy)
        if ok:
            return candidate
    return None


def _occupy(occupied, chosen):
    occupied[0].add(_identity_value(chosen, "origin_family"))
    for key, target in (("actor_id", 1), ("profile_id", 1), ("session_id", 2)):
        value = _identity_value(chosen, key)
        if value is not None:
            occupied[target].add(value)


def select_audit_quorum(candidates, tainted_origins, *, existing_counted_votes=None, now_ts=1000,
                        max_credit_multiplier=0.85, denylisted_profiles=frozenset(),
                        audit_seats=AUDIT_SEATS, min_audit_rank=2,
                        require_explicit_vote_tier: bool = False, pool_gate_policy=None) -> dict:
    """Select an independent audit quorum across origin families."""
    _validate_floor(min_audit_rank, audit_seats, audit_seats)
    if type(require_explicit_vote_tier) is not bool:
        raise ValueError("invalid_audit_rank")
    gate_norm = normalize_pool_gate_policy(pool_gate_policy) if pool_gate_policy is not None else None
    tainted = _tainted_sets(tainted_origins)
    denied = _clean_str_set(denylisted_profiles)
    selected, seen = _validated_existing(existing_counted_votes, audit_seats, tainted, denied,
        min_audit_rank, require_explicit_vote_tier, gate_norm)
    occupied = (set(seen[0]), set(seen[1]), set(seen[2]))
    ordered = sorted((c for c in candidates if isinstance(c, dict)), key=_sort_key)
    policy = dict(now_ts=now_ts, max_credit_multiplier=max_credit_multiplier,
        denylisted_profiles=denied, tainted_families=tainted[0], tainted_actors=tainted[1],
        tainted_sessions=tainted[2], min_audit_rank=min_audit_rank,
        pool_gate_policy=pool_gate_policy)
    for seat in audit_seats:
        if seat in selected:
            continue
        chosen = _pick_candidate(ordered, seat, policy, occupied, audit_seats)
        if chosen is None:
            raise QuorumHoldError("cross_family_quorum_unavailable")
        selected[seat] = _normalized_record(chosen)
        _occupy(occupied, chosen)
    return selected


def allocate_relay_epoch(prior_epochs, *, qualified_stop_proven: bool) -> int:
    """Allocate the next epoch after writer stop proof."""
    if qualified_stop_proven is not True:
        raise QuorumHoldError("unknown_writer_stop_unproven")
    epochs = list(prior_epochs)
    if any(type(epoch) is not int or epoch < 0 for epoch in epochs):
        raise ValueError("invalid_epoch")
    return max([0, *epochs]) + 1
