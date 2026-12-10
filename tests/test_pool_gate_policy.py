import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_coop import cli
from agent_coop.audit_quorum_replacer import QuorumHoldError, select_audit_quorum
from agent_coop.governed_doc_lifecycle import (
    propose_doc_amendment,
    verify_doc_amendment_quorum,
)
from agent_coop.live_capability_scanner import AdaptivePoolConcurrencyTracker
from agent_coop.pool_gate_policy import PoolGatePolicyError, apply_pool_gate_overrides
from agent_coop.runtime_environment_discovery import discover_user_environment
from agent_coop.user_selection_policy import apply_user_selection_policy


class PoolGatePolicyTests(unittest.TestCase):
    def setUp(self):
        self.profile = {
            "profile_id": "profile-a",
            "model_id": "model-pro",
            "backend_pool_id": "pool-paused",
            "origin_family": "family-a",
            "tier": "tier_s1",
        }
        self.disabled = {
            "pool_gates": {
                "pool-paused": {"enabled": False, "reason": "paused_for_sprint"}
            },
            "pool_usage_weights": {"pool-paused": 4.0, "pool-alpha": 1.0},
        }

    def test_pool_gate_toggle_disable_and_reenable_preserves_usage_weights(self):
        denied = apply_user_selection_policy(
            [self.profile], dict(self.disabled, enforce_pool_gates=True)
        )
        self.assertEqual(denied["selected_profiles"], [])
        self.assertEqual(
            denied["deselected_profiles"][0]["deselection_reason"],
            "disabled_by_pool_gate",
        )
        reopened = apply_pool_gate_overrides(self.disabled, enable_pools=["pool-paused"])
        allowed = apply_user_selection_policy([self.profile], reopened)
        self.assertEqual(allowed["selected_profiles"], [self.profile])
        self.assertEqual(allowed["pool_usage_weights"]["pool-paused"], 4.0)
        bypass = apply_pool_gate_overrides(self.disabled, enforce_pool_gates=False)
        result = apply_user_selection_policy([self.profile], bypass)
        self.assertFalse(result["pool_gate_policy"]["pool_gates"]["pool-paused"]["enabled"])
        self.assertEqual(result["disabled_pools"], [])
        with self.assertRaises(PoolGatePolicyError) as raised:
            apply_pool_gate_overrides(
                {}, enable_pools=["pool-a"], disable_pools=["pool-a"]
            )
        self.assertEqual(raised.exception.code, "conflicting_pool_gate_override")

    def test_default_pool_enabled_false_zero_trust_allowlist_mode(self):
        profile = dict(self.profile, backend_pool_id="pool-unlisted")
        policy = {"default_pool_enabled": False}
        result = apply_user_selection_policy([profile], policy)
        self.assertEqual(result["selected_profiles"], [])
        self.assertEqual(
            result["deselected_profiles"][0]["deselection_reason"],
            "disabled_by_pool_gate",
        )
        explicit = dict(policy, pool_gates={"pool-unlisted": {"enabled": True}})
        self.assertEqual(
            len(apply_user_selection_policy([profile], explicit)["selected_profiles"]), 1
        )
        override = apply_pool_gate_overrides(policy, enable_pools=["pool-unlisted"])
        self.assertEqual(
            len(apply_user_selection_policy([profile], override)["selected_profiles"]), 1
        )

    def _discovery(self, policy, calls):
        def probe(spec, executable):
            calls.append(spec["account_group_id"])
            return {
                "auth_ok": True,
                "runtime_version": "1",
                "executable_sha256": "a" * 64,
                "models": [{
                    "model_id": "model-pro",
                    "permission_set_id": "readonly_zero_shell_zero_write",
                    "handshake_rc": 0,
                    "readonly_invocation_rc": 0,
                    "raw_output_sha256": "b" * 64,
                }],
            }

        return discover_user_environment(
            [{"runtime_id": "runtime-a", "account_group_id": "pool-paused",
              "executable_names": ["runner"]}],
            probe_driver=probe,
            lineage_policy={"exact_map": {"model-pro": "family-a"}},
            tier_policy={"exact_tiers": {"model-pro": "tier_s1"}},
            now_ts=100,
            file_exists_fn=lambda path: True,
            pool_gate_policy=policy,
        )

    def test_pre_probe_discovery_skips_disabled_pool_and_probes_when_reenabled_or_gate_off(self):
        calls = []
        denied = self._discovery(self.disabled, calls)
        self.assertEqual(calls, [])
        self.assertEqual(denied["dispatchable_profiles"], [])
        self.assertEqual(
            denied["quarantined_profiles"][0]["exclusion_code"],
            "disabled_by_pool_gate",
        )
        opened = apply_pool_gate_overrides(self.disabled, enable_pools=["pool-paused"])
        reopened = self._discovery(opened, calls)
        self.assertEqual(calls, ["pool-paused"])
        self.assertTrue(reopened["dispatchable_profiles"])
        calls.clear()
        bypass = apply_pool_gate_overrides(self.disabled, enforce_pool_gates=False)
        bypassed = self._discovery(bypass, calls)
        self.assertEqual(calls, ["pool-paused"])
        self.assertTrue(bypassed["dispatchable_profiles"])

    def test_adaptive_tracker_administrative_disable_and_reenable(self):
        tracker = AdaptivePoolConcurrencyTracker(
            configured_limits={"pool-a": 3}, disabled_pools=["pool-a"]
        )
        self.assertEqual(tracker.limit_for_pool("pool-a", now_ts=100), 0)
        tracker.record_success("pool-a", now_ts=200)
        self.assertEqual(tracker.limit_for_pool("pool-a", now_ts=200), 0)
        tracker.set_pool_enabled("pool-a", True)
        self.assertEqual(tracker.limit_for_pool("pool-a", now_ts=201), 3)
        tracker.set_pool_enabled("pool-a", False)
        self.assertEqual(tracker.limit_for_pool("pool-a", now_ts=202), 0)

    def _vote(self, family, pool="pool-paused"):
        return {
            "profile_id": "profile-" + family,
            "origin_family": family,
            "actor_id": "actor-" + family,
            "session_id": "session-" + family,
            "backend_pool_id": pool,
            "verdict": "PASS",
            "available": True,
            "quota_exhausted": False,
            "handshake_passed": True,
            "expires_at": 2000,
            "credit_multiplier": 0.2,
            "tier": "tier_s1",
            "capability_tier": "tier_s1",
            "permission_set_id": "readonly_zero_shell_zero_write",
            "evidence_tier": "verified_readonly_invocation",
        }

    def test_quorum_replacer_and_doc_amendment_block_disabled_pool_and_accept_when_opened(self):
        votes = [self._vote("family-" + suffix) for suffix in "abcde"]
        seats = ("REVIEW-SPEC", "REVIEW-QUALITY", "SUP")
        with self.assertRaises(QuorumHoldError):
            select_audit_quorum(
                votes, {}, existing_counted_votes={"REVIEW-SPEC": votes[0]},
                audit_seats=seats, pool_gate_policy=self.disabled,
            )
        opened = apply_pool_gate_overrides(self.disabled, enable_pools=["pool-paused"])
        selected = select_audit_quorum(votes, {}, audit_seats=seats, pool_gate_policy=opened)
        self.assertEqual(len(selected), 3)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            document = root / "guide.md"
            document.write_text("# Guide\n\nInitial text.\n", encoding="utf-8")
            proposal = propose_doc_amendment(
                root=root, doc_slot="guide", rel_path="guide.md",
                owner_role="DOC-OWNER", author_family="family-f",
                rationale="Clarify the guide.", new_content="# Guide\n\nUpdated text.\n",
            )
            reviews = [self._receipt(proposal, f"family-{c}", "verdict", "PASS")
                       for c in "abc"]
            supervisors = [self._receipt(proposal, f"family-{c}", "decision", "SUPPORT")
                           for c in "de"]
            with self.assertRaisesRegex(Exception, "disabled_by_pool_gate"):
                verify_doc_amendment_quorum(
                    proposal, review_receipts=reviews, supervision_receipts=supervisors,
                    pool_gate_policy=self.disabled,
                )
            result = verify_doc_amendment_quorum(
                proposal, review_receipts=reviews, supervision_receipts=supervisors,
                pool_gate_policy=opened,
            )
            self.assertEqual(len(result["reviewer_families"]), 3)
            self._docs_cli_gate(root, proposal, reviews, supervisors)

    def _receipt(self, proposal, family, key, value):
        return {
            "proposal_digest": proposal["proposal_digest"], key: value,
            "origin_family": family, "backend_pool_id": "pool-paused",
            "tier": "tier_s1", "capability_tier": "tier_s1",
        }

    def _docs_cli_gate(self, root, proposal, reviews, supervisors):
        proposal_path = root / "proposal.json"
        review_path = root / "reviews.json"
        supervision_path = root / "supervisions.json"
        policy_path = root / "policy.json"
        proposal_path.write_text(json.dumps(proposal), encoding="utf-8")
        review_path.write_text(json.dumps(reviews), encoding="utf-8")
        supervision_path.write_text(json.dumps(supervisors), encoding="utf-8")
        policy_path.write_text(json.dumps(self.disabled), encoding="utf-8")
        args = ["docs", "apply", "--root", str(root), "--journal-dir", str(root / "journal"),
                "--proposal", str(proposal_path), "--reviews", str(review_path),
                "--supervisions", str(supervision_path), "--selection-policy", str(policy_path)]
        with patch("sys.stdout"):
            self.assertEqual(cli.main(args), 1)
            self.assertEqual(cli.main(args + ["--enable-pool", "pool-paused"]), 0)

    def test_cli_pool_gate_command_write_policy_and_watched_exec_dispatch_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            policy_path = root / "policy.json"
            updated_path = root / "updated.json"
            policy_path.write_text(json.dumps(self.disabled), encoding="utf-8")
            with patch("sys.stdout"):
                self.assertEqual(cli.main([
                    "pool-gate", "--selection-policy", str(policy_path),
                    "--pool", "pool-paused",
                ]), 2)
                self.assertEqual(cli.main([
                    "pool-gate", "--selection-policy", str(policy_path),
                    "--enable-pool", "pool-paused", "--write-policy", str(updated_path),
                    "--pool", "pool-paused",
                ]), 0)
            saved = json.loads(updated_path.read_text(encoding="utf-8"))
            self.assertTrue(saved["pool_gates"]["pool-paused"]["enabled"])
            command = ["watched-exec", "--backend-pool", "pool-paused",
                       "--selection-policy", str(policy_path)]
            child = ["--", sys.executable, "-c", "raise SystemExit(0)"]
            with patch("agent_coop.cli_commands.run_watched_headless_subprocess") as runner:
                with patch("sys.stdout"):
                    self.assertEqual(cli.main(command + child), 2)
                runner.assert_not_called()
                runner.return_value = {
                    "status": "completed", "returncode": 0,
                    "stdout_bytes": b"", "stderr_bytes": b"",
                }
                with patch("sys.stdout"):
                    self.assertEqual(cli.main(command + ["--enable-pool", "pool-paused"] + child), 0)
                runner.assert_called_once()
            with patch("agent_coop.cli_commands.run_watched_headless_subprocess") as runner:
                runner.return_value = {
                    "status": "completed", "returncode": 0,
                    "stdout_bytes": b"", "stderr_bytes": b"",
                }
                with patch("sys.stdout"):
                    self.assertEqual(cli.main(command + ["--no-enforce-pool-gates"] + child), 0)
                runner.assert_called_once()


if __name__ == "__main__":
    unittest.main()
