"""Recovery tests for legacy claim collisions and cross-ref journal_seq supersession."""
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

import agent_coop.fenced_workspace_commit as fencing
from agent_coop.fenced_workspace_commit import FencedEpochCoordinator


def _boom(*_args, **_kwargs):
    raise RuntimeError("injected write fault")


def _legacy_prepared(intent_id: str, wt_key: str, rel_path: str, payload: bytes) -> dict:
    return {
        "intent_id": intent_id,
        "claim_id": "claim-1",
        "epoch": 1,
        "worktree_key": wt_key,
        "rel_path": rel_path,
        "pre_sha256": hashlib.sha256(b"old").hexdigest(),
        "target_sha256": hashlib.sha256(payload).hexdigest(),
        "backup_file": f"{intent_id}.backup",
        "status": "prepared",
    }


class IntentJournalRecoveryTest(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_legacy_colliding_claims_without_work_ref_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wt1, wt2, jdir = base / "wt1", base / "wt2", base / "jdir"
            for d in (wt1, wt2, jdir):
                d.mkdir()
            (wt1 / "a.txt").write_bytes(b"new-a")
            (wt2 / "b.txt").write_bytes(b"new-b")
            (jdir / "i1.backup").write_bytes(b"old")
            (jdir / "i2.backup").write_bytes(b"old")
            intents = {
                "i1": _legacy_prepared("i1", fencing._wt_key(wt1), "a.txt", b"new-a"),
                "i2": _legacy_prepared("i2", fencing._wt_key(wt2), "b.txt", b"new-b"),
            }
            (jdir / "intents.json").write_text(json.dumps(intents), encoding="utf-8")
            orig_intents = (jdir / "intents.json").read_bytes()
            maps = [
                {},
                {("stage_a", "claim-1"): 1},
                {"stage_a": {"claim-1": 1}},
                {"claim-1": 1},
            ]
            for cmap in maps:
                for wt in (wt1, wt2):
                    with self.assertRaises(fencing.FencingError) as exc:
                        fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim=cmap)
                    self.assertEqual(exc.exception.code, "ambiguous_claim_authority")
            self.assertEqual((wt1 / "a.txt").read_bytes(), b"new-a")
            self.assertEqual((wt2 / "b.txt").read_bytes(), b"new-b")
            self.assertEqual((jdir / "intents.json").read_bytes(), orig_intents)

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_cross_ref_higher_epoch_prepared_superseded_by_lower_epoch_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wt, jdir = base / "wt", base / "jdir"
            for d in (wt, jdir):
                d.mkdir()
            ca = FencedEpochCoordinator(journal_dir=jdir)
            ca.set_initial_token("ref_hi", "c_hi", 5)
            with self.assertRaises(RuntimeError):
                ca.write_file(wt, jdir, intent_id="i-hi", work_ref="ref_hi", claim_id="c_hi",
                              epoch=5, rel_path="shared.txt", content_bytes=b"prep-e5", fault_hook=_boom)
            ca.revoke_token("ref_hi", qualified_stop_proven=True)
            data = json.loads((jdir / "intents.json").read_text(encoding="utf-8"))
            data["i-hi"]["status"] = "aborted"
            (jdir / "intents.json").write_text(json.dumps(data), encoding="utf-8")
            cb = FencedEpochCoordinator(journal_dir=jdir)
            cb.set_initial_token("ref_lo", "c_lo", 1)
            cb.write_file(wt, jdir, intent_id="i-lo", work_ref="ref_lo", claim_id="c_lo",
                          epoch=1, rel_path="shared.txt", content_bytes=b"commit-e1")
            cb.revoke_token("ref_lo", qualified_stop_proven=True)
            data = json.loads((jdir / "intents.json").read_text(encoding="utf-8"))
            data["i-hi"]["status"] = "prepared"
            (jdir / "intents.json").write_text(json.dumps(data), encoding="utf-8")
            actions = fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
            self.assertEqual([a["action"] for a in actions], ["superseded_left_newer_intact"])
            self.assertEqual((wt / "shared.txt").read_bytes(), b"commit-e1")

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_cross_ref_older_higher_epoch_commit_does_not_supersede_later_lower_epoch_prepared(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wt, jdir = base / "wt", base / "jdir"
            for d in (wt, jdir):
                d.mkdir()
            for ref, cid, ep, data in (("ref_old_hi", "co", 5, b"old-e5"), ("ref_mid", "cm", 1, b"mid")):
                c = FencedEpochCoordinator(journal_dir=jdir)
                c.set_initial_token(ref, cid, ep)
                c.write_file(wt, jdir, intent_id=None, work_ref=ref, claim_id=cid, epoch=ep, rel_path="inv.txt", content_bytes=data)
                c.revoke_token(ref, qualified_stop_proven=True)
            c_new = FencedEpochCoordinator(journal_dir=jdir)
            c_new.set_initial_token("ref_new_lo", "cn", 1)
            with self.assertRaises(RuntimeError):
                c_new.write_file(wt, jdir, intent_id=None, work_ref="ref_new_lo", claim_id="cn",
                                 epoch=1, rel_path="inv.txt", content_bytes=b"new-e1", fault_hook=_boom)
            (wt / "inv.txt").write_bytes(b"old-e5")
            with self.assertRaises(fencing.FencingError) as cm:
                fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
            self.assertEqual(cm.exception.code, "reconcile_conflict_unknown_target_state")

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_whitespace_distinct_work_refs_not_aliased_in_scoped_or_flat_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wt, jdir = base / "wt", base / "jdir"
            for d in (wt, jdir):
                d.mkdir()
            c1 = FencedEpochCoordinator(journal_dir=jdir)
            c1.set_initial_token("r", "same", 1)
            with self.assertRaises(RuntimeError):
                c1.write_file(wt, jdir, intent_id="i-r", work_ref="r", claim_id="same",
                              epoch=1, rel_path="r.txt", content_bytes=b"from-r", fault_hook=_boom)
            c2 = FencedEpochCoordinator(journal_dir=jdir)
            c2.set_initial_token(" r ", "same", 1)
            with self.assertRaises(RuntimeError):
                c2.write_file(wt, jdir, intent_id="i-pad", work_ref=" r ", claim_id="same",
                              epoch=1, rel_path="padded.txt", content_bytes=b"from-pad", fault_hook=_boom)
            (jdir / "epochs.json").unlink()
            with self.assertRaises(fencing.FencingError) as exc:
                fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={"same": 1})
            self.assertEqual(exc.exception.code, "ambiguous_claim_authority")
            data = json.loads((jdir / "intents.json").read_text(encoding="utf-8"))
            self.assertEqual(data["i-r"]["status"], "prepared")
            self.assertEqual(data["i-pad"]["status"], "prepared")
            actions = {
                a["intent_id"]: a["action"]
                for a in fencing.reconcile_write_intents(
                    wt, jdir, committed_epochs_by_claim={("r", "same"): 1})
            }
            self.assertEqual(actions, {"i-r": "completed_committed", "i-pad": "rolled_back_unconfirmed"})
            self.assertEqual((wt / "r.txt").read_bytes(), b"from-r")
            self.assertFalse((wt / "padded.txt").exists())

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_whitespace_only_work_ref_preserved_in_scoped_commit_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wt, jdir = base / "wt", base / "jdir"
            wt.mkdir()
            jdir.mkdir()
            with self.assertRaises(fencing.FencingError) as bad:
                FencedEpochCoordinator(journal_dir=jdir).set_initial_token("", "c", 1)
            self.assertEqual(bad.exception.code, "invalid_work_ref")
            c = FencedEpochCoordinator(journal_dir=jdir)
            c.set_initial_token(" ", "c", 1)
            with self.assertRaises(RuntimeError):
                c.write_file(wt, jdir, intent_id="i-ws", work_ref=" ", claim_id="c",
                             epoch=1, rel_path="ws.txt", content_bytes=b"ws-ok", fault_hook=_boom)
            actions = fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={(" ", "c"): 1})
            self.assertEqual([a["action"] for a in actions], ["completed_committed"])
            self.assertEqual((wt / "ws.txt").read_bytes(), b"ws-ok")

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_multi_intent_recovery_preflights_all_before_mutating_and_retries_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wt, jdir = base / "wt", base / "jdir"
            wt.mkdir()
            jdir.mkdir()
            (wt / "first.txt").write_bytes(b"orig-1")
            (wt / "second.txt").write_bytes(b"orig-2")
            c = FencedEpochCoordinator(journal_dir=jdir)
            c.set_initial_token("w", "c1", 1)
            with self.assertRaises(RuntimeError):
                c.write_file(wt, jdir, intent_id="i-1", work_ref="w", claim_id="c1",
                             epoch=1, rel_path="first.txt", content_bytes=b"new-1", fault_hook=_boom)
            with self.assertRaises(RuntimeError):
                c.write_file(wt, jdir, intent_id="i-2", work_ref="w", claim_id="c1",
                             epoch=1, rel_path="second.txt", content_bytes=b"new-2", fault_hook=_boom)
            orig_journal = (jdir / "intents.json").read_bytes()
            (jdir / "i-2.backup").write_bytes(b"corrupt")
            with self.assertRaises(fencing.FencingError) as cm:
                fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
            self.assertEqual(cm.exception.code, "corrupt_backup")
            self.assertEqual((wt / "first.txt").read_bytes(), b"new-1")
            self.assertEqual((jdir / "intents.json").read_bytes(), orig_journal)
            (jdir / "i-2.backup").write_bytes(b"orig-2")
            (wt / "second.txt").write_bytes(b"unknown")
            with self.assertRaises(fencing.FencingError) as cm:
                fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
            self.assertEqual(cm.exception.code, "reconcile_conflict_unknown_target_state")
            self.assertEqual((wt / "first.txt").read_bytes(), b"new-1")
            self.assertEqual((jdir / "intents.json").read_bytes(), orig_journal)
            (wt / "second.txt").write_bytes(b"new-2")
            actions = fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
            self.assertEqual([a["action"] for a in actions], ["rolled_back_unconfirmed", "rolled_back_unconfirmed"])
            self.assertEqual((wt / "first.txt").read_bytes(), b"orig-1")
            self.assertEqual((wt / "second.txt").read_bytes(), b"orig-2")

    def _assert_corrupt_no_mutation(self, wt, jdir, payload):
        (jdir / "intents.json").write_text(json.dumps(payload), encoding="utf-8")
        raw = (jdir / "intents.json").read_bytes()
        with self.assertRaises(fencing.FencingError) as cm:
            fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual(cm.exception.code, "corrupt_intent_journal")
        self.assertEqual((wt / "first.txt").read_bytes(), b"new-1")
        self.assertEqual((wt / "second.txt").read_bytes(), b"new-2")
        self.assertEqual((jdir / "intents.json").read_bytes(), raw)

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_malformed_pending_missing_epoch_or_claim_id_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            wt, jdir = Path(tmp) / "wt", Path(tmp) / "jdir"
            for d in (wt, jdir):
                d.mkdir()
            (wt / "first.txt").write_bytes(b"new-1")
            (wt / "second.txt").write_bytes(b"new-2")
            (jdir / "i1.backup").write_bytes(b"old")
            (jdir / "i2.backup").write_bytes(b"old")
            wk = fencing._wt_key(wt)
            r1 = dict(_legacy_prepared("i1", wk, "first.txt", b"new-1"), work_ref="w", journal_seq=1)
            r2 = dict(_legacy_prepared("i2", wk, "second.txt", b"new-2"), work_ref="w", journal_seq=2)
            for missing in ("epoch", "claim_id", "intent_id", "target_sha256", "backup_file", "work_ref", "journal_seq"):
                solo = dict(r1)
                del solo[missing]
                bad2 = dict(r2)
                del bad2[missing]
                self._assert_corrupt_no_mutation(wt, jdir, {"i1": solo})
                self._assert_corrupt_no_mutation(wt, jdir, {"i1": dict(r1), "i2": bad2})
            for bad_wref in (None, "", 123):
                self._assert_corrupt_no_mutation(wt, jdir, {"i1": dict(r1), "i2": dict(r2, work_ref=bad_wref)})
                solo_bad = dict(_legacy_prepared("i1", wk, "first.txt", b"new-1"), work_ref=bad_wref)
                self._assert_corrupt_no_mutation(wt, jdir, {"i1": solo_bad})
            bad_leg = _legacy_prepared("i2", wk, "second.txt", b"new-2")
            del bad_leg["epoch"]
            payload = {"i1": _legacy_prepared("i1", wk, "first.txt", b"new-1"), "i2": bad_leg}
            self._assert_corrupt_no_mutation(wt, jdir, payload)

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_target_changed_between_preflight_and_apply_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wt, jdir = base / "wt", base / "jdir"
            wt.mkdir()
            jdir.mkdir()
            (wt / "over.txt").write_bytes(b"orig-over")
            c = FencedEpochCoordinator(journal_dir=jdir)
            c.set_initial_token("w", "c1", 1)
            with self.assertRaises(RuntimeError):
                c.write_file(wt, jdir, intent_id="i-over", work_ref="w", claim_id="c1", epoch=1, rel_path="over.txt", content_bytes=b"prep-over", fault_hook=_boom)
            with self.assertRaises(RuntimeError):
                c.write_file(wt, jdir, intent_id="i-del", work_ref="w", claim_id="c1", epoch=1, rel_path="created.txt", content_bytes=b"prep-del", fault_hook=_boom)
            raw = (jdir / "intents.json").read_bytes()
            with self.assertRaises(fencing.FencingError) as cm1:
                fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={}, _before_apply_hook=lambda: (wt / "over.txt").write_bytes(b"ext-over"))
            self.assertEqual(cm1.exception.code, "reconcile_conflict_unknown_target_state")
            self.assertEqual((wt / "over.txt").read_bytes(), b"ext-over")
            self.assertEqual((wt / "created.txt").read_bytes(), b"prep-del")
            self.assertEqual((jdir / "intents.json").read_bytes(), raw)
            (wt / "over.txt").write_bytes(b"prep-over")
            with self.assertRaises(fencing.FencingError) as cm2:
                fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={}, _before_apply_hook=lambda: (wt / "created.txt").write_bytes(b"ext-del"))
            self.assertEqual(cm2.exception.code, "reconcile_conflict_unknown_target_state")
            self.assertEqual((wt / "created.txt").read_bytes(), b"ext-del")
            self.assertEqual((wt / "over.txt").read_bytes(), b"prep-over")
            self.assertEqual((jdir / "intents.json").read_bytes(), raw)
            (wt / "created.txt").write_bytes(b"prep-del")
            actions = fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
            self.assertEqual([a["action"] for a in actions], ["rolled_back_unconfirmed", "rolled_back_unconfirmed"])
            self.assertEqual((wt / "over.txt").read_bytes(), b"orig-over")
            self.assertFalse((wt / "created.txt").exists())


if __name__ == "__main__":
    unittest.main()
