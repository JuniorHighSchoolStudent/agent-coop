"""Neutral quorum-tier test fixtures.

All identifiers are vendor-neutral by construction; no real family or
product name appears in this module.
"""

VALID_TIERS = ("tier_s", "tier_e1", "tier_e2", "tier_e3")
VALID_SEATS = ("REVIEW-SPEC", "REVIEW-QUALITY", "SUP")
VALID_VERDICTS = ("PASS", "CHANGES_REQUESTED", "HOLD")


def make_candidate(profile_id, origin_family, tier, permission_set_id, *,
                   credit_multiplier=0.3,
                   evidence_tier="verified_readonly_invocation",
                   expires_at=2000, handshake_passed=True,
                   quota_exhausted=False, available=True) -> dict:
    """Build a candidate dict carrying the exact contract keys."""
    return {
        "profile_id": profile_id,
        "origin_family": origin_family,
        "tier": tier,
        "permission_set_id": permission_set_id,
        "credit_multiplier": credit_multiplier,
        "evidence_tier": evidence_tier,
        "expires_at": expires_at,
        "handshake_passed": handshake_passed,
        "quota_exhausted": quota_exhausted,
        "available": available,
    }


def make_author_attempt(attempt_id="att-1", work_ref="step:w1",
                        origin_family="family_alpha", actor_id="actor-1",
                        session_id="sess-1", epoch=1) -> dict:
    """Build an author attempt recording a single authored work reference."""
    return {
        "attempt_id": attempt_id,
        "work_ref": work_ref,
        "origin_family": origin_family,
        "actor_id": actor_id,
        "session_id": session_id,
        "epoch": epoch,
    }


def make_vote(vote_id, seat, origin_family, actor_id, session_id, verdict,
              input_digest, policy_digest, *, closed_finding_ids=()) -> dict:
    """Build a review or supervision vote with its decision inputs."""
    return {
        "vote_id": vote_id,
        "seat": seat,
        "origin_family": origin_family,
        "actor_id": actor_id,
        "session_id": session_id,
        "verdict": verdict,
        "input_digest": input_digest,
        "policy_digest": policy_digest,
        "closed_finding_ids": closed_finding_ids,
    }


def make_inflight_claim(claim_id="claim-1", work_ref="step:w1",
                        seat="REVIEW-SPEC", origin_family="family_alpha",
                        session_id="sess-1", epoch=1, *, occupancy="held") -> dict:
    """Build an in-flight seat claim for a work reference."""
    return {
        "claim_id": claim_id,
        "work_ref": work_ref,
        "seat": seat,
        "origin_family": origin_family,
        "session_id": session_id,
        "epoch": epoch,
        "occupancy": occupancy,
    }


def make_finding(finding_id, source_seat, *, severity="blocking",
                 closed=False) -> dict:
    """Build a review finding raised by a source seat."""
    return {
        "finding_id": finding_id,
        "source_seat": source_seat,
        "severity": severity,
        "closed": closed,
    }


def sample_five_family_pool() -> list:
    """Return eight neutral candidates spanning five families and four tiers."""
    return [
        make_candidate("profile_s1", "family_alpha", "tier_s", "perm_a"),
        make_candidate("profile_s2", "family_alpha", "tier_e1", "perm_a"),
        make_candidate("profile_s3", "family_beta", "tier_e2", "perm_b"),
        make_candidate("profile_s4", "family_beta", "tier_e3", "perm_b"),
        make_candidate("profile_s5", "family_gamma", "tier_e3", "perm_c"),
        make_candidate("profile_s6", "family_delta", "tier_s", "perm_d"),
        make_candidate("profile_s7", "family_delta", "tier_e1", "perm_d"),
        make_candidate("profile_s8", "family_epsilon", "tier_e2", "perm_e"),
    ]
