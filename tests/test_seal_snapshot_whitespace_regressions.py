"""Regression tests for sealed classification, snapshot isolation, and quorum hygiene."""

from __future__ import annotations

import os
import pathlib
import shutil
import tempfile
import threading
import unittest
from unittest import mock

from agent_coop import preflight_probe_builder
from agent_coop.audit_quorum_replacer import select_audit_quorum
from agent_coop.family_quorum_policy import QuorumStateController
from agent_coop.fenced_workspace_commit import (
    FencedEpochCoordinator,
    FencingError,
    fenced_write_file,
    reconcile_write_intents,
)

SCOPE = "readonly_zero_shell_zero_write"
SEATS = ("REVIEW-SPEC", "REVIEW-QUALITY", "SUP")
TXN = "classification_binding_mismatch"
PROFILE_FIELDS = {
    "profile_id": "prof-1", "runtime_id": "rt-1", "runtime_version": "1.0.0",
    "origin_family": "fam-a", "exact_model_id": "m1", "account_group_id": "g1",
    "permission_set_id": SCOPE, "tier": "tier_s", "credit_multiplier": 0.1,
    "executable_sha256": "a" * 64, "raw_output_sha256": "b" * 64,
    "recorded_at": 1000, "ttl_seconds": 600, "launch_argv": ["run"],
}

def make_vote(seat, verdict="PASS", family="fam-a", actor="act-1", session="ses-1", **extra):
    vote = {"seat": seat, "verdict": verdict, "origin_family": family,
            "actor_id": actor, "session_id": session,
            "input_digest": "in-1", "policy_digest": "pol-1"}
    vote.update(extra)
    return vote

def make_candidate(profile_id, family, actor, session):
    return {
        "profile_id": profile_id, "origin_family": family, "actor_id": actor,
        "session_id": session, "tier": "tier_s", "permission_set_id": SCOPE,
        "evidence_tier": "verified_readonly_invocation", "available": True,
        "quota_exhausted": False, "handshake_passed": True, "expires_at": 5000,
        "credit_multiplier": 0.1,
    }

def classify(**overrides):
    payload = {
        "auth_ok": True, "handshake_rc": 0, "readonly_invocation_rc": 0,
        "isolated_write_rc": None, "executable_sha256": "a" * 64,
        "account_group_id": "g1", "raw_output_sha256": "b" * 64,
        "exact_model_id": "m1", "permission_set_id": SCOPE,
    }
    payload.update(overrides)
    return preflight_probe_builder.classify_probe_outcome(**payload)

def build_record(sealed, **fields):
    payload = dict(PROFILE_FIELDS, **fields)
    return preflight_probe_builder.build_verified_profile_record(classification=sealed, **payload)

def record_worker(controller, steps, snapshots, lock):
    for index in range(steps):
        attempt = {
            "origin_family": f"fam-{index}",
            "actor_id": f"act-{index}",
            "session_id": f"ses-{index}",
        }
        snapshot = controller.record_author_attempt(attempt)
        with lock:
            snapshots.append(snapshot)

def vote_worker(controller, steps):
    for index in range(steps):
        seat = SEATS[index % len(SEATS)]
        if index % 2 == 0:
            family, actor, session = f"fam-{index % 10}", f"act-{index % 10}", f"ses-{index % 10}"
        else:
            family, actor, session = f"fam-clean-{index}", f"act-clean-{index}", f"ses-clean-{index}"
        vote = make_vote(seat, "PASS", family, actor, session)
        controller.submit_vote(vote)

def evaluate_worker(controller, steps):
    for _ in range(steps):
        controller.evaluate()

def default_token(_work_ref):
    return ("c1", 1)

class SwapAndCrashHook:
    def __init__(self, target_dir):
        self.target_dir = target_dir
        self.swap_blocked = False

    def __call__(self, _point):
        try:
            os.rename(self.target_dir, str(self.target_dir) + "_swapped")
        except OSError:
            self.swap_blocked = True
        raise RuntimeError("crash_after_replace")

class QuorumRegressionTests(unittest.TestCase):
    def test_sealed_classification_blocks_dict_setitem_forgery_and_missing_scope(self):
        self.assertFalse(hasattr(preflight_probe_builder, "_SEAL_KEY"))
        self.assertFalse(hasattr(preflight_probe_builder, "_decision"))
        sealed = classify()
        with self.assertRaises(TypeError):
            dict.__setitem__(sealed, "dispatch_write", True)
        with self.assertRaises(TypeError):
            sealed["dispatch_write"] = True
        forged = type(sealed)(object(), lambda: dict(sealed))
        stolen = type(sealed)(object.__getattribute__(sealed, "_token"), lambda: dict(sealed))
        for bad in (forged, stolen):
            with self.assertRaisesRegex(ValueError, TXN):
                build_record(bad)
        for scope in ({"exact_model_id": None, "permission_set_id": None},
                      {"permission_set_id": None}):
            with self.assertRaisesRegex(ValueError, TXN):
                build_record(classify(**scope))

    def test_quorum_controller_input_and_return_snapshot_isolation(self):
        prior = [{"finding_id": "f-1", "severity": "blocking", "source_seat": "REVIEW-SPEC"}]
        controller = QuorumStateController("in-1", "pol-1", prior_findings=prior)
        v1 = make_vote("REVIEW-SPEC", "PASS", "fam-a", "act-1", "ses-1", closed_finding_ids=["f-1"])
        v2 = make_vote("REVIEW-QUALITY", "PASS", "fam-b", "act-2", "ses-2")
        v3 = make_vote("SUP", "PASS", "fam-c", "act-3", "ses-3")
        for vote in (v1, v2, v3):
            self.assertEqual(controller.submit_vote(vote), (True, "ok"))
        v1["verdict"] = "HOLD"
        v1["origin_family"] = "tampered"
        v1["closed_finding_ids"].clear()
        first = controller.evaluate()
        first["counted_votes"]["REVIEW-SPEC"]["verdict"] = "HOLD"
        first["counted_votes"]["REVIEW-SPEC"]["closed_finding_ids"].clear()
        second = controller.evaluate()
        spec_vote = second["counted_votes"]["REVIEW-SPEC"]
        self.assertTrue(second["quorum_passed"])
        self.assertEqual(spec_vote["verdict"], "PASS")
        self.assertEqual(spec_vote["closed_finding_ids"], ["f-1"])

    def test_quorum_controller_three_method_race_monotonic_and_consistent(self):
        controller = QuorumStateController("in-1", "pol-1")
        snapshots, lock = [], threading.Lock()
        workers = [
            threading.Thread(target=record_worker, args=(controller, 25, snapshots, lock)),
            threading.Thread(target=vote_worker, args=(controller, 25)),
            threading.Thread(target=evaluate_worker, args=(controller, 25)),
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        self.assertEqual(len(snapshots), 25)
        for prev, curr in zip(snapshots, snapshots[1:]):
            self.assertTrue(prev["families"] <= curr["families"])
            self.assertTrue(prev["actors"] <= curr["actors"])
            self.assertTrue(prev["sessions"] <= curr["sessions"])
        final = controller.evaluate()
        taint = snapshots[-1]
        for seat, vote in final["counted_votes"].items():
            self.assertNotIn(vote.get("origin_family"), taint["families"], seat)
            self.assertNotIn(vote.get("actor_id"), taint["actors"], seat)
            self.assertNotIn(vote.get("session_id"), taint["sessions"], seat)

    def test_audit_quorum_whitespace_actor_and_session_collisions(self):
        candidates = [
            make_candidate("p1", "fam-a", " actor-x ", " sess-1 "),
            make_candidate("p2", "fam-b", "actor-x", "sess-2"),
            make_candidate("p3", "fam-c", "actor-y", "sess-1"),
            make_candidate("p4", "fam-d", "actor-z", "sess-4"),
            make_candidate("p5", "fam-e", "actor-w", "sess-5"),
        ]
        res = select_audit_quorum(candidates, {})
        self.assertEqual([res[s]["profile_id"] for s in SEATS], ["p1", "p4", "p5"])
        self.assertEqual([[res[s]["actor_id"], res[s]["session_id"]] for s in SEATS],
                         [["actor-x", "sess-1"], ["actor-z", "sess-4"], ["actor-w", "sess-5"]])
        existing = {"REVIEW-SPEC": make_vote("REVIEW-SPEC", "PASS", "fam-a", " actor-x ", " sess-1 ")}
        res2 = select_audit_quorum(candidates[1:], {}, existing_counted_votes=existing)
        self.assertEqual([res2["REVIEW-QUALITY"]["profile_id"], res2["SUP"]["profile_id"]], ["p4", "p5"])

    def test_quorum_controller_audit_seats_mutation_and_empty_rejected(self):
        seats = ["REVIEW-SPEC", "SUP"]
        ctrl = QuorumStateController("in-1", "pol-1", audit_seats=seats)
        seats.clear()
        self.assertEqual(ctrl.audit_seats, ("REVIEW-SPEC", "SUP"))
        self.assertIs(ctrl.evaluate()["quorum_passed"], False)
        with self.assertRaises(ValueError):
            QuorumStateController("in-1", "pol-1", audit_seats=[])

    def test_fenced_write_rejects_invalid_or_traversal_intent_id(self):
        bad_ids = ["../escape", "..", ".", " ", " i-1 ", "a/b", "a\\b", "a:b", "", "CON", "NUL", "con.txt", 123]
        with tempfile.TemporaryDirectory() as root:
            jdir = pathlib.Path(root) / "journal"
            jdir.mkdir()
            for intent_id in bad_ids:
                with self.assertRaises(FencingError) as caught:
                    fenced_write_file(root, jdir, intent_id=intent_id, work_ref="w",
                                      claim_id="c1", epoch=1, rel_path="out.txt",
                                      content_bytes=b"payload",
                                      active_token_getter=default_token)
                self.assertEqual(caught.exception.code, "invalid_intent_id")
            self.assertEqual(list(pathlib.Path(root).rglob("*.backup")), [])

    def test_policy_whitespace_padded_identities_taint_and_collide(self):
        auth = QuorumStateController("in-1", "pol-1")
        auth.record_author_attempt({"origin_family": "fam-auth", "actor_id": "actor-1",
                                    "session_id": "sess-1"})
        padded = make_vote("REVIEW-SPEC", "PASS", "fam-clean", " actor-1 ", "sess-clean")
        self.assertEqual(auth.submit_vote(padded), (False, "tainted_author_origin"))
        sib = QuorumStateController("in-1", "pol-1")
        first = make_vote("REVIEW-SPEC", "PASS", "fam-a", " actor-dup ", "sess-a")
        self.assertEqual(sib.submit_vote(first), (True, "ok"))
        clash = make_vote("SUP", "PASS", "fam-b", "actor-dup", "sess-b")
        self.assertEqual(sib.submit_vote(clash), (False, "sibling_family_collision"))
        claims = [{"claim_id": "cl-1", "seat": "REVIEW-SPEC", "occupancy": "held", "origin_family": "fam-c1", "actor_id": " actor-c ", "session_id": "sess-c1"}, {"claim_id": "cl-2", "seat": "SUP", "occupancy": "held", "origin_family": "fam-c2", "actor_id": "actor-c", "session_id": "sess-c2"}]
        reval = QuorumStateController("in-1", "pol-1", initial_claims=claims)
        self.assertEqual(reval.evaluate()["invalidated_claim_ids"], ["cl-1", "cl-2"])

    def test_posix_fail_closed_swap_block_and_reconcile_handle_release(self):
        with tempfile.TemporaryDirectory() as root:
            coord = FencedEpochCoordinator()
            coord.set_initial_token("w", "c1", 1)
            jdir = pathlib.Path(root) / "journal"
            with mock.patch.object(os, "name", "posix"):
                with self.assertRaises(FencingError) as late:
                    coord.write_file(root, jdir, intent_id="i-late", work_ref="w", claim_id="c1", epoch=99, rel_path="../bad", content_bytes=b"x")
                self.assertEqual(late.exception.code, "late_output_rejected")
                with self.assertRaises(FencingError) as badp:
                    coord.write_file(root, jdir, intent_id="i-badp", work_ref="w", claim_id="c1", epoch=1, rel_path="../bad", content_bytes=b"x")
                self.assertEqual(badp.exception.code, "invalid_rel_path")
                with self.assertRaises(FencingError) as caught:
                    coord.write_file(root, jdir, intent_id="i-px", work_ref="w",
                                     claim_id="c1", epoch=1, rel_path="a.txt",
                                     content_bytes=b"x")
                self.assertEqual(caught.exception.code, "unsupported_platform_fencing")
                with self.assertRaises(FencingError) as caught2:
                    reconcile_write_intents(root, jdir, committed_epochs_by_claim={})
                self.assertEqual(caught2.exception.code, "unsupported_platform_fencing")
            if os.name == "nt":
                hook = SwapAndCrashHook(pathlib.Path(root) / "nested")
                with self.assertRaises(RuntimeError):
                    coord.write_file(root, jdir, intent_id="i-w1", work_ref="w",
                                     claim_id="c1", epoch=1, rel_path="nested/sub/out.txt",
                                     content_bytes=b"v1", fault_hook=hook)
                self.assertIs(hook.swap_blocked, True)
                actions = reconcile_write_intents(root, jdir, committed_epochs_by_claim={"c1": 1})
                self.assertEqual(actions[0]["action"], "completed_committed")
                os.rename(pathlib.Path(root) / "nested", pathlib.Path(root) / "nested_renamed")
                shutil.rmtree(pathlib.Path(root) / "nested_renamed")
                self.assertFalse((pathlib.Path(root) / "nested_renamed").exists())

    def test_controller_accepts_replacement_vote_after_late_taint_retirement(self):
        ctrl = QuorumStateController("in-1", "pol-1")
        for seat, fam, act, ses in (
            ("REVIEW-SPEC", "fam-a", "act-a", "ses-a"),
            ("REVIEW-QUALITY", "fam-b", "act-b", "ses-b"),
            ("SUP", "fam-c", "act-c", "ses-c"),
        ):
            ctrl.submit_vote(make_vote(seat, "PASS", fam, act, ses))
        self.assertTrue(ctrl.evaluate()["quorum_passed"])
        ctrl.record_author_attempt(
            {"origin_family": "fam-a", "actor_id": "act-auth", "session_id": "ses-auth"}
        )
        mid = ctrl.evaluate()
        self.assertFalse(mid["quorum_passed"])
        self.assertIn("REVIEW-SPEC", [r["seat"] for r in mid["retired_votes"]])
        rep = make_vote("REVIEW-SPEC", "PASS", "fam-d", "act-d", "ses-d")
        self.assertEqual(ctrl.submit_vote(rep), (True, "ok"))
        after = ctrl.evaluate()
        self.assertTrue(after["quorum_passed"])
        self.assertEqual(after["counted_votes"]["REVIEW-SPEC"]["origin_family"], "fam-d")
        self.assertEqual(len(after["retired_votes"]), 1)
