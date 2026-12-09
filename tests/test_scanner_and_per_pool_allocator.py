import unittest

from agent_coop.capability_discovery_allocator import AllocationHoldError, allocate_diverse_topology
from agent_coop.live_capability_scanner import AdaptivePoolConcurrencyTracker, CapabilityParameterError, compile_model_invocation_params, expand_discovered_runtime_catalog
from agent_coop.preflight_probe_builder import PreflightProbeError, build_verified_profile_record, classify_probe_outcome


FAMILY_MAP = {f"m{i}": f"fam_{i}" for i in range(1, 8)}


def entry(profile, family, *, model="exec", pool=None, tier="tier_e1",
          permission="verified_isolated_worktree_write",
          evidence="verified_isolated_write", cost=0.2, effort="high"):
    return {
        "profile_id": profile, "runtime_id": "runtime_cli", "model_id": model,
        "permission_set_id": permission, "origin_family": family,
        "backend_pool_id": pool or profile, "tier": tier,
        "evidence_tier": evidence, "handshake_passed": True,
        "available": True, "quota_exhausted": False, "expires_at": 2000,
        "credit_multiplier": cost, "supported_efforts": [effort],
    }


def topology(audits, executions, audit_pools=None):
    rows = list(executions)
    for family in audits:
        rows.append(entry(
            f"audit_{family}", family, model="audit", pool=(audit_pools or {}).get(family),
            tier="tier_s", permission="readonly_zero_shell_zero_write",
            evidence="verified_readonly_invocation",
        ))
    return rows


def build_record_with_cost(value):
    classification = classify_probe_outcome(
        auth_ok=True, handshake_rc=0, readonly_invocation_rc=0,
        isolated_write_rc=None, executable_sha256="a" * 64,
        account_group_id="grp", raw_output_sha256="b" * 64,
        exact_model_id="m1", permission_set_id="readonly_zero_shell_zero_write",
    )
    return build_verified_profile_record(
        classification=classification, profile_id="p1", runtime_id="rt",
        runtime_version="1.0", origin_family="fam_a", exact_model_id="m1",
        account_group_id="grp", permission_set_id="readonly_zero_shell_zero_write",
        tier="tier_s", executable_sha256="a" * 64, raw_output_sha256="b" * 64,
        credit_multiplier=value, recorded_at=100, ttl_seconds=60, launch_argv=["rt"],
    )


class ScannerAndAllocatorTests(unittest.TestCase):
    def test_multi_slot_pool_limit_and_invalid_limits(self):
        executions = [entry(f"e{i}", f"fam_{i}", pool="pool_multi") for i in range(1, 5)]
        rows = topology([f"audit_{i}" for i in range(1, 4)], executions)
        result = allocate_diverse_topology(
            rows, pool_concurrency_limits={"pool_multi": 3, "pool_aux": 2, "pool_ext": 2}
        )
        self.assertEqual(result["backend_pool_usage"]["pool_multi"], 3)
        for bad in (-1, True):
            with self.subTest(limit=bad), self.assertRaisesRegex(
                ValueError, "pool_concurrency_limits_invalid"
            ):
                allocate_diverse_topology(rows, pool_concurrency_limits={"pool_multi": bad})

    def test_cooled_pool_excluded_and_capacity_hold(self):
        executions = [entry(f"e{i}", f"fam_{i}", pool="pool_cooled") for i in range(1, 4)]
        rows = topology(["audit_a", "audit_b", "audit_c"], executions)
        with self.assertRaises(AllocationHoldError) as caught:
            allocate_diverse_topology(rows, pool_concurrency_limits={"pool_cooled": 0})
        self.assertEqual(caught.exception.code, "backend_pool_capacity_exceeded")

    def test_audit_panel_prefers_three_pools_at_equal_peak(self):
        executions = [
            entry("EXEC-E1", "exec_a", pool="exec_pool_1"),
            entry("EXEC-E2", "exec_b", pool="exec_pool_1"),
            entry("EXEC-E3", "exec_c", pool="exec_pool_2"),
        ]
        audits = [
            entry("audit_a", "fam_a", model="audit", pool="audit_x", cost=0.1,
                  tier="tier_s", permission="readonly_zero_shell_zero_write",
                  evidence="verified_readonly_invocation"),
            entry("audit_b_same_pool", "fam_b", model="audit", pool="audit_x", cost=0.05,
                  tier="tier_s", permission="readonly_zero_shell_zero_write",
                  evidence="verified_readonly_invocation"),
            entry("audit_c", "fam_c", model="audit", pool="audit_y", cost=0.1,
                  tier="tier_s", permission="readonly_zero_shell_zero_write",
                  evidence="verified_readonly_invocation"),
            entry("audit_d_exec_pool", "fam_d", model="audit", pool="exec_pool_2", cost=0.2,
                  tier="tier_s", permission="readonly_zero_shell_zero_write",
                  evidence="verified_readonly_invocation"),
        ]
        res = allocate_diverse_topology(executions + audits)
        selected = res["audit_assignments"]
        self.assertEqual(len(selected), 3)
        self.assertIn("audit_d_exec_pool", {item["profile_id"] for item in selected.values()})
        self.assertEqual(
            len({item["backend_pool_id"] for item in selected.values()}), 3
        )

    def test_nonfinite_costs_fail_closed(self):
        for value in (float("nan"), float("inf")):
            with self.subTest(value=value):
                rows = topology(["a", "b", "c"], [entry("e", "x", cost=value)])
                with self.assertRaises(AllocationHoldError):
                    allocate_diverse_topology(rows)
                with self.assertRaisesRegex(ValueError, "max_credit_multiplier_invalid"):
                    allocate_diverse_topology(
                        topology(["a", "b", "c"], [entry("e", "x")]),
                        max_credit_multiplier=value,
                    )
                with self.assertRaises(PreflightProbeError):
                    build_record_with_cost(value)

    def test_padded_deny_lists_and_taint_are_normalized(self):
        rows = topology(
            ["fam_a", "fam_b", "fam_c"],
            [entry("p1", "fam_a", model="m1"), entry("p2", "fam_d", model="m2")],
        )
        with self.assertRaises(AllocationHoldError):
            allocate_diverse_topology(
                rows, denylisted_profiles={"  p1  "}, denylisted_models={"  m1  "},
                prior_tainted_families={"  fam_a  "},
            )

    def test_effort_expansion_and_invocation_validation(self):
        descriptor = {
            "runtime_id": "runtime_cli", "model_id": "m1", "permission_set_id": "exec",
            "declared_family": "alias", "tier": "tier_e1", "backend_pool_id": "pool_multi",
            "profile_id": "multi", "expand_efforts": True,
            "supported_efforts": ["low", "medium", "high"],
            "effort_tiers": {"high": "tier_e1", "medium": "tier_e2", "low": "tier_e3"},
        }
        profiles = expand_discovered_runtime_catalog([descriptor], family_map={"m1": "fam_a"})
        self.assertEqual({row["profile_id"] for row in profiles},
                         {"multi:low", "multi:medium", "multi:high"})
        for tier in ("tier_e1", "tier_e2", "tier_e3"):
            self.assertIn(tier, {row["tier"] for row in profiles})
        profile = next(row for row in profiles if row["profile_id"] == "multi:high")
        with self.assertRaises(CapabilityParameterError) as caught:
            compile_model_invocation_params(profile, requested_effort="xhigh", session_id="s1")
        self.assertEqual(caught.exception.code, "unsupported_reasoning_effort")
        ambiguous = dict(profile, supported_efforts=("low", "high"), default_effort=None)
        with self.assertRaises(CapabilityParameterError) as caught:
            compile_model_invocation_params(ambiguous, requested_effort=None, session_id="s1")
        self.assertEqual(caught.exception.code, "ambiguous_reasoning_effort")
        with self.assertRaises(CapabilityParameterError) as caught:
            compile_model_invocation_params(profile, requested_effort="high", session_id="unknown")
        self.assertEqual(caught.exception.code, "invalid_session_id")
        valid = compile_model_invocation_params(profile, requested_effort="high", session_id="s1")
        self.assertIn("--reasoning-effort", valid["argv"])
        self.assertIn("high", valid["argv"])
        index = valid["argv"].index("--setting-sources")
        self.assertEqual(valid["argv"][index + 1], "none")

    def test_adaptive_pool_parallel_probe_and_recovery(self):
        tracker = AdaptivePoolConcurrencyTracker(recovery_threshold=2)
        self.assertEqual(tracker.limit_for_pool("pool_multi", now_ts=100), 4)
        tracker.record_parallel_probe("pool_multi", 3, now_ts=100)
        self.assertEqual(tracker.limit_for_pool("pool_multi", now_ts=100), 3)
        tracker.record_rate_limit(
            "pool_multi", now_ts=110, cooldown_seconds=20, hard_pause=True
        )
        self.assertEqual(tracker.limit_for_pool("pool_multi", now_ts=120), 0)
        self.assertEqual(tracker.limit_for_pool("pool_multi", now_ts=130), 1)
        tracker.record_success("pool_multi", now_ts=131)
        tracker.record_success("pool_multi", now_ts=132)
        limits = tracker.effective_limits(now_ts=132, active_in_flight={"pool_multi": 1})
        self.assertEqual(limits["pool_multi"], 1)
        self.assertEqual(tracker.limit_for_pool("pool_multi", now_ts=132), 2)
        tracker.record_success("pool_multi", now_ts=133)
        tracker.record_success("pool_multi", now_ts=134)
        self.assertEqual(tracker.limit_for_pool("pool_multi", now_ts=134), 3)
