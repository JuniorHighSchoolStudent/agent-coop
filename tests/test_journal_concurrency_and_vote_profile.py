import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest

import agent_coop.audit_quorum_replacer as replacer
import agent_coop.fenced_workspace_commit as fencing
from agent_coop.fenced_workspace_commit import FencedEpochCoordinator, FencingError

_PKG_TESTS = pathlib.Path(__file__).resolve().parent
_PKG_COMP = _PKG_TESTS.parent / 'component'
_CHILD_ENTRY = 'import sys, test_journal_concurrency_and_vote_profile as m; getattr(m, sys.argv[1])(*sys.argv[2:])'

def _expect_fence(code, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except FencingError as exc:
        assert exc.code == code, (exc.code, code)
        return
    raise AssertionError(f'expected FencingError({code})')

def _child_unprovisioned_bypass(orig_s, wrong_s, jdir_s):
    orig_wt, wrong_wt, jdir = pathlib.Path(orig_s), pathlib.Path(wrong_s), pathlib.Path(jdir_s)
    b_j, b_w, b_o = (jdir / 'intents.json').read_bytes(), (wrong_wt / 'out.txt').read_bytes(), (orig_wt / 'out.txt').read_bytes()
    rogue = fencing.TrustedMigrationSigner()
    rv = rogue.verifier()
    ratt = rogue.issue_attestation(approver_id='rogue-admin', journal_intents_sha256=hashlib.sha256(b_j).hexdigest(), claim_ids=['c1'], original_worktree_root=wrong_wt)
    _expect_fence('untrusted_anchor_provisioning', fencing.install_migration_trust_anchor, rv)
    os.environ['AGENT_COOP_MIGRATION_ANCHOR_SHA256'] = hashlib.sha256(b'late-rogue-secret').hexdigest()
    _expect_fence('untrusted_anchor_provisioning', fencing.install_migration_trust_anchor, rv, provisioning_secret='late-rogue-secret')
    _expect_fence('migration_trust_anchor_unconfigured', FencedEpochCoordinator, migration_verifier=rv)
    _expect_fence('migration_trust_anchor_unconfigured', fencing.migrate_legacy_journal_worktree, jdir, original_worktree_root=wrong_wt, attestation=ratt, verifier=rv)
    assert (jdir / 'intents.json').read_bytes() == b_j
    assert (wrong_wt / 'out.txt').read_bytes() == b_w and (orig_wt / 'out.txt').read_bytes() == b_o

def _child_provisioned_migration(orig_s, wrong_s, jdir_s, secret):
    assert 'AGENT_COOP_MIGRATION_ANCHOR_SHA256' not in os.environ
    orig_wt, wrong_wt, jdir = pathlib.Path(orig_s), pathlib.Path(wrong_s), pathlib.Path(jdir_s)
    raw_sha = hashlib.sha256((jdir / 'intents.json').read_bytes()).hexdigest()
    rogue = fencing.TrustedMigrationSigner()
    rv = rogue.verifier()
    ratt = rogue.issue_attestation(approver_id='rogue-admin', journal_intents_sha256=raw_sha, claim_ids=['c1'], original_worktree_root=wrong_wt)
    _expect_fence('untrusted_anchor_provisioning', fencing.install_migration_trust_anchor, rv)
    _expect_fence('untrusted_anchor_provisioning', fencing.install_migration_trust_anchor, rv, provisioning_secret='wrong-secret')
    admin = fencing.TrustedMigrationSigner()
    av = admin.verifier()
    fencing.install_migration_trust_anchor(av, provisioning_secret=secret)
    _expect_fence('untrusted_anchor_provisioning', fencing.install_migration_trust_anchor, rv)
    _expect_fence('migration_trust_anchor_already_locked', fencing.install_migration_trust_anchor, rv, provisioning_secret=secret)
    forged = {'schema': 'legacy-journal-worktree-attestation/1', 'authority_role': 'ADMINISTRATOR', 'approver_id': 'forger', 'journal_intents_sha256': raw_sha, 'claim_ids': ['c1'], 'bound_worktree_key': fencing._wt_key(wrong_wt), 'signature_hmac_sha256': '0' * 64}
    _expect_fence('invalid_migration_signature', fencing.migrate_legacy_journal_worktree, jdir, original_worktree_root=wrong_wt, attestation=forged, verifier=av)
    _expect_fence('untrusted_migration_verifier', FencedEpochCoordinator, migration_verifier=rv)
    _expect_fence('untrusted_migration_verifier', fencing.migrate_legacy_journal_worktree, jdir, original_worktree_root=wrong_wt, attestation=ratt, verifier=rv)
    _expect_fence('untrusted_migration_verifier', FencedEpochCoordinator(migration_verifier=av).migrate_legacy_journal, jdir, original_worktree_root=wrong_wt, attestation=ratt, verifier=rv)
    att = admin.issue_attestation(approver_id='admin-ops-1', journal_intents_sha256=raw_sha, claim_ids=['c1'], original_worktree_root=orig_wt)
    _expect_fence('migration_attestation_worktree_mismatch', fencing.migrate_legacy_journal_worktree, jdir, original_worktree_root=wrong_wt, attestation=att, verifier=av)
    assert fencing.migrate_legacy_journal_worktree(jdir, original_worktree_root=orig_wt, attestation=att, verifier=av) == 1
    actions = fencing.reconcile_write_intents(orig_wt, jdir, committed_epochs_by_claim={})
    assert [a['action'] for a in actions] == ['rolled_back_unconfirmed']

CHILD_CODE = """import sys
from agent_coop.fenced_workspace_commit import FencedEpochCoordinator
c = FencedEpochCoordinator()
c.set_initial_token(sys.argv[4], sys.argv[4], 1)
c.write_file(sys.argv[1], sys.argv[2], intent_id=None, work_ref=sys.argv[4],
             claim_id=sys.argv[4], epoch=1, rel_path=sys.argv[3],
             content_bytes=b"proc")
"""

TAKEOVER_CHILD_CODE = """import sys
from agent_coop.fenced_workspace_commit import FencedEpochCoordinator
c = FencedEpochCoordinator(journal_dir=sys.argv[2])
c.advance_epoch(sys.argv[3], "c3", qualified_stop_proven=True)
c.write_file(sys.argv[1], sys.argv[2], intent_id=None, work_ref=sys.argv[3],
             claim_id="c3", epoch=3, rel_path="out.txt",
             content_bytes=b"v3-proc")
"""

class JournalConcurrencyAndVoteProfileTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = pathlib.Path(self._tmp.name)
        self.root = base / "worktree"
        self.jdir = base / "journal"
        self.root.mkdir()
        self.jdir.mkdir()
        self.coord = FencedEpochCoordinator()

    def tearDown(self):
        self._tmp.cleanup()

    def _intents(self):
        return json.loads((self.jdir / "intents.json").read_text(encoding="utf-8"))

    def _candidate(self, index, profile_id):
        return {"profile_id": profile_id, "origin_family": f"fam_{index}", "tier": "tier_s", "permission_set_id": "readonly_zero_shell_zero_write", "evidence_tier": "verified_readonly_invocation", "available": True, "quota_exhausted": False, "handshake_passed": True, "expires_at": 5000, "credit_multiplier": 0.2}

    def _leave_prepared(self, ref, claim, rel, content, intent_id):
        with self.assertRaises(RuntimeError):
            self.coord.write_file(
                self.root, self.jdir, intent_id=intent_id,
                work_ref=ref, claim_id=claim, epoch=1,
                rel_path=rel, content_bytes=content,
                fault_hook=lambda _: (_ for _ in ()).throw(RuntimeError("crash")))

    def _write_legacy_prepared(self):
        (self.root / "out.txt").write_bytes(b"legacy-new")
        record = {"intent_id": "i1", "claim_id": "c1", "epoch": 1, "rel_path": "out.txt", "pre_sha256": hashlib.sha256(b"legacy-old").hexdigest(), "target_sha256": hashlib.sha256(b"legacy-new").hexdigest(), "backup_file": "i1.backup", "status": "prepared"}
        (self.jdir / "i1.backup").write_bytes(b"legacy-old")
        (self.jdir / "intents.json").write_text(json.dumps({"i1": record}), encoding="utf-8")

    def _assert_write_code(self, ref, claim, epoch, rel, code):
        with self.assertRaises(FencingError) as ctx:
            self.coord.write_file(self.root, self.jdir, intent_id=None, work_ref=ref, claim_id=claim, epoch=epoch, rel_path=rel, content_bytes=b"stale")
        self.assertEqual(ctx.exception.code, code)

    def test_case_insensitive_explicit_and_auto_intent_ids_preserve_backups(self):
        (self.root / "a.txt").write_bytes(b"orig-a")
        (self.root / "b.txt").write_bytes(b"orig-b")
        self.coord.set_initial_token("w1", "c1", 1)
        self.coord.set_initial_token("w2", "c2", 1)
        self._leave_prepared("w1", "c1", "a.txt", b"new-a", "JSEQ-2")
        with self.assertRaises(FencingError) as ctx:
            self.coord.write_file(self.root, self.jdir, intent_id="jseq-2", work_ref="w1", claim_id="c1", epoch=1, rel_path="a.txt", content_bytes=b"other-a")
        self.assertEqual(ctx.exception.code, "duplicate_intent_id")
        self._leave_prepared("w2", "c2", "b.txt", b"new-b", None)
        intents = self._intents()
        self.assertIn("jseq-3", intents)
        self.assertNotIn("jseq-2", intents)
        self.assertEqual((self.jdir / "JSEQ-2.backup").read_bytes(), b"orig-a")
        fencing.reconcile_write_intents(self.root, self.jdir, committed_epochs_by_claim={})
        self.assertEqual((self.root / "a.txt").read_bytes(), b"orig-a")
        self.assertEqual((self.root / "b.txt").read_bytes(), b"orig-b")

    def test_concurrent_coordinators_and_subprocesses_share_journal_lock(self):
        self.coord.set_initial_token("wr", "c1", 1)
        other = FencedEpochCoordinator()
        other.set_initial_token("wr2", "c2", 1)
        errors = []
        def worker(coord, ref, cid):
            try:
                for index in range(3):
                    coord.write_file(self.root, self.jdir, intent_id=None, work_ref=ref, claim_id=cid, epoch=1, rel_path=f"{ref}{index}.txt", content_bytes=f"{ref}{index}".encode())
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
        threads = [threading.Thread(target=worker, args=(self.coord, "wr", "c1")), threading.Thread(target=worker, args=(other, "wr2", "c2"))]
        for thread in threads:
            thread.start()
        procs = [subprocess.Popen([sys.executable, "-c", CHILD_CODE, str(self.root), str(self.jdir), f"p{i}.txt", f"pw{i}"], env=dict(os.environ)) for i in range(2)]
        for thread in threads:
            thread.join()
        codes = [proc.wait(timeout=180) for proc in procs]
        self.assertEqual(errors, [])
        self.assertEqual(codes, [0, 0])
        records = list(self._intents().values())
        self.assertEqual(len(records), 8)
        self.assertEqual(len({rec["intent_id"] for rec in records}), 8)
        self.assertEqual({rec["status"] for rec in records}, {"committed"})
        for i in range(2):
            self.assertEqual((self.root / f"p{i}.txt").read_bytes(), b"proc")

    def test_unkeyed_legacy_record_rejected_until_verified_migration(self):
        self._write_legacy_prepared()
        wrong_wt = self.root.parent / 'wrong_wt'
        wrong_wt.mkdir()
        (wrong_wt / 'out.txt').write_bytes(b'legacy-new')
        with self.assertRaises(FencingError) as ctx:
            fencing.install_migration_trust_anchor(fencing.TrustedMigrationSigner().verifier())
        self.assertEqual(ctx.exception.code, 'untrusted_anchor_provisioning')
        base_env = dict(os.environ)
        base_env.pop('AGENT_COOP_MIGRATION_ANCHOR_SHA256', None)
        py_path = os.pathsep.join([str(_PKG_COMP), str(_PKG_TESTS), base_env.get('PYTHONPATH', '')]).strip(os.pathsep)
        base_env['PYTHONPATH'] = py_path
        args = [str(self.root), str(wrong_wt), str(self.jdir)]
        subprocess.run([sys.executable, '-c', _CHILD_ENTRY, '_child_unprovisioned_bypass', *args], env=base_env, check=True, timeout=60)
        self.assertNotIn('worktree_key', self._intents()['i1'])
        self.assertEqual((wrong_wt / 'out.txt').read_bytes(), b'legacy-new')
        prov_env = dict(base_env, AGENT_COOP_MIGRATION_ANCHOR_SHA256=hashlib.sha256(b'admin-prov-secret-01').hexdigest())
        subprocess.run([sys.executable, '-c', _CHILD_ENTRY, '_child_provisioned_migration', *args, 'admin-prov-secret-01'], env=prov_env, check=True, timeout=60)
        self.assertEqual((self.root / 'out.txt').read_bytes(), b'legacy-old')
        self.assertEqual((wrong_wt / 'out.txt').read_bytes(), b'legacy-new')

    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_set_initial_token_rejects_reinit_after_advance_and_revoke(self):
        self.coord.set_initial_token("w", "c1", 1)
        self.assertEqual(self.coord.advance_epoch("w", "c2", qualified_stop_proven=True), 2)
        with self.assertRaises(FencingError) as init_ctx:
            self.coord.set_initial_token("w", "c1", 1)
        self.assertEqual(init_ctx.exception.code, "epoch_already_initialized")
        self._assert_write_code("w", "c1", 1, "stale-a.txt", "late_output_rejected")
        self.coord.revoke_token("w", qualified_stop_proven=True)
        with self.assertRaises(FencingError) as reinit_ctx:
            self.coord.set_initial_token("w", "c2", 2)
        self.assertEqual(reinit_ctx.exception.code, "epoch_already_initialized")
        self._assert_write_code("w", "c2", 2, "stale-b.txt", "late_output_rejected")
        self.assertEqual(self.coord.advance_epoch("w", "c3", qualified_stop_proven=True), 3)
        self.coord.write_file(self.root, self.jdir, intent_id=None, work_ref="w", claim_id="c3", epoch=3, rel_path="ok.txt", content_bytes=b"ok")
        self.assertEqual((self.root / "ok.txt").read_bytes(), b"ok")

    def test_cross_coordinator_and_subprocess_epoch_takeover_fences_stale_token(self):
        c1 = FencedEpochCoordinator(journal_dir=self.jdir)
        c1.set_initial_token("w", "c1", 1)
        c1.write_file(self.root, self.jdir, intent_id=None, work_ref="w", claim_id="c1", epoch=1, rel_path="out.txt", content_bytes=b"v1")
        c2 = FencedEpochCoordinator(journal_dir=self.jdir)
        with self.assertRaises(FencingError) as init_ctx:
            c2.set_initial_token("w", "c2", 1)
        self.assertEqual(init_ctx.exception.code, "epoch_already_initialized")
        rogue = FencedEpochCoordinator()
        rogue.set_initial_token("w", "cr", 99)
        before_intents = (self.jdir / "intents.json").read_bytes()
        before_out = (self.root / "out.txt").read_bytes()
        with self.assertRaises(FencingError) as rogue_ctx:
            rogue.write_file(self.root, self.jdir, intent_id=None, work_ref="w", claim_id="cr", epoch=99, rel_path="out.txt", content_bytes=b"rogue")
        self.assertEqual(rogue_ctx.exception.code, "late_output_rejected")
        self.assertEqual((self.jdir / "intents.json").read_bytes(), before_intents)
        self.assertEqual((self.root / "out.txt").read_bytes(), before_out)
        self.assertEqual(c2.advance_epoch("w", "c2", qualified_stop_proven=True), 2)
        self.assertEqual(c1.active_token("w"), ("c2", 2))
        c2.write_file(self.root, self.jdir, intent_id=None, work_ref="w", claim_id="c2", epoch=2, rel_path="out.txt", content_bytes=b"v2")
        j_after_c2 = (self.jdir / "intents.json").read_bytes()
        with self.assertRaises(FencingError) as stale_c1_ctx:
            c1.write_file(self.root, self.jdir, intent_id=None, work_ref="w", claim_id="c1", epoch=1, rel_path="out.txt", content_bytes=b"stale-c1")
        self.assertEqual(stale_c1_ctx.exception.code, "late_output_rejected")
        self.assertEqual((self.jdir / "intents.json").read_bytes(), j_after_c2)
        self.assertEqual((self.root / "out.txt").read_bytes(), b"v2")
        subprocess.run([sys.executable, "-c", TAKEOVER_CHILD_CODE, str(self.root), str(self.jdir), "w"], env=dict(os.environ), check=True, timeout=60)
        j_after_child = (self.jdir / "intents.json").read_bytes()
        with self.assertRaises(FencingError) as stale_c2_ctx:
            c2.write_file(self.root, self.jdir, intent_id=None, work_ref="w", claim_id="c2", epoch=2, rel_path="out.txt", content_bytes=b"stale-c2")
        self.assertEqual(stale_c2_ctx.exception.code, "late_output_rejected")
        self.assertEqual((self.jdir / "intents.json").read_bytes(), j_after_child)
        self.assertEqual((self.root / "out.txt").read_bytes(), b"v3-proc")

    def test_existing_votes_sharing_normalized_profile_id_require_replacement(self):
        existing = {"REVIEW-SPEC": {"verdict": "PASS", "origin_family": "fam_1", "actor_id": "act_1", "session_id": "ses_1", "profile_id": "prof-dup"}, "REVIEW-QUALITY": {"verdict": "PASS", "origin_family": "fam_2", "actor_id": "act_2", "session_id": "ses_2", "profile_id": "  prof-dup  "}}
        candidates = [self._candidate(i, f"prof-{i}") for i in range(10, 30)]
        candidates.append(self._candidate(99, " prof-dup "))
        quorum = replacer.select_audit_quorum(candidates, {}, existing_counted_votes=existing)
        self.assertEqual(quorum["REVIEW-SPEC"]["profile_id"], "prof-dup")
        replacement = quorum["REVIEW-QUALITY"]
        self.assertNotEqual(replacement["profile_id"], "prof-dup")
        self.assertIn(replacement["profile_id"], {f"prof-{i}" for i in range(10, 30)})
        self.assertEqual(len({vote["profile_id"] for vote in quorum.values()}), 3)
        self.assertNotEqual(replacement["origin_family"], "fam_1")

    def test_tainted_profile_id_excluded_in_eligibility_and_quorum_selection(self):
        tainted = dict(self._candidate(50, "  author-x  "), actor_id="clean_actor", session_id="clean_sess")
        eligible = replacer.is_candidate_eligible(tainted, "REVIEW-SPEC", tainted_actors={"author-x"})
        self.assertEqual(eligible, (False, "tainted_author_origin"))
        pool = [tainted] + [self._candidate(i, f"prof-{i}") for i in range(1, 4)]
        quorum = replacer.select_audit_quorum(pool, {"actors": {"author-x"}})
        self.assertEqual(len(quorum), 3)
        for seat in quorum.values():
            self.assertNotIn("author-x", {str(seat.get("profile_id", "")).strip(), str(seat.get("actor_id", "")).strip()})
            self.assertIn(seat.get("profile_id"), {f"prof-{i}" for i in range(1, 4)})

    def test_raising_on_epoch_bound_callback_still_binds_single_journal(self):
        j2 = pathlib.Path(self._tmp.name) / "journal2"
        j2.mkdir()
        sc = {"worktree_id": "wt1", "worktree_root": str(self.root), "write_set": ["cb.txt"], "profile_id": "p1", "backend_pool_id": "pool1"}
        u = FencedEpochCoordinator()
        u.set_initial_token("stage_cb", "c1", 1, claim_scope=sc)
        with self.assertRaises(RuntimeError):
            fencing.fenced_write_file(
                self.root, self.jdir, intent_id=None, work_ref="stage_cb",
                claim_id="c1", epoch=1, rel_path="cb.txt", content_bytes=b"v1",
                active_token_getter=u.active_token,
                on_epoch_bound=lambda _j: (_ for _ in ()).throw(RuntimeError("cb_boom")))
        self.assertEqual(
            FencedEpochCoordinator(journal_dir=self.jdir).active_token("stage_cb"),
            ("c1", 1))
        with self.assertRaises(FencingError) as ctx:
            u.write_file(self.root, j2, intent_id=None, work_ref="stage_cb",
                         claim_id="c1", epoch=1, rel_path="cb.txt",
                         content_bytes=b"v2")
        self.assertEqual(ctx.exception.code, "journal_authority_mismatch")
        self.assertFalse((j2 / "epochs.json").exists())
        u.revoke_token("stage_cb", qualified_stop_proven=True)
        self.assertIsNone(
            FencedEpochCoordinator(journal_dir=self.jdir).active_token("stage_cb"))
        self.assertEqual(
            FencedEpochCoordinator(journal_dir=self.jdir).reserve_next_inactive_epoch(
                "stage_peer", "cp", claim_scope=sc),
            1)


if __name__ == "__main__":
    unittest.main()
