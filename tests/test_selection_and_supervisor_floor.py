"""Selection boundaries and protected audit capability floors."""

import copy
import tempfile
import unittest
from pathlib import Path

from agent_coop.user_selection_policy import (
    SelectionPolicyError,
    apply_user_selection_policy,
    validate_selection_policy,
)
from agent_coop.capability_discovery_allocator import (
    AllocationHoldError,
    allocate_diverse_topology,
)
from agent_coop.audit_quorum_replacer import QuorumHoldError, select_audit_quorum
from agent_coop.family_quorum_policy import validate_vote_submission
from agent_coop.collaboration_doc_governance import DocGovernanceError
from agent_coop.governed_doc_lifecycle import (
    propose_doc_amendment,
    verify_doc_amendment_quorum,
)


def audit_candidate(name, tier="tier_s", cost=0.1):
    return {
        "profile_id": name,
        "runtime_id": "runtime-" + name,
        "model_id": "model-" + name,
        "origin_family": "family-" + name,
        "actor_id": "actor-" + name,
        "session_id": "session-" + name,
        "backend_pool_id": "pool-" + name,
        "tier": tier,
        "capability_tier": tier,
        "permission_set_id": "readonly_zero_shell_zero_write",
        "evidence_tier": "verified_readonly_invocation",
        "available": True,
        "quota_exhausted": False,
        "handshake_passed": True,
        "expires_at": 2000,
        "credit_multiplier": cost,
    }


class SelectionPolicyTests(unittest.TestCase):
    def setUp(self):
        self.profiles = [audit_candidate("public"), audit_candidate("local")]
        self.profiles[0]["model_source"] = "official"
        self.profiles[1]["model_source"] = "custom"

    def test_source_filter_preserves_discovery(self):
        before = copy.deepcopy(self.profiles)
        policy = {"allowed_model_sources": ["official"]}
        normalized = validate_selection_policy(policy)
        self.assertEqual(normalized["allowed_model_sources"], {"official"})
        result = apply_user_selection_policy(self.profiles, policy)
        self.assertEqual(result["selected_profiles"], [self.profiles[0]])
        self.assertEqual(len(result["deselected_profiles"]), 1)
        rejected = result["deselected_profiles"][0]
        self.assertEqual(rejected["profile_id"], "local")
        self.assertEqual(rejected["model_source"], "custom")
        self.assertEqual(rejected["deselection_reason"], "excluded_by_model_source")
        self.assertEqual(self.profiles, before)

    def test_unrestricted_sources_keep_both_discovered_profiles(self):
        policies = [None, {"allowed_model_sources": ["official", "custom"]}]
        for policy in policies:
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
        policies = [
            {"include_pools": ["pool-public"]},
            {"exclude_pools": ["pool-local"]},
            {"include_pools": ["pool-public", "pool-local"],
             "exclude_pools": ["pool-local"]},
        ]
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
        self.assertEqual(result["selected_profiles"][1]["tier"], "tier_s1")
        self.assertEqual(result["selected_profiles"][1]["capability_tier"], "tier_s1")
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

    def test_supervisor_rank_three_requires_flagship_even_when_cost_first(self):
        candidates = [audit_candidate("standard"),
                      audit_candidate("flagship", "tier_s1", 0.6)]
        result = allocate_diverse_topology(
            candidates, exec_roles=(), audit_roles=("SUP",),
            audit_role_min_rank={"SUP": 3}, prefer_higher_capability=False)
        self.assertEqual(result["audit_assignments"]["SUP"]["profile_id"], "flagship")

    def test_ranking_preference_selects_capability_or_cost(self):
        candidates = [audit_candidate("standard", "tier_s", 0.1),
                      audit_candidate("flagship", "tier_s1", 0.6)]
        for preference, expected in ((True, "flagship"), (False, "standard")):
            with self.subTest(prefer_higher_capability=preference):
                result = allocate_diverse_topology(
                    candidates, exec_roles=(), audit_roles=("SUP",),
                    prefer_higher_capability=preference)
                self.assertEqual(result["audit_assignments"]["SUP"]["profile_id"],
                                 expected)


class ReceiptTierTests(unittest.TestCase):
    def test_vote_tier_gate_with_valid_identity_and_digests(self):
        vote = {"seat": "SUP", "verdict": "PASS", "origin_family": "audit-a",
                "actor_id": "actor-a", "session_id": "session-a",
                "input_digest": "input", "policy_digest": "policy",
                "capability_tier": "tier_s"}
        self.assertEqual(validate_vote_submission(
            vote, {}, [], "input", "policy"), (True, "ok"))
        vote["capability_tier"] = "tier_s2"
        self.assertEqual(validate_vote_submission(
            vote, {}, [], "input", "policy"),
            (False, "insufficient_auditor_capability_tier"))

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

    def test_document_receipts_require_strong_explicit_tiers(self):
        with tempfile.TemporaryDirectory() as root:
            proposal = self.make_proposal(root)
            reviews, supervisors = self.receipts(proposal)
            quorum = verify_doc_amendment_quorum(
                proposal, review_receipts=reviews, supervision_receipts=supervisors,
                require_explicit_tier=True)
            self.assertEqual(len(quorum["reviewer_families"]), 3)
            self.assertEqual(len(quorum["supervisor_families"]), 2)
            for group in ("review", "supervision"):
                for tier in ("tier_s2", None):
                    with self.subTest(group=group, tier=tier):
                        reviews, supervisors = self.receipts(proposal)
                        receipt = (reviews if group == "review" else supervisors)[0]
                        if tier is None:
                            receipt.pop("capability_tier")
                        else:
                            receipt["capability_tier"] = tier
                        with self.assertRaises(DocGovernanceError) as caught:
                            verify_doc_amendment_quorum(
                                proposal, review_receipts=reviews,
                                supervision_receipts=supervisors,
                                require_explicit_tier=True)
                        self.assertEqual(caught.exception.code, "quorum_not_satisfied")


if __name__ == "__main__":
    unittest.main()
