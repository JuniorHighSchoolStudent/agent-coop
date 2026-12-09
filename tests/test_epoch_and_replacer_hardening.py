"""Hardening tests for epoch fencing and replacer eligibility."""

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent_coop.audit_quorum_replacer as replacer
import agent_coop.epoch_authority_registry as epoch_reg
import agent_coop.fenced_workspace_commit as fencing
from agent_coop.fenced_workspace_commit import FencedEpochCoordinator


def _boom(*_args):
    raise RuntimeError("crash")


def _intent(intent_id, claim_id, epoch, rel_path, backup_file, status="prepared",
            worktree_key=None):
    return {
        "intent_id": intent_id,
        "claim_id": claim_id,
        "epoch": epoch,
        "rel_path": rel_path,
        "pre_sha256": hashlib.sha256(b"old").hexdigest(),
        "target_sha256": hashlib.sha256(b"same").hexdigest(),
        "backup_file": backup_file,
        "status": status,
        "worktree_key": worktree_key,
    }


class TestEpochAndReplacerHardening(unittest.TestCase):

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_boolean_epoch_rejected_in_fencing_and_reconcile(self):
        with self.assertRaises(fencing.FencingError) as ctx:
            fencing.FencedEpochCoordinator().set_initial_token("w", "c1", True)
        self.assertEqual(ctx.exception.code, "invalid_epoch")
        with tempfile.TemporaryDirectory() as root:
            journal = Path(root) / "journal"
            journal.mkdir()
            target = Path(root) / "out.txt"
            target.write_bytes(b"x")
            target_sha = hashlib.sha256(b"x").hexdigest()
            record = {
                "i1": {
                    "intent_id": "i1",
                    "claim_id": "c1",
                    "epoch": 1,
                    "rel_path": "out.txt",
                    "pre_sha256": None,
                    "target_sha256": target_sha,
                    "backup_file": "i1.backup",
                    "status": "prepared",
                }
            }
            record["i1"]["worktree_key"] = fencing._wt_key(root)
            (journal / "intents.json").write_text(json.dumps(record), encoding="utf-8")
            actions = fencing.reconcile_write_intents(
                root, journal, committed_epochs_by_claim={"c1": True}
            )
        self.assertEqual(actions[0]["action"], "rolled_back_unconfirmed")

    def test_write_temp_closes_fd_when_fdopen_fails(self):
        with tempfile.TemporaryDirectory() as root:
            with mock.patch.object(os, "fdopen", side_effect=OSError("fdopen_fail")):
                with mock.patch.object(os, "close", wraps=os.close) as close_mock:
                    with self.assertRaises(OSError):
                        fencing._write_temp(Path(root) / "a.txt", b"abc")
                    with self.assertRaises(OSError):
                        epoch_reg.write_temp_atomic(Path(root) / "b.txt", b"abc")
            self.assertEqual(list(Path(root).iterdir()), [])
        self.assertEqual(close_mock.call_count, 2)

    def test_replacer_rejects_nan_credit_and_whitespace_denylist(self):
        cand = {
            "profile_id": "prof-1",
            "origin_family": "fam_a",
            "tier": "tier_s",
            "permission_set_id": "readonly_zero_shell_zero_write",
            "evidence_tier": "verified_readonly_invocation",
            "available": True,
            "quota_exhausted": False,
            "handshake_passed": True,
            "expires_at": 5000,
            "credit_multiplier": 0.2,
        }
        self.assertEqual(
            replacer.is_candidate_eligible(
                dict(cand, credit_multiplier=float("nan")), "REVIEW-SPEC"
            ),
            (False, "cost_ceiling_exceeded"),
        )
        self.assertEqual(
            replacer.is_candidate_eligible(
                cand, "REVIEW-SPEC", max_credit_multiplier=float("nan")
            ),
            (False, "cost_ceiling_exceeded"),
        )
        self.assertEqual(
            replacer.is_candidate_eligible(
                cand, "REVIEW-SPEC", denylisted_profiles={"  prof-1  "}
            ),
            (False, "denylisted"),
        )

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_target_overlapping_journal_and_junction_journal_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            jdir = Path(root) / "journal"
            coord = FencedEpochCoordinator()
            coord.set_initial_token("w", "c1", 1)
            coord.write_file(
                root, jdir, intent_id="i1", work_ref="w", claim_id="c1",
                epoch=1, rel_path="safe.txt", content_bytes=b"ok",
            )
            for bad in ("journal/intents.json", "JOURNAL/sub.txt"):
                with self.assertRaises(fencing.FencingError) as ctx1:
                    coord.write_file(
                        root, jdir, intent_id="i2", work_ref="w", claim_id="c1",
                        epoch=1, rel_path=bad, content_bytes=b"clobber",
                    )
                self.assertEqual(ctx1.exception.code, "target_overlaps_journal")
            json.loads((jdir / "intents.json").read_text(encoding="utf-8"))
            self.assertEqual((Path(root) / "safe.txt").read_bytes(), b"ok")
            with tempfile.TemporaryDirectory() as real_dir:
                junc_journal = Path(root) / "junc_journal"
                subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(junc_journal), str(real_dir)],
                    check=True, capture_output=True,
                )
                with self.assertRaises(fencing.FencingError) as ctx2:
                    coord.write_file(
                        root, junc_journal, intent_id="i3", work_ref="w",
                        claim_id="c1", epoch=1, rel_path="other.txt",
                        content_bytes=b"x",
                    )
                self.assertEqual(ctx2.exception.code, "reparse_or_symlink_detected")

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_reconcile_journal_disappearance_and_junction_swap_fail_closed(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(
                fencing.reconcile_write_intents(
                    root, Path(root) / "absent_journal", committed_epochs_by_claim={}
                ),
                [],
            )
            with self.assertRaises(fencing.FencingError) as ctx_anc:
                fencing.reconcile_write_intents(
                    root, Path(root) / "missing_parent" / "journal",
                    committed_epochs_by_claim={},
                )
            self.assertEqual(ctx_anc.exception.code, "directory_disappeared_during_pin")
            jdir = Path(root) / "journal"
            jdir.mkdir()
            with tempfile.TemporaryDirectory() as real_dir:
                (Path(real_dir) / "intents.json").write_text("{}", encoding="utf-8")

                def swap():
                    jdir.rmdir()
                    subprocess.run(
                        ["cmd", "/c", "mklink", "/J", str(jdir), str(real_dir)],
                        check=True, capture_output=True,
                    )

                with self.assertRaises(fencing.FencingError) as ctx:
                    fencing.reconcile_write_intents(
                        root, jdir, committed_epochs_by_claim={},
                        _before_leaf_pin_hook=swap,
                    )
                self.assertEqual(ctx.exception.code, "reparse_or_symlink_detected")
            jdir2 = Path(root) / "journal2"
            jdir2.mkdir()
            with self.assertRaises(fencing.FencingError) as ctx2:
                fencing.reconcile_write_intents(
                    root, jdir2, committed_epochs_by_claim={},
                    _before_leaf_pin_hook=lambda: jdir2.rmdir(),
                )
            self.assertEqual(ctx2.exception.code, "directory_disappeared_during_pin")

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_case_aliased_prepared_conflict_and_reconcile_supersede(self):
        with tempfile.TemporaryDirectory() as root:
            coord = FencedEpochCoordinator()
            coord.set_initial_token("w", "c1", 1)
            jdir = Path(root) / "journal"
            jdir.mkdir()
            with self.assertRaises(fencing.FencingError) as ctx:
                coord.write_file(
                    root, jdir, intent_id="i_short", work_ref="w", claim_id="c1",
                    epoch=1, rel_path="PROGRA~1/out.txt", content_bytes=b"same",
                )
            self.assertEqual(ctx.exception.code, "invalid_rel_path")
            (Path(root) / "out.txt").write_bytes(b"same")
            (jdir / "i1.backup").write_bytes(b"old")
            wk = fencing._wt_key(root)
            rec = {
                "i1": _intent("i1", "c1", 1, "out.txt", "i1.backup", worktree_key=wk)
            }
            (jdir / "intents.json").write_text(json.dumps(rec), encoding="utf-8")
            with self.assertRaises(fencing.FencingError) as ctx2:
                coord.write_file(
                    root, jdir, intent_id="i_clash", work_ref="w", claim_id="c1",
                    epoch=1, rel_path="OUT.TXT", content_bytes=b"same",
                )
            self.assertEqual(ctx2.exception.code, "conflicting_prepared_intent")
            rec["i2"] = _intent("i2", "c2", 2, "OUT.TXT", "i2.backup", "committed", wk)
            (jdir / "intents.json").write_text(json.dumps(rec), encoding="utf-8")
            actions = fencing.reconcile_write_intents(
                root, jdir, committed_epochs_by_claim={"c2": 2}
            )
            self.assertEqual(actions[0]["action"], "superseded_left_newer_intact")
            self.assertEqual((Path(root) / "out.txt").read_bytes(), b"same")

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_shared_journal_multi_worktree_recovery_isolates_matching_rel_paths(self):
        with tempfile.TemporaryDirectory() as root:
            wt1 = Path(root) / "wt1"
            wt1.mkdir()
            wt2 = Path(root) / "wt2"
            wt2.mkdir()
            jdir = Path(root) / "shared_journal"
            (wt1 / "out.txt").write_bytes(b"wt1-orig")
            coord = FencedEpochCoordinator()
            coord.set_initial_token("w1", "c1", 1)
            with self.assertRaises(RuntimeError):
                coord.write_file(wt1, jdir, intent_id=None, work_ref="w1", claim_id="c1",
                                 epoch=1, rel_path="out.txt",
                                 content_bytes=b"wt1-unconfirmed", fault_hook=_boom)
            coord.set_initial_token("w2", "c2", 2)
            coord.write_file(wt2, jdir, intent_id=None, work_ref="w2", claim_id="c2",
                             epoch=2, rel_path="out.txt",
                             content_bytes=b"wt1-unconfirmed")
            with self.assertRaises(RuntimeError):
                coord.write_file(wt2, jdir, intent_id=None, work_ref="w2", claim_id="c2",
                                 epoch=2, rel_path="other.txt",
                                 content_bytes=b"wt2-prep", fault_hook=_boom)
            act1 = fencing.reconcile_write_intents(wt1, jdir, committed_epochs_by_claim={"c2": 2})
            self.assertEqual([a["action"] for a in act1], ["rolled_back_unconfirmed"])
            self.assertEqual((wt1 / "out.txt").read_bytes(), b"wt1-orig")
            self.assertFalse((wt1 / "other.txt").exists())
            act2 = fencing.reconcile_write_intents(wt2, jdir, committed_epochs_by_claim={"c2": 2})
            self.assertEqual([a["action"] for a in act2], ["completed_committed"])
            self.assertEqual((wt2 / "other.txt").read_bytes(), b"wt2-prep")
            self.assertEqual((wt2 / "out.txt").read_bytes(), b"wt1-unconfirmed")


if __name__ == "__main__":
    unittest.main()
