"""Counterexample tests for preflight probe classification and packaging.
Scope: dispatch-eligibility counterexamples, receipt strictness and
classification binding.
Status: implemented for the AC-ONB-INSPECT slice.
"""

from __future__ import annotations

import importlib
import unittest

from agent_coop.preflight_probe_builder import (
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
    "account_group_id": "group-one",
    "raw_output_sha256": RAW_DIGEST,
}

RECORD_KEYS = (
    "available", "quota_exhausted", "handshake_passed", "tier",
    "capability_tier", "permission_set_id", "evidence_tier",
    "credit_multiplier", "expires_at", "dispatch_eligible", "exclusion_code",
)


class PreflightProbeBuilderTest(unittest.TestCase):
    def _classification(self, **overrides):
        probe = {
            "auth_ok": True,
            "handshake_rc": 0,
            "readonly_invocation_rc": None,
            "isolated_write_rc": None,
            "exact_model_id": "model_pro",
            "permission_set_id": READONLY_SET,
            **BASE_METADATA,
        }
        probe.update(overrides)
        return classify_probe_outcome(**probe)

    def _record(self, *, permission_set_id, classification, **overrides):
        fields = {
            "profile_id": "profile-one",
            "runtime_id": "runtime_alpha",
            "runtime_version": "1.2.3",
            "executable_sha256": EXEC_DIGEST,
            "origin_family": "family_one",
            "exact_model_id": "model_pro",
            "account_group_id": "group-one",
            "permission_set_id": permission_set_id,
            "tier": "tier_e2",
            "credit_multiplier": 1.5,
            "recorded_at": 1000,
            "ttl_seconds": 600,
            "launch_argv": ("runtime_alpha", "--probe"),
            "raw_output_sha256": RAW_DIGEST,
        }
        fields.update(overrides)
        return build_verified_profile_record(classification=classification, **fields)

    def _optional_module(self, name):
        try:
            return importlib.import_module(f"agent_coop.{name}")
        except ImportError:
            return None

    def test_unauthenticated_runtime_is_excluded(self):
        for auth_ok in (False, 1, "yes"):
            with self.subTest(auth_ok=auth_ok):
                classification = self._classification(auth_ok=auth_ok)
                record = self._record(permission_set_id=READONLY_SET, classification=classification)
                self.assertEqual(classification["evidence_tier"], "unauthenticated")
                self.assertIsNone(classification["bound_identity"])
                self.assertFalse(record["dispatch_eligible"])

    def test_missing_or_unknown_metadata_is_excluded(self):
        cases = {
            "missing_executable_digest": {"executable_sha256": None},
            "unknown_account_group": {"account_group_id": "unknown"},
            "missing_raw_receipt": {"raw_output_sha256": ""},
            "short_digest": {"executable_sha256": "sha256:aaa"},
            "uppercase_digest": {"raw_output_sha256": "B" * 64},
        }
        for name, overrides in cases.items():
            with self.subTest(case=name):
                classification = self._classification(**overrides)
                record = self._record(permission_set_id=READONLY_SET, classification=classification)
                self.assertEqual(classification["exclusion_code"], "metadata_or_raw_receipt_missing")
                self.assertIsNone(classification["bound_identity"])
                self.assertFalse(record["dispatch_eligible"])

    def test_handshake_only_stays_observed_catalog(self):
        classification = self._classification()
        record = self._record(permission_set_id=READONLY_SET, classification=classification)
        self.assertEqual(classification["evidence_tier"], "observed_catalog")
        self.assertIn(classification["evidence_tier"], EVIDENCE_TIERS)
        self.assertEqual(classification["exclusion_code"], "handshake_only_not_role_verified")
        self.assertFalse(record["dispatch_eligible"])

    def test_verified_readonly_unlocks_readonly_only(self):
        ro_cls = self._classification(readonly_invocation_rc=0, permission_set_id=READONLY_SET)
        readonly_record = self._record(permission_set_id=READONLY_SET, classification=ro_cls)
        self.assertEqual(ro_cls["evidence_tier"], "verified_readonly_invocation")
        self.assertTrue(readonly_record["dispatch_eligible"])
        with self.assertRaises(ValueError) as caught:
            self._record(permission_set_id=WRITE_SET, classification=ro_cls)
        self.assertEqual(str(caught.exception), "classification_binding_mismatch")
        wr_scoped_ro = self._classification(readonly_invocation_rc=0, permission_set_id=WRITE_SET)
        write_record = self._record(permission_set_id=WRITE_SET, classification=wr_scoped_ro)
        self.assertFalse(write_record["dispatch_eligible"])

    def test_verified_write_keeps_permission_separation(self):
        wr_cls = self._classification(isolated_write_rc=0, permission_set_id=WRITE_SET)
        write_record = self._record(permission_set_id=WRITE_SET, classification=wr_cls)
        self.assertEqual(wr_cls["evidence_tier"], "verified_isolated_write")
        self.assertTrue(write_record["dispatch_eligible"])
        self.assertFalse(wr_cls["dispatch_readonly"])
        with self.assertRaises(ValueError) as caught:
            self._record(permission_set_id=READONLY_SET, classification=wr_cls)
        self.assertEqual(str(caught.exception), "classification_binding_mismatch")
        ro_scoped_wr = self._classification(isolated_write_rc=0, permission_set_id=READONLY_SET)
        readonly_record = self._record(permission_set_id=READONLY_SET, classification=ro_scoped_wr)
        self.assertFalse(readonly_record["dispatch_eligible"])

    def test_false_and_non_int_return_codes_are_rejected(self):
        for rc in (False, True, 0.0, "0"):
            with self.subTest(rc=rc):
                classification = self._classification(readonly_invocation_rc=rc)
                record = self._record(permission_set_id=READONLY_SET, classification=classification)
                self.assertEqual(classification["evidence_tier"], "invalid_return_code")
                self.assertFalse(record["dispatch_eligible"])

    def test_record_binds_expiry_and_consumer_schema(self):
        classification = self._classification(readonly_invocation_rc=0)
        record = self._record(permission_set_id=READONLY_SET, classification=classification)
        self.assertIsInstance(record, dict)
        self.assertEqual(record["expires_at"], 1600)
        self.assertEqual(record["evidence_tier"], "verified_readonly_invocation")
        self.assertIsNone(record["exclusion_code"])
        self.assertIsInstance(record["launch_argv"], tuple)
        for key in RECORD_KEYS:
            self.assertIn(key, record)
        self.assertTrue(record["available"])
        self.assertTrue(record["handshake_passed"])
        self.assertFalse(record["quota_exhausted"])
        self.assertEqual(record["capability_tier"], record["tier"])

    def test_forged_classification_is_rejected(self):
        forged = {
            "evidence_tier": "verified_isolated_write",
            "dispatch_readonly": False,
            "dispatch_write": True,
            "exclusion_code": None,
            "bound_identity": ("c" * 64, "group-two", "d" * 64),
        }
        with self.assertRaises(ValueError) as caught:
            self._record(permission_set_id=WRITE_SET, classification=forged)
        self.assertEqual(str(caught.exception), "classification_binding_mismatch")

    def test_mismatched_identity_is_rejected(self):
        classification = self._classification(readonly_invocation_rc=0)
        with self.assertRaises(ValueError) as caught:
            self._record(
                permission_set_id=READONLY_SET,
                classification=classification,
                account_group_id="group-two",
            )
        self.assertEqual(str(caught.exception), "classification_binding_mismatch")

    def test_invalid_record_inputs_are_rejected(self):
        classification = self._classification(readonly_invocation_rc=0)
        bad_cases = (
            {"ttl_seconds": 0},
            {"ttl_seconds": True},
            {"recorded_at": "1000"},
            {"launch_argv": ()},
            {"launch_argv": ("runtime_alpha", "")},
            {"tier": "tier-e2"},
            {"credit_multiplier": True},
            {"credit_multiplier": -1.0},
            {"executable_sha256": "sha256:aaa"},
        )
        for overrides in bad_cases:
            with self.subTest(overrides=overrides):
                with self.assertRaises(PreflightProbeError):
                    self._record(permission_set_id=READONLY_SET,
                                 classification=classification, **overrides)

    def test_record_is_consumable_by_quorum_replacer(self):
        replacer = self._optional_module("audit_quorum_replacer")
        if replacer is None:
            self.skipTest("quorum replacer module unavailable")
        classification = self._classification(readonly_invocation_rc=0)
        record = self._record(
            permission_set_id=READONLY_SET,
            classification=classification,
            tier="tier_s",
            credit_multiplier=0.5,
        )
        ok, reason = replacer.is_candidate_eligible(
            record, "REVIEW-SPEC", now_ts=record["recorded_at"])
        self.assertTrue(ok, reason)


if __name__ == "__main__":
    unittest.main()
