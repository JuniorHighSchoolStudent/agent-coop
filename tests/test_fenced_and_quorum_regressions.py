"""Regression tests for fenced commit and quorum fencing rules."""

import hashlib
import json
import os
import pathlib
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from agent_coop import preflight_probe_builder as ppb_mod
from agent_coop.audit_quorum_replacer import QuorumHoldError, allocate_relay_epoch, select_audit_quorum
from agent_coop.family_quorum_policy import QuorumStateController, revalidate_quorum_state
from agent_coop.fenced_workspace_commit import FencedEpochCoordinator, FencingError, _wt_key, reconcile_write_intents
from agent_coop.preflight_probe_builder import build_verified_profile_record, classify_probe_outcome

try:
    from agent_coop import reconciliation
    from agent_coop.store_begin import _writer_allows
except ImportError:
    reconciliation = None
    _writer_allows = None

DIGEST_A = "a" * 64
DIGEST_B = "b" * 64
GROUP = "group-alpha"
INPUT_DIGEST = "input-1"
POLICY_DIGEST = "policy-1"


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _record(intent_id, rel_path, pre, target):
    return {"intent_id": intent_id, "claim_id": "c1", "epoch": 1, "rel_path": rel_path,
            "pre_sha256": None if pre is None else _sha(pre),
            "target_sha256": _sha(target), "backup_file": intent_id + ".backup",
            "status": "prepared"}


def _reconcile_action(pre, target_text, written, committed):
    with tempfile.TemporaryDirectory() as root:
        jdir = pathlib.Path(root) / "journal"
        jdir.mkdir()
        (pathlib.Path(root) / "out.txt").write_bytes(written)
        records = {"i1": dict(_record("i1", "out.txt", pre, target_text), worktree_key=_wt_key(root))}
        (jdir / "intents.json").write_text(json.dumps(records), encoding="utf-8")
        action = reconcile_write_intents(root, jdir, committed_epochs_by_claim=committed)[0]
        return action["action"]


class _GateHook:
    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()

    def __call__(self, _point):
        self.entered.set()
        self.release.wait(5)


class _CrashHook:
    def __call__(self, _point):
        raise RuntimeError("crash_after_replace")


def _run_write(coord, root, jdir, hook, out):
    try:
        out["result"] = coord.write_file(
            root, jdir, intent_id="i1", work_ref="w", claim_id="c1", epoch=1,
            rel_path="out.txt", content_bytes=b"payload", fault_hook=hook)
    except BaseException as exc:  # noqa: BLE001
        out["error"] = exc


def _run_advance(coord, out):
    try:
        out["advance"] = coord.advance_epoch("w", "c2", qualified_stop_proven=True)
    except BaseException as exc:  # noqa: BLE001
        out["advance_error"] = exc


def _classification(model="model-one", permission="readonly_zero_shell_zero_write"):
    return classify_probe_outcome(
        auth_ok=True, handshake_rc=0, readonly_invocation_rc=0, isolated_write_rc=None,
        executable_sha256=DIGEST_A, account_group_id=GROUP, raw_output_sha256=DIGEST_B,
        exact_model_id=model, permission_set_id=permission)


def _profile_fields(model="model-one", permission="readonly_zero_shell_zero_write"):
    return {
        "profile_id": "profile-1", "runtime_id": "runtime-1", "runtime_version": "1.0",
        "origin_family": "family-a", "exact_model_id": model, "account_group_id": GROUP,
        "permission_set_id": permission, "tier": "tier_s",
        "executable_sha256": DIGEST_A, "raw_output_sha256": DIGEST_B,
        "credit_multiplier": 0.5, "recorded_at": 100, "ttl_seconds": 60,
        "launch_argv": ["run"]}


def _vote(seat, family, actor, session):
    return {"seat": seat, "verdict": "PASS", "origin_family": family, "actor_id": actor,
            "session_id": session, "input_digest": INPUT_DIGEST, "policy_digest": POLICY_DIGEST}


def _candidate(profile, family, actor, session):
    return {"profile_id": profile, "origin_family": family, "actor_id": actor,
            "session_id": session, "tier": "tier_s",
            "permission_set_id": "readonly_zero_shell_zero_write",
            "evidence_tier": "verified_readonly_invocation", "available": True,
            "quota_exhausted": False, "handshake_passed": True,
            "expires_at": 5000, "credit_multiplier": 0.1}


class FencedCoordinatorTest(unittest.TestCase):
    def test_late_output_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            coord = FencedEpochCoordinator()
            coord.set_initial_token("w", "c1", 1)
            coord.advance_epoch("w", "c2", qualified_stop_proven=True)
            with self.assertRaises(FencingError) as caught:
                coord.write_file(root, pathlib.Path(root) / "journal", intent_id="i1",
                                 work_ref="w", claim_id="c1", epoch=1,
                                 rel_path="out.txt", content_bytes=b"late")
            self.assertEqual(caught.exception.code, "late_output_rejected")
            with self.assertRaises(FencingError) as unproven:
                coord.advance_epoch("w", "c3", qualified_stop_proven=False)
            self.assertEqual(unproven.exception.code, "stop_unproven")

    @unittest.skipUnless(os.name == "nt", "Windows NTFS handle fencing")
    def test_writer_blocks_advance_epoch(self):
        with tempfile.TemporaryDirectory() as root:
            jdir = pathlib.Path(root) / "journal"
            coord = FencedEpochCoordinator()
            coord.set_initial_token("w", "c1", 1)
            hook, out = _GateHook(), {}
            writer = threading.Thread(target=_run_write, args=(coord, root, jdir, hook, out))
            writer.start()
            self.assertTrue(hook.entered.wait(5))
            advancer = threading.Thread(target=_run_advance, args=(coord, out))
            advancer.start()
            time.sleep(0.1)
            self.assertNotIn("advance", out)
            hook.release.set()
            writer.join(5)
            advancer.join(5)
            self.assertEqual(out["advance"], 2)
            self.assertEqual(out["result"]["epoch"], 1)

    @unittest.skipUnless(os.name == "nt", "Windows NTFS handle fencing")
    def test_reconcile_completed_committed(self):
        with tempfile.TemporaryDirectory() as root:
            jdir = pathlib.Path(root) / "journal"
            coord = FencedEpochCoordinator()
            coord.set_initial_token("w", "c1", 1)
            with self.assertRaises(RuntimeError):
                coord.write_file(root, jdir, intent_id="i1", work_ref="w", claim_id="c1",
                                 epoch=1, rel_path="out.txt", content_bytes=b"done",
                                 fault_hook=_CrashHook())
            actions = reconcile_write_intents(root, jdir, committed_epochs_by_claim={"c1": 1})
            self.assertEqual(actions[0]["action"], "completed_committed")

    @unittest.skipUnless(os.name == "nt", "Windows NTFS handle fencing")
    def test_reconcile_rolled_back_unconfirmed(self):
        self.assertEqual(_reconcile_action(None, "new", b"new", {}), "rolled_back_unconfirmed")

    @unittest.skipUnless(os.name == "nt", "Windows NTFS handle fencing")
    def test_reconcile_not_replaced_aborted(self):
        self.assertEqual(_reconcile_action("orig", "new", b"orig", {}), "not_replaced_aborted")

    @unittest.skipUnless(os.name == "nt", "Windows NTFS handle fencing")
    def test_reconcile_conflict_unknown_target_state(self):
        with self.assertRaises(FencingError) as caught:
            _reconcile_action("orig", "new", b"other", {})
        self.assertEqual(caught.exception.code, "reconcile_conflict_unknown_target_state")

    @unittest.skipUnless(os.name == "nt", "Windows NTFS handle fencing")
    def test_pinned_directory_handles_release_for_rename_and_delete(self):
        with tempfile.TemporaryDirectory() as root:
            jdir = pathlib.Path(root) / "journal"
            coord = FencedEpochCoordinator()
            coord.set_initial_token("w", "c1", 1)
            coord.write_file(root, jdir, intent_id="i1", work_ref="w", claim_id="c1",
                             epoch=1, rel_path="nested/sub/out.txt", content_bytes=b"one")
            coord.advance_epoch("w", "c2", qualified_stop_proven=True)
            coord.write_file(root, jdir, intent_id="i2", work_ref="w", claim_id="c2",
                             epoch=2, rel_path="nested/sub/out.txt", content_bytes=b"two")
            reconcile_write_intents(root, jdir, committed_epochs_by_claim={"c2": 2})
            (pathlib.Path(root) / "nested").rename(pathlib.Path(root) / "nested_renamed")
            shutil.rmtree(pathlib.Path(root) / "nested_renamed")
            self.assertFalse((pathlib.Path(root) / "nested_renamed").exists())


class SealedClassificationTest(unittest.TestCase):
    def test_forged_or_scope_mismatch_rejected(self):
        sealed = _classification()
        with self.assertRaises(ValueError) as caught:
            build_verified_profile_record(classification=dict(sealed), **_profile_fields())
        self.assertEqual(str(caught.exception), "classification_binding_mismatch")
        for field, value in (("exact_model_id", "model-two"),
                             ("permission_set_id", "verified_isolated_worktree_write")):
            fields = _profile_fields()
            fields[field] = value
            with self.assertRaises(ValueError) as caught:
                build_verified_profile_record(classification=sealed, **fields)
            self.assertEqual(str(caught.exception), "classification_binding_mismatch")

    def test_tamper_forgery_and_missing_scope_rejected(self):
        self.assertFalse(hasattr(ppb_mod, "_SEAL_KEY"))
        self.assertFalse(hasattr(ppb_mod, "_decision"))
        sealed = _classification()
        with self.assertRaises(TypeError):
            dict.__setitem__(sealed, "dispatch_write", True)
        with self.assertRaises(TypeError):
            sealed["dispatch_write"] = True
        forged = type(sealed)(object(), lambda: dict(sealed))
        stolen = type(sealed)(object.__getattribute__(sealed, "_token"), lambda: dict(sealed))
        for bad in (forged, stolen):
            with self.assertRaises(ValueError) as caught:
                build_verified_profile_record(classification=bad, **_profile_fields())
            self.assertEqual(str(caught.exception), "classification_binding_mismatch")
        for model, permission in ((None, None), ("model-one", None)):
            fields = _profile_fields()
            with self.assertRaises(ValueError) as caught:
                build_verified_profile_record(classification=_classification(model, permission), **fields)
            self.assertEqual(str(caught.exception), "classification_binding_mismatch")


class QuorumRegressionTest(unittest.TestCase):
    def test_controller_lock_serializes_vote_and_attempt(self):
        controller = QuorumStateController(INPUT_DIGEST, POLICY_DIGEST)
        controller.lock.acquire()
        attempt = {"origin_family": "f9", "actor_id": "a9", "session_id": "s9"}
        vote = _vote("REVIEW-SPEC", "f1", "a1", "s1")
        voters = threading.Thread(target=controller.submit_vote, args=(vote,))
        author = threading.Thread(target=controller.record_author_attempt, args=(attempt,))
        voters.start()
        author.start()
        time.sleep(0.1)
        self.assertTrue(voters.is_alive())
        self.assertTrue(author.is_alive())
        controller.lock.release()
        voters.join(5)
        author.join(5)
        self.assertEqual(len(controller._votes), 1)

    def test_open_finding_closed_only_by_source_seat(self):
        votes = [_vote("REVIEW-SPEC", "f1", "a1", "s1"),
                 _vote("REVIEW-QUALITY", "f2", "a2", "s2"),
                 _vote("SUP", "f3", "a3", "s3")]
        votes[1]["closed_finding_ids"] = ["find-1"]
        finding = {"finding_id": "find-1", "severity": "blocking", "source_seat": "REVIEW-SPEC"}
        state = revalidate_quorum_state(votes, [], {}, INPUT_DIGEST, POLICY_DIGEST, [finding])
        self.assertEqual(len(state["open_blocking_findings"]), 1)
        votes[0]["closed_finding_ids"] = ["find-1"]
        state = revalidate_quorum_state(votes, [], {}, INPUT_DIGEST, POLICY_DIGEST, [finding])
        self.assertEqual(state["open_blocking_findings"], [])
        self.assertTrue(state["quorum_passed"])

    def test_allocate_relay_epoch_requires_stop_proof(self):
        with self.assertRaises(QuorumHoldError) as caught:
            allocate_relay_epoch([1, 2], qualified_stop_proven=False)
        self.assertEqual(caught.exception.code, "unknown_writer_stop_unproven")

    def test_audit_quorum_rejects_same_actor_other_family(self):
        candidates = [_candidate("p1", "fam-a", "actor-x", "sess-1"),
                      _candidate("p2", "fam-b", "actor-x", "sess-2"),
                      _candidate("p3", "fam-c", "actor-y", "sess-3"),
                      _candidate("p4", "fam-d", "actor-z", "sess-4")]
        selected = select_audit_quorum(candidates, {})
        profiles = [record["profile_id"] for record in selected.values()]
        self.assertEqual(len(selected), 3)
        self.assertNotIn("p2", profiles)
        self.assertEqual(selected["REVIEW-QUALITY"]["profile_id"], "p3")


@unittest.skipIf(reconciliation is None or _writer_allows is None, "store_begin and reconciliation deferred to legacy runtime stack")
class StoreBeginWriterTest(unittest.TestCase):
    def test_writer_allows_missing_not_held_or_sole_claim(self):
        claim = {"claim_id": "c1", "work_ref": "w1", "occupancy": "held",
                 "start_intent": "not_started"}
        with mock.patch.object(reconciliation, "_registry", return_value=None):
            self.assertFalse(_writer_allows({}, {"claim_id": "c1"}, "w1"))
        with mock.patch.object(reconciliation, "_registry", return_value=([], [])):
            self.assertFalse(_writer_allows({}, {"claim_id": "c1"}, "w1"))
        released = dict(claim, occupancy="released")
        with mock.patch.object(reconciliation, "_registry", return_value=([released], [])):
            self.assertFalse(_writer_allows({}, {"claim_id": "c1"}, "w1"))
        with mock.patch.object(reconciliation, "_registry", return_value=([claim], [])):
            self.assertTrue(_writer_allows({}, {"claim_id": "c1"}, "w1"))
