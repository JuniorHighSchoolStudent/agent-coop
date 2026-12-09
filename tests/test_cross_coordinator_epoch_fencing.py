"""Cross-coordinator epoch fencing regression tests (NTFS only)."""
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from agent_coop.business_dag_orchestrator import (
    BusinessDagOrchestrator,
    OrchestrationError,
)
from agent_coop.disjoint_writeset_claims import DisjointWriteSetClaimManager
from agent_coop.fenced_workspace_commit import (
    FencedEpochCoordinator,
    FencingError,
    fenced_write_file,
    reconcile_write_intents,
)

_CHILD_SCRIPT = """
import sys
from agent_coop.fenced_workspace_commit import FencedEpochCoordinator

coord = FencedEpochCoordinator(journal_dir=sys.argv[2])
assert coord.advance_epoch("w", "c3", qualified_stop_proven=True) == 3
coord.write_file(sys.argv[1], sys.argv[2], intent_id=None, work_ref="w",
                 claim_id="c3", epoch=3, rel_path="out.txt",
                 content_bytes=b"v3-sub")
"""

_WORKFLOW = {
    "schema": "stage-contracts/1",
    "workflow_id": "wf-race",
    "revision": 1,
    "stages": [{
        "id": "stage_a",
        "slot": "slot_a",
        "depends_on": [],
        "coverage_ids": ["cov-1"],
        "input_contract_refs": [{"artifact_id": "in-a", "sha256": "b" * 64}],
        "output_contract_refs": [{"artifact_id": "out-a", "sha256": "c" * 64}],
    }],
    "workflow_bindings": {"slot_a": "role_a"},
    "coverage_requirements": [{
        "coverage_id": "cov-1",
        "contract_ref": {"artifact_id": "req", "sha256": "a" * 64},
        "required_stage_ids": ["stage_a"],
    }],
}
_ROLES = {
    "role_a": {
        "contract_ref": {"artifact_id": "rc-a", "sha256": "d" * 64},
        "profile_ref": {"artifact_id": "pc-a", "sha256": "e" * 64},
        "requires": [],
        "independent_from": [],
    }
}


def _specs(worktree_root) -> dict:
    return {"stage_a": {
        "task_trait": "domain_module",
        "write_set": ["src/a.py"],
        "worktree_id": "wt_a",
        "worktree_root": str(worktree_root),
        "input_digest": "in-a",
        "policy_digest": "pol-a",
        "decision_gate_required": False,
    }}


def _candidates() -> list:
    base = {"handshake_passed": True, "available": True, "quota_exhausted": False, "expires_at": 5000, "credit_multiplier": 0.2}
    pool = [dict(base, profile_id="exec-w1", runtime_id="rt-w1", model_id="m-w1",
                 permission_set_id="verified_isolated_worktree_write", evidence_tier="verified_isolated_write",
                 tier="tier_e2", origin_family="fam_exec", backend_pool_id="pool_e")]
    for idx in (1, 2, 3):
        pool.append(dict(base, profile_id=f"aud-{idx}", runtime_id=f"rt-a{idx}", model_id=f"m-a{idx}",
                         permission_set_id="readonly_zero_shell_zero_write", evidence_tier="verified_readonly_invocation",
                         tier="tier_s", origin_family=f"fam_a{idx}", backend_pool_id=f"pool_{idx}"))
    return pool


def _boom(*args, **kwargs):
    raise RuntimeError("injected fault")


class CrossCoordinatorEpochFencingTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.root = base / "root"
        self.jdir = base / "journal"
        self.wt_a = base / "wt_a"
        for path in (self.root, self.jdir, self.wt_a, self.wt_a / "src"):
            path.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_child(self) -> None:
        subprocess.run([sys.executable, "-c", _CHILD_SCRIPT, str(self.root), str(self.jdir)],
                       env=dict(os.environ), check=True, timeout=60)

    def _new_orch(self):
        return BusinessDagOrchestrator(_WORKFLOW, _ROLES, _specs(self.wt_a),
                                      global_max_parallel=4, journal_dir=self.jdir)

    def _race(self, count: int = 3):
        orchs = [self._new_orch() for _ in range(count)]
        barrier = threading.Barrier(count)
        waves = [None] * count

        def run(idx: int) -> None:
            barrier.wait()
            waves[idx] = orchs[idx].dispatch_ready_wave(_candidates(), now_ts=1000)

        threads = [threading.Thread(target=run, args=(i,)) for i in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return list(zip(orchs, waves))

    def _split(self, results):
        winners = [(o, w) for o, w in results if len(w["dispatched"]) == 1]
        losers = [(o, w) for o, w in results if not w["dispatched"]]
        return winners, losers

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_stale_coordinator_and_subprocess_revocation_rejected(self):
        c1 = FencedEpochCoordinator(journal_dir=self.jdir)
        c1.set_initial_token("w", "c1", 1)
        c1.write_file(self.root, self.jdir, intent_id=None, work_ref="w", claim_id="c1",
                      epoch=1, rel_path="out.txt", content_bytes=b"v1")
        c2 = FencedEpochCoordinator(journal_dir=self.jdir)
        self.assertEqual(c2.advance_epoch("w", "c2", qualified_stop_proven=True), 2)
        c2.write_file(self.root, self.jdir, intent_id=None, work_ref="w", claim_id="c2",
                      epoch=2, rel_path="out.txt", content_bytes=b"v2")
        ep_bytes = (self.jdir / "epochs.json").read_bytes()
        with self.assertRaises(FencingError) as ctx:
            c1.revoke_token("w", qualified_stop_proven=True)
        self.assertEqual(ctx.exception.code, "epoch_owner_mismatch")
        self.assertEqual((self.jdir / "epochs.json").read_bytes(), ep_bytes)
        self.assertEqual(c2.active_token("w"), ("c2", 2))
        c2.write_file(self.root, self.jdir, intent_id=None, work_ref="w", claim_id="c2",
                      epoch=2, rel_path="out.txt", content_bytes=b"v2-ok")
        self._run_child()
        ep_after = (self.jdir / "epochs.json").read_bytes()
        with self.assertRaises(FencingError) as ctx2:
            c2.revoke_token("w", qualified_stop_proven=True)
        self.assertEqual(ctx2.exception.code, "epoch_owner_mismatch")
        self.assertEqual((self.jdir / "epochs.json").read_bytes(), ep_after)
        self.assertEqual(c2.active_token("w"), ("c3", 3))
        self.assertEqual((self.root / "out.txt").read_bytes(), b"v3-sub")

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_simultaneous_orchestrator_dispatch_yields_single_winner_no_claim_leak(self):
        winners, losers = self._split(self._race())
        self.assertEqual(len(winners), 1)
        self.assertEqual(len(losers), 2)
        winner_orch, winner_wave = winners[0]
        self.assertEqual(winner_wave["dispatched"][0]["stage_id"], "stage_a")
        self.assertEqual(winner_wave["dispatched"][0]["claim"]["epoch"], 1)
        for orch, wave in losers:
            self.assertEqual(wave["deferred"]["stage_a"], "active_epoch_unrevoked")
            self.assertEqual(orch.claim_manager.active_claims(), [])
        winner_orch.commit_stage_files("stage_a", {"src/a.py": b"w1"}, journal_dir=self.jdir)
        winner_orch.finish_execution_and_verify("stage_a", verification_passed=True,
                                                qualified_stop_proven=True, now_ts=1050)
        second_winners, second_losers = self._split(self._race())
        self.assertEqual(len(second_winners), 1)
        self.assertEqual(len(second_losers), 2)
        second_orch, second_wave = second_winners[0]
        self.assertEqual(second_wave["dispatched"][0]["claim"]["epoch"], 2)
        for orch, wave in second_losers:
            self.assertEqual(wave["deferred"]["stage_a"], "active_epoch_unrevoked")
            self.assertEqual(orch.claim_manager.active_claims(), [])
        self._assert_stale_finish_rejected(second_orch)

    def _assert_stale_finish_rejected(self, orch) -> None:
        override = FencedEpochCoordinator(journal_dir=self.jdir)
        self.assertEqual(override.advance_epoch("stage_a", "c_override", qualified_stop_proven=True), 3)
        before = orch.claim_manager.active_claims()
        with self.assertRaises(OrchestrationError) as ctx:
            orch.finish_execution_and_verify("stage_a", verification_passed=True,
                                             qualified_stop_proven=True, now_ts=1150)
        self.assertEqual(ctx.exception.code, "epoch_owner_mismatch")
        self.assertEqual(orch.claim_manager.active_claims(), before)
        self.assertEqual(override.active_token("stage_a"), ("c_override", 3))

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_direct_fenced_write_file_with_bound_active_token_getter(self):
        c1 = FencedEpochCoordinator(journal_dir=self.jdir)
        c1.set_initial_token("w", "c1", 1)
        fenced_write_file(self.root, self.jdir, intent_id=None, work_ref="w", claim_id="c1",
                          epoch=1, rel_path="out.txt", content_bytes=b"direct-ok",
                          active_token_getter=c1.active_token)
        self.assertEqual((self.root / "out.txt").read_bytes(), b"direct-ok")
        c2 = FencedEpochCoordinator(journal_dir=self.jdir)
        self.assertEqual(c2.advance_epoch("w", "c2", qualified_stop_proven=True), 2)
        with self.assertRaises(FencingError) as ctx:
            fenced_write_file(self.root, self.jdir, intent_id=None, work_ref="w", claim_id="c1",
                              epoch=1, rel_path="out.txt", content_bytes=b"stale",
                              active_token_getter=c1.active_token)
        self.assertEqual(ctx.exception.code, "late_output_rejected")
        self.assertEqual((self.root / "out.txt").read_bytes(), b"direct-ok")

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_failed_first_write_tracks_known_journal_for_revoke_advance_and_owner_mismatch(self):
        u1 = FencedEpochCoordinator()
        u1.set_initial_token("w1", "c1", 1)
        with self.assertRaises(Exception):
            u1.write_file(self.root, self.jdir, intent_id=None, work_ref="w1", claim_id="c1",
                          epoch=1, rel_path="a.txt", content_bytes=b"x", fault_hook=_boom)
        u1.revoke_token("w1", qualified_stop_proven=True)
        self.assertIsNone(FencedEpochCoordinator(journal_dir=self.jdir).active_token("w1"))
        u2 = FencedEpochCoordinator()
        u2.set_initial_token("w2", "c1", 1)
        with self.assertRaises(Exception):
            u2.write_file(self.root, self.jdir, intent_id=None, work_ref="w2", claim_id="c1",
                          epoch=1, rel_path="b.txt", content_bytes=b"x", fault_hook=_boom)
        self.assertEqual(u2.advance_epoch("w2", "c2", qualified_stop_proven=True), 2)
        obs = FencedEpochCoordinator(journal_dir=self.jdir)
        self.assertEqual(obs.active_token("w2"), ("c2", 2))
        self.assertEqual(obs.advance_epoch("w2", "c3", qualified_stop_proven=True), 3)
        for stale_call in (lambda: u2.advance_epoch("w2", "c4", qualified_stop_proven=True),
                           lambda: u2.revoke_token("w2", qualified_stop_proven=True)):
            with self.assertRaises(FencingError) as ctx:
                stale_call()
            self.assertEqual(ctx.exception.code, "epoch_owner_mismatch")

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_colliding_claim_ids_across_coordinators_isolated_on_recovery(self):
        m1 = DisjointWriteSetClaimManager()
        m2 = DisjointWriteSetClaimManager()
        c1 = m1.acquire_write_claim("a", write_set=["a.py"], worktree_id="wa", worktree_root=str(self.wt_a),
                                    backend_pool_id="p1", profile_id="pr1")["claim_id"]
        c2 = m2.acquire_write_claim("b", write_set=["b.py"], worktree_id="wb", worktree_root=str(self.root),
                                    backend_pool_id="p2", profile_id="pr2")["claim_id"]
        self.assertNotEqual(c1, c2)
        ca = FencedEpochCoordinator(journal_dir=self.jdir)
        cb = FencedEpochCoordinator(journal_dir=self.jdir)
        ca.set_initial_token("stage_a", "claim-1", 1)
        cb.set_initial_token("stage_b", "claim-1", 1)
        for coord, ref, wt, rel in ((ca, "stage_a", self.wt_a, "a.txt"),
                                    (cb, "stage_b", self.root, "b.txt")):
            with self.assertRaises(Exception):
                coord.write_file(wt, self.jdir, intent_id=None, work_ref=ref,
                                 claim_id="claim-1", epoch=1, rel_path=rel,
                                 content_bytes=b"x", fault_hook=_boom)
        ca.revoke_token("stage_a", qualified_stop_proven=True)
        with self.assertRaises(FencingError) as ctx:
            reconcile_write_intents(self.root, self.jdir,
                                    committed_epochs_by_claim={"claim-1": 1})
        self.assertEqual(ctx.exception.code, "ambiguous_claim_authority")
        committed = {("stage_a", "claim-1"): 1}
        act_b = reconcile_write_intents(self.root, self.jdir, committed_epochs_by_claim=committed)
        self.assertEqual([a["action"] for a in act_b], ["rolled_back_unconfirmed"])
        self.assertFalse((self.root / "b.txt").exists())
        act_a = reconcile_write_intents(self.wt_a, self.jdir, committed_epochs_by_claim=committed)
        self.assertEqual([a["action"] for a in act_a], ["completed_committed"])
        self.assertTrue((self.wt_a / "a.txt").exists())

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_unbound_coordinator_rejects_second_journal_and_no_partial_advance(self):
        j2 = Path(self._tmp.name) / "journal2"
        j2.mkdir()
        sc_a = {"worktree_id": "wt_a", "worktree_root": str(self.wt_a),
                "write_set": ["src/a.py"], "profile_id": "exec-w1",
                "backend_pool_id": "pool_e"}
        u = FencedEpochCoordinator()
        u.set_initial_token("stage_a", "c1", 1, claim_scope=sc_a)
        u.write_file(self.wt_a, self.jdir, intent_id=None, work_ref="stage_a",
                     claim_id="c1", epoch=1, rel_path="src/a.py", content_bytes=b"v1")
        with self.assertRaises(FencingError) as ctx:
            u.write_file(self.wt_a, j2, intent_id=None, work_ref="stage_a",
                         claim_id="c1", epoch=1, rel_path="src/a.py", content_bytes=b"v2")
        self.assertEqual(ctx.exception.code, "journal_authority_mismatch")
        self.assertFalse((j2 / "epochs.json").exists())
        takeover = FencedEpochCoordinator(journal_dir=self.jdir)
        self.assertEqual(takeover.advance_epoch("stage_a", "c_take",
                                                qualified_stop_proven=True), 2)
        takeover.revoke_token("stage_a", qualified_stop_proven=True)
        with self.assertRaises(FencingError) as ctx2:
            u.advance_epoch("stage_a", "c_stale", qualified_stop_proven=True)
        self.assertEqual(ctx2.exception.code, "epoch_owner_mismatch")
        self.assertEqual(u.active_token("stage_a"), ("c1", 1))
        self.assertIsNone(takeover.active_token("stage_a"))
        peer = FencedEpochCoordinator(journal_dir=self.jdir)
        self.assertEqual(peer.reserve_next_inactive_epoch("stage_b", "cb",
                                                          claim_scope=sc_a), 1)


if __name__ == "__main__":
    unittest.main()
