"""Exercise factual probe classification, receipt binding and role floors."""

import unittest

from agent_coop import audit_quorum_replacer
from agent_coop.preflight_probe_builder import (
    ALLOWED_CAPABILITY_TIERS,
    EVIDENCE_TIERS,
    PreflightProbeError,
    build_verified_profile_record,
    classify_probe_outcome,
)

READONLY_SET = "readonly_zero_shell_zero_write"
WRITE_SET = "verified_isolated_worktree_write"
EXEC_DIGEST = "a" * 64
RAW_DIGEST = "b" * 64
BASE_METADATA = {
    "executable_sha256": EXEC_DIGEST,
    "account_group_id": "pool-a",
    "raw_output_sha256": RAW_DIGEST,
}
RECORD_KEYS = (
    "available", "quota_exhausted", "handshake_passed", "tier",
    "capability_tier", "permission_set_id", "evidence_tier",
    "credit_multiplier", "expires_at", "dispatch_eligible", "exclusion_code",
)


class PreflightProbeBuilderTest(unittest.TestCase):
    def _classification(self, **overrides):
        probe = dict(
            auth_ok=True, handshake_rc=0, readonly_invocation_rc=None,
            isolated_write_rc=None, exact_model_id="model-pro",
            permission_set_id=READONLY_SET, **BASE_METADATA,
        )
        probe.update(overrides)
        return classify_probe_outcome(**probe)

    def _record(self, *, permission_set_id, classification, **overrides):
        fields = dict(
            profile_id="profile-a", runtime_id="runtime-alpha",
            runtime_version="1.2.3", origin_family="family-alpha",
            exact_model_id="model-pro", permission_set_id=permission_set_id,
            tier="tier_e2", credit_multiplier=1.5, recorded_at=1000,
            ttl_seconds=600, launch_argv=("runtime-alpha", "--probe"),
            **BASE_METADATA,
        )
        fields.update(overrides)
        return build_verified_profile_record(classification=classification, **fields)

    def test_unauthenticated_runtime_is_excluded(self):
        for auth_ok in (False, 1, "yes"):
            with self.subTest(auth_ok=auth_ok):
                classification = self._classification(auth_ok=auth_ok)
                record = self._record(permission_set_id=READONLY_SET,
                                      classification=classification)
                self.assertEqual(classification["evidence_tier"], "unauthenticated")
                self.assertIsNone(classification["bound_identity"])
                self.assertIs(record["dispatch_eligible"], False)

    def test_missing_or_unknown_metadata_is_excluded(self):
        cases = (
            {"executable_sha256": None}, {"account_group_id": "unknown"},
            {"raw_output_sha256": ""}, {"executable_sha256": "sha256:aaa"},
            {"raw_output_sha256": "B" * 64},
        )
        for overrides in cases:
            with self.subTest(overrides=overrides):
                classification = self._classification(**overrides)
                record = self._record(permission_set_id=READONLY_SET,
                                      classification=classification)
                self.assertEqual(classification["exclusion_code"],
                                 "metadata_or_raw_receipt_missing")
                self.assertIsNone(classification["bound_identity"])
                self.assertIs(record["dispatch_eligible"], False)

    def test_handshake_only_stays_observed_catalog(self):
        classification = self._classification()
        record = self._record(permission_set_id=READONLY_SET,
                              classification=classification)
        self.assertEqual(classification["evidence_tier"], "observed_catalog")
        self.assertIn(classification["evidence_tier"], EVIDENCE_TIERS)
        self.assertEqual(classification["exclusion_code"],
                         "handshake_only_not_role_verified")
        self.assertIs(record["dispatch_eligible"], False)

    def test_verified_readonly_unlocks_readonly_only(self):
        classification = self._classification(readonly_invocation_rc=0)
        record = self._record(permission_set_id=READONLY_SET,
                              classification=classification)
        self.assertEqual(classification["evidence_tier"], "verified_readonly_invocation")
        self.assertIs(record["dispatch_eligible"], True)
        with self.assertRaisesRegex(ValueError, "classification_binding_mismatch"):
            self._record(permission_set_id=WRITE_SET, classification=classification)
        scoped = self._classification(readonly_invocation_rc=0,
                                      permission_set_id=WRITE_SET)
        record = self._record(permission_set_id=WRITE_SET, classification=scoped)
        self.assertIs(record["dispatch_eligible"], False)

    def test_verified_write_keeps_permission_separation(self):
        classification = self._classification(isolated_write_rc=0,
                                              permission_set_id=WRITE_SET)
        record = self._record(permission_set_id=WRITE_SET,
                              classification=classification)
        self.assertEqual(classification["evidence_tier"], "verified_isolated_write")
        self.assertIs(record["dispatch_eligible"], True)
        self.assertIs(classification["dispatch_readonly"], False)
        with self.assertRaisesRegex(ValueError, "classification_binding_mismatch"):
            self._record(permission_set_id=READONLY_SET, classification=classification)
        scoped = self._classification(isolated_write_rc=0)
        record = self._record(permission_set_id=READONLY_SET, classification=scoped)
        self.assertIs(record["dispatch_eligible"], False)

    def test_false_and_non_int_return_codes_are_rejected(self):
        for rc in (False, True, 0.0, "0"):
            with self.subTest(rc=rc):
                classification = self._classification(readonly_invocation_rc=rc)
                record = self._record(permission_set_id=READONLY_SET,
                                      classification=classification)
                self.assertEqual(classification["evidence_tier"], "invalid_return_code")
                self.assertIs(record["dispatch_eligible"], False)

    def test_semantic_error_overrides_successful_return_code(self):
        classification = self._classification(
            readonly_invocation_rc=0, semantic_error=True,
        )
        record = self._record(permission_set_id=READONLY_SET,
                              classification=classification)
        for item in (classification, record):
            self.assertEqual(item["evidence_tier"], "semantic_probe_error")
            self.assertEqual(item["exclusion_code"], "semantic_probe_error")
        self.assertIs(classification["dispatch_readonly"], False)
        self.assertIs(record["dispatch_eligible"], False)

    def test_non_boolean_semantic_error_is_invalid_probe_flag(self):
        classification = self._classification(
            readonly_invocation_rc=0, semantic_error="true",
        )
        record = self._record(permission_set_id=READONLY_SET,
                              classification=classification)
        for item in (classification, record):
            self.assertEqual(item["evidence_tier"], "invalid_probe_flag")
            self.assertEqual(item["exclusion_code"], "invalid_probe_flag")
        self.assertIs(record["dispatch_eligible"], False)

    def test_record_binds_expiry_and_consumer_schema(self):
        classification = self._classification(readonly_invocation_rc=0)
        record = self._record(permission_set_id=READONLY_SET,
                              classification=classification)
        self.assertIsInstance(record, dict)
        self.assertEqual(record["expires_at"], 1600)
        self.assertEqual(record["evidence_tier"], "verified_readonly_invocation")
        self.assertIsNone(record["exclusion_code"])
        self.assertIsInstance(record["launch_argv"], tuple)
        for key in RECORD_KEYS:
            self.assertIn(key, record)
        self.assertIs(record["available"], True)
        self.assertIs(record["handshake_passed"], True)
        self.assertIs(record["quota_exhausted"], False)
        self.assertEqual(record["capability_tier"], record["tier"])

    def test_forged_classification_is_rejected(self):
        forged = {
            "evidence_tier": "verified_isolated_write",
            "dispatch_readonly": False, "dispatch_write": True,
            "exclusion_code": None,
            "bound_identity": ("c" * 64, "pool-b", "d" * 64),
        }
        with self.assertRaisesRegex(ValueError, "classification_binding_mismatch"):
            self._record(permission_set_id=WRITE_SET, classification=forged)

    def test_mismatched_identity_is_rejected(self):
        classification = self._classification(readonly_invocation_rc=0)
        with self.assertRaisesRegex(ValueError, "classification_binding_mismatch"):
            self._record(permission_set_id=READONLY_SET,
                         classification=classification, account_group_id="pool-b")

    def test_invalid_record_inputs_are_rejected(self):
        classification = self._classification(readonly_invocation_rc=0)
        cases = (
            {"ttl_seconds": 0}, {"ttl_seconds": True}, {"recorded_at": "1000"},
            {"launch_argv": ()}, {"launch_argv": ("runtime-alpha", "")},
            {"tier": "tier-e2"}, {"credit_multiplier": True},
            {"credit_multiplier": -1.0}, {"executable_sha256": "sha256:aaa"},
        )
        for overrides in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaises(PreflightProbeError):
                    self._record(permission_set_id=READONLY_SET,
                                 classification=classification, **overrides)

    def test_record_is_consumable_by_quorum_replacer(self):
        classification = self._classification(readonly_invocation_rc=0)
        record = self._record(permission_set_id=READONLY_SET,
                              classification=classification, tier="tier_s",
                              credit_multiplier=0.5)
        ok, reason = audit_quorum_replacer.is_candidate_eligible(
            record, "REVIEW-SPEC", now_ts=record["recorded_at"],
        )
        self.assertTrue(ok, reason)

    def test_declared_audit_tiers_obey_selection_capability_floor(self):
        for tier, expected in (("tier_s1", True), ("tier_s2", False)):
            with self.subTest(tier=tier):
                self.assertIn(tier, ALLOWED_CAPABILITY_TIERS)
                classification = self._classification(readonly_invocation_rc=0)
                record = self._record(permission_set_id=READONLY_SET,
                                      classification=classification, tier=tier,
                                      credit_multiplier=0.5)
                self.assertEqual(record["capability_tier"], tier)
                self.assertIs(record["dispatch_eligible"], True)
                ok, reason = audit_quorum_replacer.is_candidate_eligible(
                    record, "REVIEW-SPEC", now_ts=record["recorded_at"],
                )
                self.assertIs(ok, expected)
                if not expected:
                    self.assertEqual(reason, "capability_insufficient")


if __name__ == "__main__":
    unittest.main()
