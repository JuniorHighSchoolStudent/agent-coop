import unittest

from agent_coop.capability_discovery_allocator import (
    AllocationHoldError,
    allocate_diverse_topology,
    normalize_discovered_catalog,
)


FAMILY_MAP = {f"model_{i}": f"f{i}" for i in range(1, 8)}


def entry(profile, family, *, model="exec", pool=None, tier="tier_e1",
          permission="verified_isolated_worktree_write", evidence="verified_isolated_write",
          available=True, quota=False, expiry=2000, cost=0.2,
          handshake=True, effort="high"):
    return {
        "profile_id": profile, "runtime_id": "runtime", "model_id": model,
        "permission_set_id": permission, "origin_family": family,
        "backend_pool_id": pool or profile, "tier": tier,
        "evidence_tier": evidence, "handshake_passed": handshake,
        "available": available, "quota_exhausted": quota,
        "expires_at": expiry, "credit_multiplier": cost,
        "supported_efforts": [effort],
    }


def topology(audit_families, exec_entries, audit_pool_map=None):
    audit_pool_map = audit_pool_map or {}
    rows = list(exec_entries)
    for family in audit_families:
        rows.append(entry(f"audit_{family}", family, model="audit",
                          tier="tier_s", permission="readonly_zero_shell_zero_write",
                          evidence="verified_readonly_invocation",
                          pool=audit_pool_map.get(family)))
    return rows


class CapabilityDiscoveryAllocatorTests(unittest.TestCase):
    def test_normalization_and_sibling_efforts(self):
        raw = [
            {"runtime_id": "r", "exact_model_id": "model_1", "permission_set_id": "p",
             "declared_family": "alias", "tier": "tier_e1", "backend_pool_id": "shared",
             "supported_efforts": ["low"], "profile_id": "low"},
            {"runtime_id": "r", "model_id": "model_2", "permission_set_id": "p",
             "origin_family": "ignored", "tier": "tier_e1", "backend_pool_id": "shared",
             "supported_efforts": ["high"], "profile_id": "high"},
        ]
        normalized = normalize_discovered_catalog(raw, family_map={"model_1": "family_a", "model_2": "family_b"})
        self.assertEqual([row["profile_id"] for row in normalized], ["high", "low"])
        self.assertEqual(normalized[0]["origin_family"], "family_b")
        self.assertEqual(normalized[1]["model_id"], "model_1")
        self.assertEqual(normalized[1]["exact_model_id"], "model_1")
        self.assertEqual(normalized[0]["backend_pool_id"], normalized[1]["backend_pool_id"])
        self.assertEqual(normalized[1]["supported_efforts"], ("low",))
        self.assertIsNone(normalized[0]["available"])
        self.assertIsNone(normalized[0]["quota_exhausted"])
        self.assertIsNone(normalized[0]["expires_at"])
        self.assertIsNone(normalized[0]["credit_multiplier"])
        implicit = [
            {"runtime_id": "r", "model_id": "model_1", "permission_set_id": "p",
             "tier": "tier_e1", "supported_efforts": ["low"]},
            {"runtime_id": "r", "model_id": "model_1", "permission_set_id": "p",
             "tier": "tier_e1", "supported_efforts": ["high"]},
        ]
        auto_ids = {row["profile_id"] for row in normalize_discovered_catalog(
            implicit, family_map={"model_1": "family_a"})}
        self.assertEqual(len(auto_ids), 2)
        with self.assertRaisesRegex(ValueError, "duplicate_profile_id"):
            normalize_discovered_catalog([raw[0], dict(raw[0])], family_map={"model_1": "f"})
        bad = dict(raw[0], profile_id="bad", declared_family="unknown")
        with self.assertRaisesRegex(ValueError, "origin_family_unknown"):
            normalize_discovered_catalog([bad], family_map={})

    def test_eligibility_fails_closed(self):
        base = entry("ok", "f1")
        invalid = []
        for value in (None, 0, False):
            invalid.append(dict(base, profile_id=f"handshake_{value}", handshake_passed=value))
        for value in (None, False):
            row = dict(base, profile_id=f"available_{value}", available=value)
            invalid.append(row)
        invalid.extend([
            dict(base, profile_id="quota_none", quota_exhausted=None),
            dict(base, profile_id="quota_true", quota_exhausted=True),
            dict(base, profile_id="expiry_bool", expires_at=True),
            dict(base, profile_id="expiry_old", expires_at=1000),
            dict(base, profile_id="cost_bool", credit_multiplier=True),
            dict(base, profile_id="cost_high", credit_multiplier=0.9),
            dict(base, profile_id="family_unknown", origin_family="unknown"),
            dict(base, profile_id="pool_unknown", backend_pool_id="unknown"),
            dict(base, profile_id="wrong_permission", permission_set_id="readonly_zero_shell_zero_write"),
            dict(base, profile_id="wrong_evidence", evidence_tier="observed_catalog"),
        ])
        missing_handshake = dict(base, profile_id="handshake_missing")
        del missing_handshake["handshake_passed"]
        invalid.append(missing_handshake)
        missing_available = dict(base, profile_id="available_missing")
        del missing_available["available"]
        invalid.append(missing_available)
        for row in invalid:
            with self.subTest(profile=row["profile_id"]):
                with self.assertRaises(AllocationHoldError):
                    allocate_diverse_topology(topology(["a", "b", "c"], [row]))

    def test_shared_backend_load_balancing(self):
        exec_rows = [entry(f"e{i}", f"f{i}", pool="pool_shared" if i <= 4 else f"pool_{i-4}")
                     for i in range(1, 8)]
        audit_families = ["f1", "f2", "f3", "f4", "f5", "f6", "f7"]
        rows = topology(audit_families, exec_rows,
                        audit_pool_map={f"f{i}": ("pool_shared" if i <= 4 else f"pool_{i-4}")
                                        for i in range(1, 8)})
        result = allocate_diverse_topology(rows)
        usage = result["backend_pool_usage"]
        self.assertEqual(len(usage), 4)
        self.assertEqual(usage["pool_shared"], 3)
        standbys = result["unoccupied_audit_standbys"]
        loads = [usage.get(item["backend_pool_id"], 0) for item in standbys]
        self.assertEqual(loads, sorted(loads))

    def test_backend_pool_cap_enforcement(self):
        audits = ["a", "b", "c", "d", "e", "f"]
        separate = [entry(f"e{i}", f"x{i}", pool=f"pool{i}") for i in range(1, 4)]
        result = allocate_diverse_topology(topology(audits, separate), max_per_backend_pool=1)
        self.assertEqual(max(result["backend_pool_usage"].values()), 1)
        shared = [entry(f"s{i}", f"x{i}", pool="one") for i in range(1, 4)]
        with self.assertRaises(AllocationHoldError) as caught:
            allocate_diverse_topology(topology(audits, shared), max_per_backend_pool=1)
        self.assertEqual(caught.exception.code, "backend_pool_capacity_exceeded")
        with self.assertRaisesRegex(ValueError, "max_per_backend_pool_invalid"):
            allocate_diverse_topology(topology(audits, separate), max_per_backend_pool=0)

    def test_joint_search_preserves_quorum(self):
        audits = ["f1", "f2", "f3", "f4"]
        exec_rows = [
            entry("cheap_f1", "f1", tier="tier_e1", cost=0.1),
            entry("costly_f2", "f2", tier="tier_e1", cost=0.2),
            entry("only_f2_e2", "f2", tier="tier_e2", cost=0.1),
        ]
        result = allocate_diverse_topology(
            topology(audits, exec_rows), exec_roles=("EXEC-E1", "EXEC-E2"),
            audit_roles=("REVIEW-SPEC", "REVIEW-QUALITY", "SUP"),
        )
        self.assertEqual(tuple(item["profile_id"] for item in result["exec_assignments"].values()),
                         ("costly_f2", "only_f2_e2"))
        self.assertEqual(result["tainted_families"], frozenset({"f2"}))
        self.assertEqual({item["origin_family"] for item in result["audit_assignments"].values()},
                         {"f1", "f3", "f4"})

    def test_exec_seats_require_distinct_profiles(self):
        exec_rows = [
            entry("sib_cheap", "f_shared", pool="pool_exec", cost=0.1),
            entry("sib_mid", "f_shared", pool="pool_exec", cost=0.2),
            entry("sib_high", "f_shared", pool="pool_exec", cost=0.3),
        ]
        result = allocate_diverse_topology(topology(["a", "b", "c"], exec_rows))
        self.assertEqual({item["profile_id"] for item in result["exec_assignments"].values()},
                         {"sib_cheap", "sib_mid", "sib_high"})
        with self.assertRaises(AllocationHoldError) as caught:
            allocate_diverse_topology(topology(["a", "b", "c"], exec_rows[:2]))
        self.assertEqual(caught.exception.code, "execution_pool_starved_or_quorum_conflict")

    def test_hold_errors_and_unknown_role(self):
        with self.assertRaises(AllocationHoldError) as caught:
            allocate_diverse_topology(topology(["a", "b"], [entry("e", "x")]))
        self.assertEqual(caught.exception.code, "insufficient_cross_family_audit_pool")
        with self.assertRaises(AllocationHoldError) as caught:
            allocate_diverse_topology(topology(["a", "b", "c"], []))
        self.assertEqual(caught.exception.code, "execution_pool_starved_or_quorum_conflict")
        with self.assertRaisesRegex(ValueError, "unknown_exec_role"):
            allocate_diverse_topology(topology(["a", "b", "c"], []), exec_roles=("EXEC-X",))
