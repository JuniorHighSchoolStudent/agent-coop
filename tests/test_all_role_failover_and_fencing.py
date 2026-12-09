"""Failover, cross-family quorum and fenced-write regression tests."""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from agent_coop import audit_quorum_replacer as replacer
from agent_coop import capability_discovery_allocator as allocator
from agent_coop import family_quorum_policy as policy
from agent_coop import fenced_workspace_commit as fencing
from agent_coop import preflight_probe_builder as preflight
from tests import fixtures_quorum_tiers as fx

INPUT_DIGEST, POLICY_DIGEST = "digest-input-1", "digest-policy-1"
NO_TAINT = {"families": frozenset(), "actors": frozenset(), "sessions": frozenset()}
WRITE_PERMISSION = "verified_isolated_worktree_write"
AUDIT_PERMISSION = "readonly_zero_shell_zero_write"

class _Token:
    def __init__(self, first, second=None):
        self.first, self.second, self.calls = first, second, 0

    def __call__(self, work_ref):
        self.calls += 1
        return self.first if self.second is None or self.calls == 1 else self.second

def _vote(vote_id, seat, family, actor_id, session_id, closed_ids):
    return fx.make_vote(vote_id=vote_id, seat=seat, origin_family=family, actor_id=actor_id,
                        session_id=session_id, verdict="PASS", input_digest=INPUT_DIGEST,
                        policy_digest=POLICY_DIGEST, closed_finding_ids=closed_ids)

def _exec_candidate(profile_id, family, tier, evidence="verified_isolated_write"):
    return fx.make_candidate(profile_id=profile_id, origin_family=family, tier=tier,
                             permission_set_id=WRITE_PERMISSION, evidence_tier=evidence,
                             available=True, quota_exhausted=False, handshake_passed=True,
                             expires_at=2000, credit_multiplier=0.5)

def _audit_candidate(profile_id, family):
    return fx.make_candidate(profile_id=profile_id, origin_family=family, tier="tier_s",
                             permission_set_id=AUDIT_PERMISSION,
                             evidence_tier="verified_readonly_invocation", available=True,
                             quota_exhausted=False, handshake_passed=True, expires_at=2000,
                             credit_multiplier=0.5)

def _stale_intent():
    return {"intent_id": "i-old", "claim_id": "c1", "epoch": 1, "rel_path": "shared.txt",
            "pre_sha256": None, "target_sha256": "0" * 64, "backup_file": None,
            "status": "prepared"}

class ExecTierEligibilityTest(unittest.TestCase):
    def test_upward_tier_compatibility(self):
        for role, floor in replacer.ROLE_TO_EXEC_TIER.items():
            for tier, weight in replacer.EXEC_TIERS.items():
                candidate = _exec_candidate("p", "family_alpha", tier)
                ok, reason = replacer.is_candidate_eligible(candidate, role)
                self.assertEqual(ok, weight >= replacer.EXEC_TIERS[floor])
                if not ok:
                    self.assertEqual(reason, "capability_insufficient")

    def test_unverified_write_evidence_is_rejected(self):
        for evidence in ("observed_catalog", "verified_readonly_invocation"):
            candidate = _exec_candidate("p", "family_alpha", "tier_e1", evidence)
            result = replacer.is_candidate_eligible(candidate, "EXEC-E1")
            self.assertEqual(result, (False, "write_isolation_unverified"))

    def test_hardened_permission_quota_and_role_rejections(self):
        wrong = _exec_candidate("p", "family_alpha", "tier_e1")
        wrong["permission_set_id"] = "isolated_write"
        self.assertEqual(replacer.is_candidate_eligible(wrong, "EXEC-E1"),
                         (False, "write_isolation_unverified"))
        unknown_quota = _exec_candidate("q", "family_alpha", "tier_e1")
        unknown_quota["quota_exhausted"] = None
        result = replacer.is_candidate_eligible(unknown_quota, "EXEC-E1")
        self.assertEqual(result, (False, "quota_exhausted"))
        unknown_role = _exec_candidate("r", "family_alpha", "tier_e1")
        self.assertEqual(replacer.is_candidate_eligible(unknown_role, "EXEC-E9"),
                         (False, "unknown_role_slot"))

class AuditQuorumSelectionTest(unittest.TestCase):
    def test_fills_three_distinct_untainted_families(self):
        candidates = [_audit_candidate(pid, fam) for pid, fam in (
            ("p1", "family_alpha"), ("p2", "family_beta"),
            ("p3", "family_gamma"), ("p4", "family_delta"))]
        selected = replacer.select_audit_quorum(candidates, NO_TAINT)
        self.assertEqual(sorted(selected), sorted(policy.AUDIT_SEATS))
        families = {record["origin_family"] for record in selected.values()}
        self.assertEqual(len(families), 3)

    def test_holds_when_under_three_untainted_families(self):
        candidates = [_audit_candidate("p1", "family_alpha"),
                      _audit_candidate("p2", "family_beta"),
                      _audit_candidate("p3", "family_gamma")]
        tainted = dict(NO_TAINT, families=frozenset({"family_gamma"}))
        with self.assertRaises(replacer.QuorumHoldError) as ctx:
            replacer.select_audit_quorum(candidates, tainted)
        self.assertEqual(ctx.exception.code, "cross_family_quorum_unavailable")

    def test_tainted_existing_counted_votes_are_excluded(self):
        candidates = [_audit_candidate("p1", "family_alpha"),
                      _audit_candidate("p2", "family_beta"),
                      _audit_candidate("p3", "family_gamma")]
        tainted = dict(NO_TAINT, families=frozenset({"family_gamma"}))
        counted = {"SUP": _vote("v-gamma", "SUP", "family_gamma", "actor-3", "sess-3", ())}
        with self.assertRaises(replacer.QuorumHoldError) as ctx:
            replacer.select_audit_quorum(candidates, tainted, existing_counted_votes=counted)
        self.assertEqual(ctx.exception.code, "cross_family_quorum_unavailable")

    def test_end_to_end_probe_allocate_select(self):
        tier = "tier_s"
        def _packaged(pid, fam):
            cls = preflight.classify_probe_outcome(
                auth_ok=True, handshake_rc=0,
                readonly_invocation_rc=(0 if tier == "tier_s" else None),
                isolated_write_rc=(0 if tier != "tier_s" else None),
                executable_sha256="a" * 64, raw_output_sha256="b" * 64,
                account_group_id="grp-1", exact_model_id=f"m-{pid}",
                permission_set_id=AUDIT_PERMISSION)
            return preflight.build_verified_profile_record(
                profile_id=pid, runtime_id="rt-1", runtime_version="1.0",
                executable_sha256="a" * 64, origin_family=fam,
                exact_model_id=f"m-{pid}", account_group_id="grp-1",
                permission_set_id=AUDIT_PERMISSION, tier=tier, credit_multiplier=0.5,
                recorded_at=1000, ttl_seconds=600, launch_argv=("rt-1", "--ro"),
                raw_output_sha256="b" * 64, classification=cls)
        built = [_packaged(pid, fam) for pid, fam in (("p1", "family_alpha"),
                                                      ("p2", "family_beta"),
                                                      ("p3", "family_gamma"))]
        topology = allocator.allocate_diverse_topology(built, exec_roles=())
        self.assertEqual(topology["distinct_family_count"], 3)
        selected = replacer.select_audit_quorum(
            list(topology["audit_assignments"].values()), NO_TAINT)
        self.assertEqual(sorted(selected), sorted(policy.AUDIT_SEATS))
        families = {record["origin_family"] for record in selected.values()}
        self.assertEqual(len(families), 3)

class TaintAndVoteAtomicTest(unittest.TestCase):
    def test_tainted_origins_merge_is_monotonic(self):
        prior = {"families": frozenset({"family_gamma"}), "actors": frozenset({"actor-9"}),
                 "sessions": frozenset({"sess-9"})}
        merged = policy.compute_tainted_origins(
            [fx.make_author_attempt(origin_family="family_beta", actor_id="actor-1",
                                    session_id="sess-1")], prior_tainted=prior)
        self.assertTrue({"family_beta", "family_gamma"} <= merged["families"])
        self.assertTrue({"actor-1", "actor-9"} <= merged["actors"])
        self.assertTrue({"sess-1", "sess-9"} <= merged["sessions"])

    def test_actor_and_session_taint_blocks_late_vote(self):
        tainted = policy.compute_tainted_origins([
            fx.make_author_attempt(origin_family="family_alpha", actor_id="actor-1",
                                   session_id="sess-1"),
            fx.make_author_attempt(origin_family="family_beta", actor_id="actor-1",
                                   session_id="sess-2")])
        self.assertIn("actor-1", tainted["actors"])
        self.assertIn("sess-2", tainted["sessions"])
        late = _vote("v-late", "SUP", "family_gamma", "actor-1", "sess-3", ())
        ok, reason = policy.validate_vote_submission(late, tainted, [], INPUT_DIGEST,
                                                     POLICY_DIGEST)
        self.assertFalse(ok)
        self.assertEqual(reason, "tainted_author_origin")

    def test_submit_vote_atomic_rejects_duplicate_seat(self):
        lock, recorded = threading.Lock(), []
        first = _vote("v1", "SUP", "family_alpha", "actor-1", "sess-1", ())
        accepted, _ = policy.submit_vote_atomic(
            lock, lambda: NO_TAINT, recorded, first, INPUT_DIGEST, POLICY_DIGEST)
        self.assertTrue(accepted)
        duplicate = _vote("v2", "SUP", "family_beta", "actor-2", "sess-2", ())
        rejected = policy.submit_vote_atomic(
            lock, lambda: NO_TAINT, recorded, duplicate, INPUT_DIGEST, POLICY_DIGEST)
        self.assertEqual(rejected, (False, "duplicate_seat_vote"))

    def test_conflicting_duplicate_seat_retires_stale_vote(self):
        stale = _vote("v1", "SUP", "family_alpha", "actor-1", "sess-1", ())
        stale["policy_digest"] = "digest-policy-stale"
        fresh = _vote("v2", "SUP", "family_alpha", "actor-2", "sess-2", ())
        state = policy.revalidate_quorum_state([stale, fresh], [], NO_TAINT, INPUT_DIGEST,
                                               POLICY_DIGEST, [])
        self.assertIn("v1", [vote["vote_id"] for vote in state["retired_votes"]])

    def test_inter_claim_collision_invalidates_both(self):
        claims = [fx.make_inflight_claim(claim_id=cid, seat="SUP", origin_family="family_alpha",
                                         session_id="sess-7", occupancy="held")
                  for cid in ("cl-1", "cl-2")]
        state = policy.revalidate_quorum_state([], claims, NO_TAINT, INPUT_DIGEST,
                                               POLICY_DIGEST, [])
        self.assertEqual(state["invalidated_claim_ids"], ["cl-1", "cl-2"])
        cross = [fx.make_inflight_claim(claim_id=cid, seat=seat, origin_family="family_alpha",
                                        session_id="sess-7", occupancy="held")
                 for cid, seat in (("cl-3", "REVIEW-SPEC"), ("cl-4", "REVIEW-QUALITY"))]
        state = policy.revalidate_quorum_state([], cross, NO_TAINT, INPUT_DIGEST,
                                               POLICY_DIGEST, [])
        self.assertEqual(state["invalidated_claim_ids"], ["cl-3", "cl-4"])

class FencedWriteTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, True)
        self.work = self.base / "worktree"
        self.work.mkdir()
        self.journal = self.base / "journal"
        self.journal.mkdir()

    @staticmethod
    def _drop_junction(junc):
        try:
            os.rmdir(junc)
        except OSError:
            pass

    def _write(self, intent_id, content, getter, fault_hook=None, rel_path="out.txt",
               epoch=1, commit_lock=None):
        return fencing.fenced_write_file(
            self.work, self.journal, intent_id=intent_id, work_ref="work-1", claim_id="c1",
            epoch=epoch, rel_path=rel_path, content_bytes=content,
            active_token_getter=getter, fault_hook=fault_hook, commit_lock=commit_lock)

    def _inject_stale_intent(self):
        path = self.journal / "intents.json"
        intents = json.loads(path.read_text(encoding="utf-8"))
        intents["i-old"] = dict(_stale_intent(), worktree_key=fencing._wt_key(self.work))
        path.write_text(json.dumps(intents), encoding="utf-8")

    def test_bad_rel_paths_including_windows_forms_rejected(self):
        for bad in ("", ".", "..", "../escape.txt", "a\\b.txt", "/abs.txt",
                    "C:bad.txt", "CON.txt"):
            with self.assertRaises(fencing.FencingError) as ctx:
                fencing.verify_no_reparse_chain(self.work, bad)
            self.assertIn(ctx.exception.code, ("invalid_rel_path", "reserved_device_name"))

    def test_ntfs_junction_escape_rejected(self):
        if os.name != "nt":
            self.skipTest("requires windows ntfs junction support")
        outside = self.base / "outside"
        outside.mkdir()
        junc = self.work / "junc"
        subprocess.run(["cmd", "/c", "mklink", "/J", str(junc), str(outside)],
                       check=True, capture_output=True)
        self.addCleanup(self._drop_junction, junc)
        with self.assertRaises(fencing.FencingError) as ctx:
            self._write("i-junc", b"escaped", _Token(("c1", 1)), None, "junc/escape.txt")
        self.assertEqual(ctx.exception.code, "reparse_or_symlink_detected")
        self.assertEqual(sorted(p.name for p in outside.iterdir()), [])

    def test_corrupt_intent_journal_rejected(self):
        (self.journal / "intents.json").write_text("{not-json", encoding="utf-8")
        with self.assertRaises(fencing.FencingError) as ctx:
            fencing.reconcile_write_intents(self.work, self.journal, committed_epochs_by_claim={})
        self.assertEqual(ctx.exception.code, "corrupt_intent_journal")

    def test_shared_commit_lock_is_honored(self):
        self._write("i-lock", b"locked", _Token(("c1", 1)), None, "locked.txt",
                    commit_lock=threading.Lock())
        self.assertEqual((self.work / "locked.txt").read_bytes(), b"locked")

    def test_superseded_epoch_leaves_newer_commit_intact(self):
        self._write("i-new", b"epoch2", _Token(("c1", 2)), None, "shared.txt", epoch=2)
        self._inject_stale_intent()
        actions = fencing.reconcile_write_intents(
            self.work, self.journal, committed_epochs_by_claim={"c1": 2})
        self.assertIn("superseded_left_newer_intact", [a["action"] for a in actions])
        self.assertEqual((self.work / "shared.txt").read_bytes(), b"epoch2")

if __name__ == "__main__":
    unittest.main()
