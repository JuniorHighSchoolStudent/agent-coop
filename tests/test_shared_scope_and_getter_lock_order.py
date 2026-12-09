import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from agent_coop.business_dag_orchestrator import BusinessDagOrchestrator
from agent_coop.fenced_workspace_commit import FencedEpochCoordinator, FencingError, fenced_write_file
def _single_stage_wf(stage_id: str) -> tuple[dict, dict]:
    wf = {
        "schema": "stage-contracts/1", "workflow_id": f"wf-{stage_id}", "revision": 1,
        "stages": [{"id": stage_id, "slot": "slot_1", "depends_on": [], "coverage_ids": ["cov-1"],
                    "input_contract_refs": [{"artifact_id": "in-1", "sha256": "b" * 64}],
                    "output_contract_refs": [{"artifact_id": "out-1", "sha256": "c" * 64}]}],
        "workflow_bindings": {"slot_1": "role_1"},
        "coverage_requirements": [{"coverage_id": "cov-1", "required_stage_ids": [stage_id],
                                   "contract_ref": {"artifact_id": "req", "sha256": "a" * 64}}],
    }
    roles = {"role_1": {"contract_ref": {"artifact_id": "rc", "sha256": "d" * 64},
                        "profile_ref": {"artifact_id": "pc", "sha256": "e" * 64},
                        "requires": [], "independent_from": []}}
    return wf, roles
def _make_orch(stage_id: str, wt_id: str, wt_root, write_set: list[str], jdir):
    wf, roles = _single_stage_wf(stage_id)
    specs = {stage_id: {"task_trait": "domain_module", "write_set": write_set,
                        "worktree_id": wt_id, "worktree_root": str(wt_root),
                        "input_digest": "in-1", "policy_digest": "pol-1",
                        "decision_gate_required": False}}
    return BusinessDagOrchestrator(wf, roles, specs, journal_dir=jdir)
def _candidates() -> list:
    common = {"handshake_passed": True, "available": True, "quota_exhausted": False,
              "expires_at": 5000, "credit_multiplier": 0.2}
    writes = [dict(common, profile_id=f"exec-w{i}", backend_pool_id=f"pool_e{i}",
                   origin_family=f"fam_e{i}", runtime_id=f"rt-w{i}", model_id=f"m-w{i}",
                   permission_set_id="verified_isolated_worktree_write",
                   evidence_tier="verified_isolated_write", tier="tier_e2") for i in (1, 2)]
    audits = [dict(common, profile_id=f"aud-{i}", backend_pool_id=f"pool_{i}",
                   origin_family=f"fam_a{i}", runtime_id=f"rt-a{i}", model_id=f"m-a{i}",
                   permission_set_id="readonly_zero_shell_zero_write",
                   evidence_tier="verified_readonly_invocation", tier="tier_s")
              for i in (1, 2, 3)]
    return writes + audits
def _coordinator(_root, jdir):
    return FencedEpochCoordinator(journal_dir=jdir)
def _writer_body(root, jdir, coord, hook, errors):
    try:
        fenced_write_file(root, jdir, intent_id=None, work_ref="w", claim_id="c1",
                          epoch=1, rel_path="out.txt", content_bytes=b"ok",
                          active_token_getter=coord.active_token,
                          commit_lock=threading.Lock(), before_getter_hook=hook)
    except BaseException as exc:
        errors.append(exc)
def _contender_body(mode, coord, errors, done):
    try:
        if mode == "advance":
            coord.advance_epoch("w", "c2", qualified_stop_proven=True)
        else:
            coord.revoke_token("w", qualified_stop_proven=True)
    except BaseException as exc:
        errors.append(exc)
    finally:
        done.set()
def _writer_under_lock(mode, root, jdir, coord):
    acquired, release, done, errors = threading.Event(), threading.Event(), threading.Event(), []
    def hook(*args, **kwargs):
        acquired.set()
        release.wait(5)
    writer = threading.Thread(target=_writer_body, args=(root, jdir, coord, hook, errors))
    rival = threading.Thread(target=_contender_body, args=(mode, coord, errors, done))
    writer.start()
    if not acquired.wait(5):
        errors.append("writer did not reach journal lock")
    rival.start()
    if done.wait(0.2):
        errors.append("rival was not serialized")
    release.set()
    writer.join(10)
    rival.join(10)
    return errors
def _opposite_write(root, jdir, coord, work_ref, claim, errors):
    try:
        fenced_write_file(root, jdir, intent_id=None, work_ref=work_ref, claim_id=claim,
                          epoch=1, rel_path="a.txt", content_bytes=b"x",
                          active_token_getter=coord.active_token, commit_lock=threading.Lock())
    except BaseException as exc:
        errors.append(exc)
class SharedScopeAndGetterLockOrderTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, True)
    def _race(self, a, b):
        barrier = threading.Barrier(2)
        pairs = [(a, _candidates()), (b, _candidates())]
        results, errors = [], []
        def run(orch, cands):
            try:
                barrier.wait(5)
                results.append((orch, orch.dispatch_ready_wave(cands, now_ts=1000)))
            except BaseException as exc:
                errors.append(exc)
        threads = [threading.Thread(target=run, args=p) for p in pairs]
        [t.start() for t in threads]
        [t.join(10) for t in threads]
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        return results
    def _pick(self, results, want):
        for orch, res in results:
            if bool(res["dispatched"]) is want:
                return orch, res
        self.fail("missing result branch")
    def _assert_escalation(self, coord, ref, claim, scope, jdir=None, expected=None):
        for kind in ("advance", "reserve"):
            try:
                coord.advance_epoch(ref, claim, qualified_stop_proven=True, claim_scope=scope) if kind == "advance" else coord.reserve_next_inactive_epoch(ref, claim, claim_scope=scope)
                self.fail("scope escalation was accepted")
            except FencingError as exc:
                self.assertEqual(exc.code, "claim_scope_escalation")
            if expected is not None:
                self.assertEqual((jdir / "epochs.json").read_bytes(), expected)
    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_direct_writer_paused_under_journal_lock_serializes_advance_and_revoke(self):
        for mode in ("advance", "revoke"):
            root = self.base / mode
            root.mkdir()
            jdir = root / "journal"
            jdir.mkdir()
            coord = _coordinator(root, jdir)
            coord.advance_epoch("w", "c1", qualified_stop_proven=True)
            self.assertEqual(coord.active_token("w"), ("c1", 1))
            errors = _writer_under_lock(mode, root, jdir, coord)
            self.assertEqual(errors, [])
            self.assertEqual((root / "out.txt").read_bytes(), b"ok")
            expected = ("c2", 2) if mode == "advance" else None
            self.assertEqual(coord.active_token("w"), expected)
    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_concurrent_coordinators_different_stages_fenced_on_overlapping_worktree_root(self):
        wt, jdir = self.base / "wt", self.base / "journal"
        for path in (wt, jdir):
            path.mkdir()
        a = _make_orch("stage_a", "wt_a", wt, ["src/a.py"], jdir)
        b = _make_orch("stage_b", "wt_b", wt, ["src/b.py"], jdir)
        results = self._race(a, b)
        winner_orch, winner_res = self._pick(results, True)
        loser_orch, loser_res = self._pick(results, False)
        self.assertEqual(len(winner_res["dispatched"]), 1)
        self.assertEqual(loser_res["dispatched"], [])
        self.assertEqual(list(loser_res["deferred"].values()), ["worktree_conflict"])
        self.assertEqual(loser_orch.claim_manager.active_claims(), [])
    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_concurrent_coordinators_different_stages_fenced_on_overlapping_writeset(self):
        wt_a, wt_b, jdir = self.base / "wt_a", self.base / "wt_b", self.base / "journal"
        for path in (wt_a, wt_b, jdir):
            path.mkdir()
        a = _make_orch("stage_a", "wt_a", wt_a, ["src/shared.py"], jdir)
        b = _make_orch("stage_b", "wt_b", wt_b, ["src"], jdir)
        results = self._race(a, b)
        winner_orch, winner_res = self._pick(results, True)
        loser_orch, loser_res = self._pick(results, False)
        self.assertEqual(len(winner_res["dispatched"]), 1)
        self.assertEqual(loser_res["dispatched"], [])
        self.assertEqual(list(loser_res["deferred"].values()), ["writeset_conflict"])
        self.assertEqual(loser_orch.claim_manager.active_claims(), [])
        winner_orch.finish_execution_and_verify(winner_res["dispatched"][0]["stage_id"],
                                                verification_passed=True, qualified_stop_proven=True, now_ts=1050)
        retry = loser_orch.dispatch_ready_wave(_candidates(), now_ts=1100)
        self.assertEqual(len(retry["dispatched"]), 1)
    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_opposite_journal_direct_writes_rejected_before_any_mutation(self):
        root = self.base / "opp_root"
        j_a, j_b = self.base / "j_a", self.base / "j_b"
        for path in (root, j_a, j_b):
            path.mkdir()
        c_a = _coordinator(root, j_a)
        c_a.set_initial_token("w_a", "c1", 1)
        c_b = _coordinator(root, j_b)
        c_b.set_initial_token("w_b", "c2", 1)
        ep_a = (j_a / "epochs.json").read_bytes()
        ep_b = (j_b / "epochs.json").read_bytes()
        errors = []
        pairs = ((root, j_b, c_a, "w_a", "c1", errors), (root, j_a, c_b, "w_b", "c2", errors))
        ts = [threading.Thread(target=_opposite_write, args=p) for p in pairs]
        [t.start() for t in ts]
        [t.join(10) for t in ts]
        self.assertEqual(len(errors), 2)
        for exc in errors:
            self.assertIsInstance(exc, FencingError)
            self.assertEqual(exc.code, "journal_authority_mismatch")
        self.assertEqual((j_a / "epochs.json").read_bytes(), ep_a)
        self.assertEqual((j_b / "epochs.json").read_bytes(), ep_b)
        self.assertFalse((j_a / "intents.json").exists() or (j_b / "intents.json").exists())
        self.assertFalse((root / "a.txt").exists())
    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_unscoped_active_epoch_blocks_scoped_reservation_and_vice_versa(self):
        wt, jdir = self.base / "u_wt", self.base / "u_j"
        for path in (wt, jdir):
            path.mkdir()
        legacy = _coordinator(wt, jdir)
        legacy.set_initial_token("legacy_ref", "c_leg", 1)
        orch = _make_orch("stage_a", "wt_a", wt, ["src/a.py"], jdir)
        wave = orch.dispatch_ready_wave(_candidates(), now_ts=1000)
        self.assertEqual(wave["dispatched"], [])
        self.assertEqual(wave["deferred"]["stage_a"], "unscoped_active_epoch_conflict")
        self.assertEqual(orch.claim_manager.active_claims(), [])
        legacy.revoke_token("legacy_ref", qualified_stop_proven=True)
        wave2 = orch.dispatch_ready_wave(_candidates(), now_ts=1010)
        self.assertEqual(len(wave2["dispatched"]), 1)
        raw = _coordinator(wt, jdir)
        with self.assertRaises(FencingError) as got:
            raw.set_initial_token("raw_ref", "c_raw", 1)
        self.assertEqual(got.exception.code, "unscoped_active_epoch_conflict")
        ub = FencedEpochCoordinator()
        ub.set_initial_token("ub_ref", "c_ub", 1)
        with self.assertRaises(FencingError) as got2:
            ub.write_file(wt, jdir, intent_id=None, work_ref="ub_ref", claim_id="c_ub", epoch=1,
                          rel_path="unscoped_missing/a.py", content_bytes=b"bad")
        self.assertEqual(got2.exception.code, "unscoped_active_epoch_conflict")
        self.assertFalse((wt / "unscoped_missing").exists())
    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_advancing_scoped_epoch_retains_scope_write_fencing_and_peer_isolation(self):
        wt_a, wt_b, jdir = self.base / "adv_wt_a", self.base / "adv_wt_b", self.base / "adv_j"
        for path in (wt_a, wt_b, jdir):
            path.mkdir()
        orch_a = _make_orch("stage_a", "wt_a", wt_a, ["src/a.py"], jdir)
        self.assertEqual(len(orch_a.dispatch_ready_wave(_candidates(), now_ts=1000)["dispatched"]), 1)
        takeover = _coordinator(wt_a, jdir)
        self.assertEqual(takeover.advance_epoch("stage_a", "c_adv", qualified_stop_proven=True), 2)
        takeover.write_file(wt_a, jdir, intent_id=None, work_ref="stage_a", claim_id="c_adv", epoch=2, rel_path="src/a.py", content_bytes=b"ok-ep2")
        with self.assertRaises(FencingError) as bad_path:
            takeover.write_file(wt_a, jdir, intent_id=None, work_ref="stage_a", claim_id="c_adv", epoch=2, rel_path="outside_missing/outside.py", content_bytes=b"no")
        self.assertEqual(bad_path.exception.code, "undeclared_write_path")
        self.assertFalse((wt_a / "outside_missing").exists())
        with self.assertRaises(FencingError) as bad_wt:
            takeover.write_file(wt_b, jdir, intent_id=None, work_ref="stage_a", claim_id="c_adv", epoch=2, rel_path="wrong_missing/a.py", content_bytes=b"no")
        self.assertEqual(bad_wt.exception.code, "worktree_conflict")
        self.assertFalse((wt_b / "wrong_missing").exists())
        orch_b = _make_orch("stage_b", "wt_b", wt_b, ["src"], jdir)
        wave = orch_b.dispatch_ready_wave(_candidates(), now_ts=1020)
        self.assertEqual(wave["deferred"], {"stage_b": "writeset_conflict"})
        self.assertEqual(orch_b.claim_manager.active_claims(), [])
        takeover.revoke_token("stage_a", qualified_stop_proven=True)
        wave2 = orch_b.dispatch_ready_wave(_candidates(), now_ts=1030)
        self.assertEqual(len(wave2["dispatched"]), 1)
    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_explicit_scope_expansion_or_worktree_replacement_rejected(self):
        wt_a, wt_b, jdir = self.base / "esc_wt_a", self.base / "esc_wt_b", self.base / "esc_j"
        for path in (wt_a, wt_b, jdir):
            path.mkdir()
        base = {"worktree_id": "wt_a", "worktree_root": str(wt_a), "write_set": ["src/sub/a.py"],
                "profile_id": "exec-w1", "backend_pool_id": "pool_e1"}
        writer = _coordinator(wt_a, jdir)
        self.assertEqual(writer.reserve_next_inactive_epoch("stage_a", "c1", claim_scope=base), 1)
        for revoked in (False, True):
            if revoked:
                writer.revoke_token("stage_a", qualified_stop_proven=True)
            expected = (jdir / "epochs.json").read_bytes()
            for scope in (dict(base, write_set=["src"]),
                          dict(base, worktree_id="wt_b", worktree_root=str(wt_b))):
                self._assert_escalation(writer, "stage_a", "c2", scope, jdir, expected)
                self._assert_escalation(_coordinator(wt_a, jdir), "stage_a", "c2", scope, jdir, expected)
        rotated = dict(base, profile_id="exec-w2", backend_pool_id="pool_e2")
        peer = _coordinator(wt_a, jdir)
        self.assertEqual(peer.reserve_next_inactive_epoch("stage_a", "c2", claim_scope=rotated), 2)
        takeover = _coordinator(wt_a, jdir)
        self.assertEqual(takeover.advance_epoch("stage_a", "c3", qualified_stop_proven=True), 3)
        self.assertEqual(takeover.advance_epoch("stage_a", "c4", qualified_stop_proven=True, claim_scope=rotated), 4)
    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_local_unscoped_ref_rejects_scoped_transitions_and_binds_unscoped(self):
        wt, jdir = self.base / "lu_wt", self.base / "lu_j"
        for path in (wt, jdir):
            path.mkdir()
        sc = {"worktree_id": "wt_a", "worktree_root": str(wt), "write_set": ["src/a.py"],
              "profile_id": "exec-w1", "backend_pool_id": "pool_e1"}
        u = FencedEpochCoordinator()
        u.set_initial_token("u_ref", "c1", 1)
        self._assert_escalation(u, "u_ref", "c2", sc)
        self.assertEqual(u.active_token("u_ref"), ("c1", 1))
        u.revoke_token("u_ref", qualified_stop_proven=True)
        self._assert_escalation(u, "u_ref", "c2", sc)
        self.assertIsNone(u.active_token("u_ref"))
        self.assertEqual(u.advance_epoch("u_ref", "c2", qualified_stop_proven=True), 2)
        self.assertEqual(_coordinator(wt, jdir).reserve_next_inactive_epoch("stage_a", "cs", claim_scope=sc), 1)
        with self.assertRaises(FencingError) as got:
            u.write_file(wt, jdir, intent_id=None, work_ref="u_ref", claim_id="c2", epoch=2,
                         rel_path="src/a.py", content_bytes=b"x")
        self.assertEqual(got.exception.code, "unscoped_active_epoch_conflict")
