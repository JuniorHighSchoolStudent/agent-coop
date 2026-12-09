"""Selection boundaries, weighted pools, and audit capability floors."""

import copy
import tempfile
import unittest
from pathlib import Path

from agent_coop.user_selection_policy import (
    SelectionPolicyError, apply_user_selection_policy, validate_selection_policy,
)
from agent_coop.capability_discovery_allocator import (
    AllocationHoldError, allocate_diverse_topology,
)
from agent_coop.audit_quorum_replacer import QuorumHoldError, select_audit_quorum
from agent_coop.family_quorum_policy import validate_vote_submission
from agent_coop.collaboration_doc_governance import DocGovernanceError
from agent_coop.governed_doc_lifecycle import (
    propose_doc_amendment, verify_doc_amendment_quorum,
)


def audit_candidate(name, tier="tier_s", cost=0.1):
    return {
        "profile_id": name, "runtime_id": "runtime-" + name,
        "model_id": "model-" + name, "origin_family": "family-" + name,
        "actor_id": "actor-" + name, "session_id": "session-" + name,
        "backend_pool_id": "pool-" + name,
        "tier": tier, "capability_tier": tier,
        "permission_set_id": "readonly_zero_shell_zero_write",
        "evidence_tier": "verified_readonly_invocation",
        "available": True, "quota_exhausted": False, "handshake_passed": True,
        "expires_at": 2000, "credit_multiplier": cost,
    }


def audit_vote():
    return {"seat": "SUP", "verdict": "PASS", "origin_family": "family-weak",
            "actor_id": "actor-w", "session_id": "sess-w",
            "input_digest": "input", "policy_digest": "policy"}


class SelectionPolicyTests(unittest.TestCase):
    def setUp(self):
        self.profiles = [audit_candidate("public"), audit_candidate("local")]
        self.profiles[0]["model_source"] = "official"
        self.profiles[1]["model_source"] = "custom"

    def test_source_filter_preserves_discovery(self):
        before = copy.deepcopy(self.profiles)
        policy = {"allowed_model_sources": ["official"]}
        self.assertEqual(validate_selection_policy(policy)["allowed_model_sources"],
                         {"official"})
        result = apply_user_selection_policy(self.profiles, policy)
        self.assertEqual(result["selected_profiles"], [self.profiles[0]])
        self.assertEqual(len(result["deselected_profiles"]), 1)
        rejected = result["deselected_profiles"][0]
        self.assertEqual(rejected["profile_id"], "local")
        self.assertEqual(rejected["model_source"], "custom")
        self.assertEqual(rejected["deselection_reason"], "excluded_by_model_source")
        self.assertEqual(self.profiles, before)

    def test_unrestricted_sources_keep_both_discovered_profiles(self):
        for policy in (None, {"allowed_model_sources": ["official", "custom"]}):
            with self.subTest(policy=policy):
                result = apply_user_selection_policy(self.profiles, policy)
                self.assertEqual(result["selected_profiles"], self.profiles)
                self.assertEqual(result["deselected_profiles"], [])

    def test_prefix_filter_matches_declared_and_observed_model(self):
        for field in ("model_id", "observed_model_id"):
            with self.subTest(field=field):
                profiles = copy.deepcopy(self.profiles)
                profiles[1][field] = "blocked-preview"
                result = apply_user_selection_policy(
                    profiles, {"exclude_model_prefixes": ["blocked-"]})
                self.assertEqual(result["selected_profiles"], [profiles[0]])
                self.assertEqual(result["deselected_profiles"][0][
                    "deselection_reason"], "excluded_by_model_prefix")

    def test_pool_include_and_exclude_filters(self):
        policies = [{"include_pools": ["pool-public"]},
                    {"exclude_pools": ["pool-local"]},
                    {"include_pools": ["pool-public", "pool-local"],
                     "exclude_pools": ["pool-local"]}]
        for policy in policies:
            with self.subTest(policy=policy):
                result = apply_user_selection_policy(self.profiles, policy)
                self.assertEqual(result["selected_profiles"], [self.profiles[0]])
                self.assertEqual(result["deselected_profiles"][0][
                    "deselection_reason"], "excluded_by_pool_filter")

    def test_tier_override_changes_selected_copy_only(self):
        before = copy.deepcopy(self.profiles)
        result = apply_user_selection_policy(self.profiles, {
            "model_tier_overrides": {"model-local": "tier_s1"}})
        for key in ("tier", "capability_tier"):
            self.assertEqual(result["selected_profiles"][1][key], "tier_s1")
        self.assertEqual(result["selected_profiles"][0], self.profiles[0])
        self.assertEqual(self.profiles, before)

    def test_protected_seat_policy_cannot_lower_floor(self):
        for seat in ("SUP", "REVIEW-SPEC"):
            policy = {"audit_role_min_tiers": {seat: "tier_s2"}}
            for operation in (validate_selection_policy,
                              lambda p: apply_user_selection_policy(self.profiles, p)):
                with self.subTest(seat=seat, operation=operation):
                    with self.assertRaises(SelectionPolicyError) as caught:
                        operation(policy)
                    self.assertEqual(caught.exception.code,
                                     "auditor_capability_floor_violation")


class AuditAllocationTests(unittest.TestCase):
    def test_weak_candidates_fail_closed_for_each_protected_seat(self):
        for tier in ("tier_s2", "tier_e3"):
            candidates = [audit_candidate(str(i), tier, 0.01) for i in range(3)]
            for seat in ("SUP", "REVIEW-SPEC"):
                with self.subTest(tier=tier, seat=seat):
                    with self.assertRaises(AllocationHoldError) as caught:
                        allocate_diverse_topology(
                            candidates, exec_roles=(), audit_roles=(seat,))
                    self.assertEqual(caught.exception.code,
                                     "insufficient_cross_family_audit_pool")
                    with self.assertRaises(QuorumHoldError) as caught:
                        select_audit_quorum(candidates, {}, audit_seats=(seat,))
                    self.assertEqual(caught.exception.code,
                                     "cross_family_quorum_unavailable")

    def test_capability_and_cost_preferences_respect_supervisor_floor(self):
        candidates = [audit_candidate("standard"),
                      audit_candidate("flagship", "tier_s1", 0.6)]
        for preference, floor, expected in (
                (True, 2, "flagship"), (False, 2, "standard"),
                (False, 3, "flagship")):
            with self.subTest(preference=preference, floor=floor):
                result = allocate_diverse_topology(
                    candidates, exec_roles=(), audit_roles=("SUP",),
                    audit_role_min_rank={"SUP": floor},
                    prefer_higher_capability=preference)
                self.assertEqual(result["audit_assignments"]["SUP"]["profile_id"],
                                 expected)

    def weighted_candidates(self):
        return [dict(audit_candidate(f"{pool}-{i}"), backend_pool_id=pool)
                for pool in ("pool-heavy", "pool-light") for i in range(3)]

    def test_weighted_single_wave_proportional_split(self):
        candidates = self.weighted_candidates()
        before = copy.deepcopy(candidates)
        result = allocate_diverse_topology(
            candidates, exec_roles=(),
            audit_roles=("REVIEW-A", "REVIEW-B", "SUP-1", "SUP-2"),
            pool_usage_weights={"pool-heavy": 3.0, "pool-light": 1.0})
        self.assertEqual(result["backend_pool_usage"],
                         {"pool-heavy": 3, "pool-light": 1})
        self.assertEqual(result["distinct_family_count"], 4)
        self.assertEqual(len(result["audit_assignments"]), 4)
        self.assertEqual(candidates, before)

    def test_weighted_sequential_usage_frequency(self):
        prior, pools = {}, []
        for index in range(4):
            result = allocate_diverse_topology(
                self.weighted_candidates(), exec_roles=(), audit_roles=("SUP",),
                pool_usage_weights={"pool-heavy": 3.0, "pool-light": 1.0},
                prior_pool_usage=prior)
            pools.append(result["audit_assignments"]["SUP"]["backend_pool_id"])
            prior = result["cumulative_backend_pool_usage"]
            self.assertEqual(sum(prior.values()), index + 1)
        self.assertEqual(pools, ["pool-heavy"] * 3 + ["pool-light"])
        self.assertEqual(prior, {"pool-heavy": 3, "pool-light": 1})

    def test_zero_weight_excludes_policy_and_blocks_direct_allocation(self):
        candidate = audit_candidate("zero")
        weights = {"pool-zero": 0.0}
        result = apply_user_selection_policy([candidate], {"pool_usage_weights": weights})
        self.assertEqual(result["selected_profiles"], [])
        self.assertEqual(result["deselected_profiles"][0]["deselection_reason"],
                         "excluded_by_zero_pool_weight")
        with self.assertRaises(AllocationHoldError) as caught:
            allocate_diverse_topology([candidate], exec_roles=(),
                                     audit_roles=("SUP",), pool_usage_weights=weights)
        self.assertEqual(caught.exception.code, "backend_pool_capacity_exceeded")

    def test_invalid_weights_rejected_by_policy_and_allocator(self):
        for weight in (-1.0, True, False, float("nan")):
            for boundary in ("policy", "allocator"):
                with self.subTest(weight=weight, boundary=boundary):
                    weights = {"pool-a": weight}
                    with self.assertRaises(SelectionPolicyError) as caught:
                        if boundary == "policy":
                            apply_user_selection_policy([], {"pool_usage_weights": weights})
                        else:
                            allocate_diverse_topology([], exec_roles=(),
                                                     audit_roles=(), pool_usage_weights=weights)
                    self.assertEqual(caught.exception.code, "pool_usage_weights_invalid")

    def test_existing_votes_below_floor_are_replaced(self):
        cases = [(2, {"capability_tier": "tier_s2"}),
                 (3, {"tier": "tier_s"}), (3, {}),
                 (2, {"capability_tier": "tier_s1", "tier": "tier_s2"})]
        for floor, tiers in cases:
            with self.subTest(floor=floor, tiers=tiers):
                vote = dict(audit_vote(), **tiers)
                before = copy.deepcopy(vote)
                flagship = audit_candidate("flagship", "tier_s1")
                result = select_audit_quorum(
                    [flagship], {}, existing_counted_votes={"SUP": vote},
                    audit_seats=("SUP",), min_audit_rank=floor)
                self.assertEqual(result, {"SUP": flagship})
                self.assertEqual(vote, before)
                with self.assertRaises(QuorumHoldError) as caught:
                    select_audit_quorum([], {}, existing_counted_votes={"SUP": vote},
                                        audit_seats=("SUP",), min_audit_rank=floor)
                self.assertEqual(caught.exception.code, "cross_family_quorum_unavailable")


class ReceiptTierTests(unittest.TestCase):
    def test_vote_tier_gates_with_valid_identity_and_digests(self):
        cases = [({"capability_tier": "tier_s"}, {}, True),
                 ({"capability_tier": "tier_s1"}, {"min_audit_rank": 3}, True),
                 ({"capability_tier": "tier_s2"}, {}, False),
                 ({"capability_tier": "tier_s1", "tier": "tier_s2"}, {}, False),
                 ({}, {"require_explicit_tier": True}, False),
                 ({}, {"min_audit_rank": 3}, False)]
        for tiers, options, accepted in cases:
            with self.subTest(tiers=tiers, options=options):
                vote = dict(audit_vote(), **tiers)
                expected = (True, "ok") if accepted else (
                    False, "insufficient_auditor_capability_tier")
                self.assertEqual(validate_vote_submission(
                    vote, {}, [], "input", "policy", **options), expected)

    def make_proposal(self, root):
        Path(root, "guide.md").write_text("# Guide\nBefore\n", encoding="utf-8")
        return propose_doc_amendment(
            root=root, doc_slot="guide", rel_path="guide.md", owner_role="AUTHOR",
            author_family="author", rationale="Clarify guidance",
            new_content="# Guide\nAfter\n")

    def receipts(self, proposal):
        common = {"proposal_digest": proposal["proposal_digest"],
                  "capability_tier": "tier_s", "blocking_findings": []}
        reviews = [dict(common, origin_family=f"review-{i}", verdict="PASS")
                   for i in range(3)]
        supervisors = [dict(common, origin_family=f"supervisor-{i}",
                            decision="SUPPORT") for i in range(2)]
        return reviews, supervisors

    def test_document_receipts_default_to_explicit_strong_tiers(self):
        with tempfile.TemporaryDirectory() as root:
            proposal = self.make_proposal(root)
            reviews, supervisors = self.receipts(proposal)
            quorum = verify_doc_amendment_quorum(
                proposal, review_receipts=reviews, supervision_receipts=supervisors)
            self.assertEqual(len(quorum["reviewer_families"]), 3)
            self.assertEqual(len(quorum["supervisor_families"]), 2)
            for group in ("review", "supervision"):
                for tiers in ({}, {"capability_tier": "tier_s2"},
                              {"capability_tier": "tier_s1", "tier": "tier_s2"}):
                    with self.subTest(group=group, tiers=tiers):
                        reviews, supervisors = self.receipts(proposal)
                        receipt = (reviews if group == "review" else supervisors)[0]
                        receipt.pop("capability_tier")
                        receipt.update(tiers)
                        with self.assertRaises(DocGovernanceError) as caught:
                            verify_doc_amendment_quorum(
                                proposal, review_receipts=reviews,
                                supervision_receipts=supervisors)
                        self.assertEqual(caught.exception.code, "quorum_not_satisfied")


if __name__ == "__main__":
    unittest.main()
