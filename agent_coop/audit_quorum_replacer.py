"""Audit quorum selection and relay epoch allocation.

Selects an independent cross-family audit quorum and allocates relay epochs.
"""

import math

from agent_coop.family_quorum_policy import AUDIT_SEATS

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
    if text in ("", "unknown"):
        return None
    return text


def _clean_str_set(items) -> frozenset:
    return frozenset(s for v in (items or ()) if isinstance(v, str) and (s := v.strip()) and s != "unknown")


def _finite_number(value) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    return math.isfinite(value)


def _identity_reason(candidate):
    if _identity_value(candidate, "origin_family") is None:
        return "unknown_origin_identity"
    for key in ("actor_id", "session_id"):
        if key in candidate and _identity_value(candidate, key) is None:
            return "unknown_origin_identity"
    return None


def _candidate_actor_reason(candidate, tainted_actors, occupied_actors):
    if not isinstance(candidate, dict) or "actor_id" not in candidate:
        return None
    actor = _identity_value(candidate, "actor_id")
    if actor is None:
        return "unknown_candidate_identity"
    if actor in tainted_actors:
        return "tainted_author_origin"
    if actor in occupied_actors:
        return "sibling_family_occupied"
    return None


def _base_reason(candidate, now_ts, max_credit_multiplier, denylisted_profiles):
    if not (_finite_number(max_credit_multiplier) and max_credit_multiplier >= 0):
        return "cost_ceiling_exceeded"
    if (_identity_value(candidate, "profile_id") in denylisted_profiles) or (
            isinstance(candidate, dict) and candidate.get("profile_id") in denylisted_profiles):
        return "denylisted"
    if candidate.get("available") is not True:
        return "candidate_unavailable"
    if candidate.get("quota_exhausted") is not False:
        return "quota_exhausted"
    if candidate.get("handshake_passed") is not True:
        return "handshake_failed"
    expires_at = candidate.get("expires_at")
    if type(expires_at) is not int or expires_at <= now_ts:
        return "observation_stale"
    credit = candidate.get("credit_multiplier")
    numeric = isinstance(credit, (int, float)) and not isinstance(credit, bool)
    if not numeric or not math.isfinite(credit) or credit < 0 or credit > max_credit_multiplier:
        return "cost_ceiling_exceeded"
    return None


def _origin_reason(candidate, tainted_families, tainted_actors, tainted_sessions,
                   occupied_families, occupied_sessions):
    family = _identity_value(candidate, "origin_family")
    optional = {_identity_value(candidate, key) for key in IDENTITY_KEYS[1:]}
    optional.discard(None)
    if family in tainted_families or optional & (set(tainted_actors) | set(tainted_sessions)):
        return "tainted_author_origin"
    if family in occupied_families or optional & set(occupied_sessions):
        return "sibling_family_occupied"
    return None


def _slot_reason(candidate, role_slot, audit_seats):
    if role_slot in audit_seats:
        if candidate.get("tier") != "tier_s":
            return "capability_insufficient"
        if candidate.get("permission_set_id") != "readonly_zero_shell_zero_write":
            return "readonly_evidence_required"
        if candidate.get("evidence_tier") != "verified_readonly_invocation":
            return "readonly_evidence_required"
        return None
    tier = candidate.get("tier")
    if tier not in EXEC_TIERS or EXEC_TIERS[tier] < EXEC_TIERS[ROLE_TO_EXEC_TIER[role_slot]]:
        return "capability_insufficient"
    if candidate.get("permission_set_id") != "verified_isolated_worktree_write":
        return "write_isolation_unverified"
    if candidate.get("evidence_tier") != "verified_isolated_write":
        return "write_isolation_unverified"
    return None


def is_candidate_eligible(candidate, role_slot, *, now_ts=1000, max_credit_multiplier=0.85,
                          denylisted_profiles=frozenset(), tainted_families=frozenset(),
                          tainted_actors=frozenset(), tainted_sessions=frozenset(),
                          occupied_families=frozenset(), occupied_actors=frozenset(),
                          occupied_sessions=frozenset(), audit_seats=AUDIT_SEATS) -> tuple[bool, str]:
    """Return (ok, reason) for a candidate against the role slot rules."""
    if role_slot not in audit_seats and role_slot not in ROLE_TO_EXEC_TIER:
        return (False, "unknown_role_slot")
    tainted_families = _clean_str_set(tainted_families)
    tainted_actors = _clean_str_set(tainted_actors)
    tainted_sessions = _clean_str_set(tainted_sessions)
    occupied_families = _clean_str_set(occupied_families)
    occupied_actors = _clean_str_set(occupied_actors)
    occupied_sessions = _clean_str_set(occupied_sessions)
    denylisted_profiles = _clean_str_set(denylisted_profiles)
    reason = _candidate_actor_reason(candidate, tainted_actors, occupied_actors)
    if reason is not None:
        return (False, reason)
    if isinstance(candidate, dict) and "profile_id" in candidate:
        cand_pid = _identity_value(candidate, "profile_id")
        if cand_pid in tainted_actors:
            return (False, "tainted_author_origin")
        if cand_pid in occupied_actors:
            return (False, "sibling_family_occupied")
    reason = _identity_reason(candidate)
    if reason is not None:
        return (False, reason)
    reason = _base_reason(candidate, now_ts, max_credit_multiplier, denylisted_profiles)
    if reason is not None:
        return (False, reason)
    reason = _origin_reason(candidate, tainted_families, tainted_actors, tainted_sessions,
                            occupied_families, occupied_sessions)
    if reason is not None:
        return (False, reason)
    reason = _slot_reason(candidate, role_slot, audit_seats)
    if reason is not None:
        return (False, reason)
    return (True, "ok")


def _tainted_sets(tainted_origins):
    source = tainted_origins if isinstance(tainted_origins, dict) else {}
    return tuple(_clean_str_set(source.get(key, ())) for key in TAINT_KEYS)


def _normalized_record(source):
    record = dict(source)
    for key in IDENTITY_KEYS:
        record[key] = _identity_value(source, key)
    if isinstance(source.get("profile_id"), str):
        record["profile_id"] = source["profile_id"].strip()
    return record


def _vote_ok(vote, seat, audit_seats, tainted, seen, denylisted=frozenset()):
    if seat not in audit_seats or not isinstance(vote, dict) or vote.get("verdict") != "PASS":
        return False
    identity = tuple(_identity_value(vote, key) for key in IDENTITY_KEYS)
    if None in identity:
        return False
    for value, tainted_set, seen_set in zip(identity, tainted, seen):
        if value in tainted_set or value in seen_set:
            return False
    if "profile_id" in vote:
        pid = _identity_value(vote, "profile_id")
        if pid is None or pid in tainted[1] or pid in seen[1] or pid in denylisted:
            return False
    return True


def _validated_existing(existing_counted_votes, audit_seats, tainted, denylisted):
    kept = {}
    seen = (set(), set(), set())
    for seat, vote in dict(existing_counted_votes or {}).items():
        if not _vote_ok(vote, seat, audit_seats, tainted, seen, denylisted):
            continue
        kept[seat] = _normalized_record(vote)
        for value, seen_set in zip(tuple(_identity_value(vote, key) for key in IDENTITY_KEYS), seen):
            seen_set.add(value)
        pid = _identity_value(vote, "profile_id")
        if pid is not None:
            seen[1].add(pid)
    return kept, seen


def _sort_key(candidate):
    credit = candidate.get("credit_multiplier")
    if isinstance(credit, bool) or not isinstance(credit, (int, float)):
        credit = float("inf")
    return (credit, str(candidate.get("profile_id")))


def _pick_candidate(ordered, seat, policy, occupied, audit_seats):
    for candidate in ordered:
        ok, _reason = is_candidate_eligible(
            candidate, seat, occupied_families=occupied[0], occupied_actors=occupied[1],
            occupied_sessions=occupied[2], audit_seats=audit_seats, **policy)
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
                        audit_seats=AUDIT_SEATS) -> dict:
    """Select an independent audit quorum across origin families."""
    tainted = _tainted_sets(tainted_origins)
    denylisted = _clean_str_set(denylisted_profiles)
    selected, seen = _validated_existing(existing_counted_votes, audit_seats, tainted, denylisted)
    occupied = (set(seen[0]), set(seen[1]), set(seen[2]))
    ordered = sorted((c for c in candidates if isinstance(c, dict)), key=_sort_key)
    policy = dict(now_ts=now_ts, max_credit_multiplier=max_credit_multiplier,
                  denylisted_profiles=denylisted, tainted_families=tainted[0],
                  tainted_actors=tainted[1], tainted_sessions=tainted[2])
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
    """Allocate the next relay epoch after qualified writer stop proof."""
    if qualified_stop_proven is not True:
        raise QuorumHoldError("unknown_writer_stop_unproven")
    epochs = list(prior_epochs)
    for epoch in epochs:
        if type(epoch) is not int or epoch < 0:
            raise ValueError("invalid_epoch")
    return max([0, *epochs]) + 1
