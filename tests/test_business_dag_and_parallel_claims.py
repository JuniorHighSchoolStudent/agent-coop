"""Tests for business-DAG waves, gates and remediation."""

import os
import shutil
import tempfile
import threading
import time
import unittest

from agent_coop.business_dag_orchestrator import BusinessDagOrchestrator, OrchestrationError
from agent_coop.disjoint_writeset_claims import ClaimConflictError
from agent_coop.fenced_workspace_commit import FencingError
SEATS = ("REVIEW-SPEC", "REVIEW-QUALITY", "SUP")
_STAGE_SEEDS = (("stage_core", "core_architecture", "src/core.py"), ("stage_util", "domain_module", "src/util.py"),
                ("stage_app", "adapter_integration", "src/app.py"))
_SPEC_FILES = {sid: path for sid, _, path in _STAGE_SEEDS}
_WRITE_SEEDS = (("exec-e1", "pool_1", "fam_e1", "tier_e1"), ("exec-e2", "pool_2", "fam_e2", "tier_e2"), ("exec-e3", "pool_3", "fam_e3", "tier_e3"))
_AUDIT_SEEDS = (("aud-a1", "pool_1", "fam_a1"), ("aud-a2", "pool_2", "fam_a2"), ("aud-a3", "pool_3", "fam_a3"), ("aud-a4", "pool_4", "fam_a4"))
_COLLIDE_SEEDS = (("stage:alpha", "wt_1", ["src/a.py", "src/b.py"]), ("stage/alpha", "wt_2", ["src/c.py"]))
def _ref(tag, char):
    return {"artifact_id": tag, "sha256": char * 64}
def _workflow():
    seeds = (("stage_core", "slot_core", (), "core", ["cov-1"]), ("stage_util", "slot_util", (), "util", []),
             ("stage_app", "slot_app", ("stage_core", "stage_util"), "app", []))
    stages = [{"id": sid, "slot": slot, "depends_on": list(deps), "coverage_ids": cov, "input_contract_refs": [_ref("in-" + tag, "b")],
               "output_contract_refs": [_ref("out-" + tag, "c")]} for sid, slot, deps, tag, cov in seeds]
    coverage = [{"coverage_id": "cov-1", "contract_ref": _ref("req", "a"), "required_stage_ids": ["stage_core"]}]
    return {"schema": "stage-contracts/1", "workflow_id": "wf-1", "revision": 1, "stages": stages,
            "workflow_bindings": {"slot_core": "role_core", "slot_util": "role_util", "slot_app": "role_app"}, "coverage_requirements": coverage}
def _serial_workflow():
    workflow = _workflow()
    workflow["stages"][1]["depends_on"] = ["stage_core"]
    return workflow
def _roles():
    return {name: {"contract_ref": _ref("rc-" + name, "d"), "profile_ref": _ref("pc-" + name, "e"), "requires": [], "independent_from": []}
            for name in ("role_core", "role_util", "role_app")}
def _specs(root):
    specs = {}
    for sid, trait, path in _STAGE_SEEDS:
        wt_root = os.path.join(root, "MixedWT_" + sid)
        os.makedirs(wt_root, exist_ok=True)
        specs[sid] = {"task_trait": trait, "write_set": [path], "worktree_id": "wt_" + sid, "worktree_root": wt_root, "input_digest": "in-" + sid,
                      "policy_digest": "pol-" + sid, "decision_gate_required": sid != "stage_util"}
    return specs
def _candidate(pid, pool, family, tier, permission, evidence):
    return {"profile_id": pid, "runtime_id": "rt-" + pid, "model_id": "mdl-" + pid, "permission_set_id": permission, "origin_family": family,
            "backend_pool_id": pool, "tier": tier, "evidence_tier": evidence, "handshake_passed": True, "available": True,
            "quota_exhausted": False, "expires_at": 5000, "credit_multiplier": 0.2}
def _candidates():
    writes = [_candidate(p, pool, fam, tier, "verified_isolated_worktree_write", "verified_isolated_write") for p, pool, fam, tier in _WRITE_SEEDS]
    audits = [_candidate(p, pool, fam, "tier_s", "readonly_zero_shell_zero_write", "verified_readonly_invocation") for p, pool, fam in _AUDIT_SEEDS]
    return writes, audits
def _pool_free_candidates():
    writes, audits = _candidates()
    execs = [dict(writes[0], profile_id="exec-solo", runtime_id="rt_exec_only", backend_pool_id=None, account_group_id=None, origin_family="fam_solo")]
    return execs, audits[:3]
class _StubPoolTracker:
    def __init__(self, limit=2):
        self.limit, self.successes, self.rate_limits = limit, [], []
    def effective_limits(self, pool_ids=(), *, now_ts, active_in_flight=None):
        return {pool: max(0, self.limit - (active_in_flight or {}).get(pool, 0)) for pool in sorted(pool_ids)}
    def record_success(self, pool_id, *, now_ts):
        self.successes.append((pool_id, now_ts))
    def record_rate_limit(self, pool_id, *, now_ts, hard_pause=False):
        self.rate_limits.append((pool_id, now_ts, hard_pause))
def _code(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except (ClaimConflictError, OrchestrationError) as exc:
        return exc.code
    return "ok"
def _partial_update_asserts(testcase, orch, sid):
    testcase.assertEqual(_code(orch.requeue_stage_for_remediation, sid, new_input_digest="in-partial", new_policy_digest="unknown"), "invalid_stage_spec_field")
    testcase.assertEqual(orch.stage_status(sid), "verification_failed")
    testcase.assertEqual(orch._stages[sid]["input_digest"], "in-" + sid)
    testcase.assertEqual(orch._stages[sid]["quorum"].expected_input_digest, "in-" + sid)
    testcase.assertIn("MixedWT_" + sid, orch._stages[sid]["worktree_root"])
def _new_dag(root, workflow=None):
    tracker = _StubPoolTracker()
    orch = BusinessDagOrchestrator(workflow or _workflow(), _roles(), _specs(root), pool_tracker=tracker, global_max_parallel=4)
    return orch, tracker
def _audit_pass(testcase, orch, sid, assigned):
    for seat in SEATS:
        if orch.stage_status(sid) not in ("verified_awaiting_audit", "changes_requested"):
            break
        vote = {"seat": seat, "verdict": "PASS", "origin_family": assigned[seat]["origin_family"], "actor_id": assigned[seat]["profile_id"],
                "session_id": "session:" + seat, "input_digest": "in-" + sid, "policy_digest": "pol-" + sid}
        result = orch.record_audit_vote(sid, vote)
        testcase.assertIn(result["status"], ("verified_awaiting_audit", "awaiting_decision_gate", "accepted", "changes_requested"))
    return orch.stage_status(sid)
def _close_stage(testcase, orch, item, root):
    sid = item["stage_id"]
    orch.commit_stage_files(sid, {_SPEC_FILES[sid]: b"payload-bytes"}, journal_dir=os.path.join(root, "journal"))
    testcase.assertEqual(orch.finish_execution_and_verify(sid, verification_passed=True, qualified_stop_proven=True, now_ts=1100), "verified_awaiting_audit")
    status = _audit_pass(testcase, orch, sid, item["planned_audit_assignments"])
    if status == "awaiting_decision_gate":
        with testcase.assertRaises(OrchestrationError) as tainted:
            orch.resolve_decision_gate(sid, actor_id="author-chair", actor_origin_family=item["exec_profile"]["origin_family"], approved=True)
        testcase.assertEqual(tainted.exception.code, "tainted_gate_approver")
        orch.resolve_decision_gate(sid, actor_id="independent-chair", actor_origin_family="fam_gate", approved=True)
    testcase.assertEqual(orch.stage_status(sid), "accepted")
def _intent_ids(node):
    if isinstance(node, str):
        return [node]
    if isinstance(node, (list, tuple, set)):
        return [i for item in node for i in _intent_ids(item)]
    keys = [k for k in ("intent_ids", "intent_id") if k in node] or [k for k in node if "intent" in str(k).lower()] if isinstance(node, dict) else []
    return [i for k in keys for i in _intent_ids(node[k])]
def _collide_fixture(root):
    stages = [{"id": sid, "slot": "slot_" + wid, "depends_on": [], "coverage_ids": ["cov-1"] if sid == "stage:alpha" else [], "input_contract_refs": [_ref("in-" + wid, "b")],
               "output_contract_refs": [_ref("out-" + wid, "c")]} for sid, wid, _files in _COLLIDE_SEEDS]
    workflow = {"schema": "stage-contracts/1", "workflow_id": "wf-collide", "revision": 1, "stages": stages,
                "workflow_bindings": {"slot_wt_1": "role_wt_1", "slot_wt_2": "role_wt_2"}, "coverage_requirements": [{"coverage_id": "cov-1", "contract_ref": _ref("req", "a"), "required_stage_ids": ["stage:alpha"]}]}
    roles = {name: {"contract_ref": _ref("rc-" + name, "d"), "profile_ref": _ref("pc-" + name, "e"), "requires": [], "independent_from": []}
             for name in ("role_wt_1", "role_wt_2")}
    specs = {sid: {"task_trait": "domain_module", "write_set": list(files), "worktree_id": wid, "worktree_root": os.path.join(root, wid),
                   "input_digest": "in-" + wid, "policy_digest": "pol-" + wid, "decision_gate_required": False} for sid, wid, files in _COLLIDE_SEEDS}
    for sid, wid, _files in _COLLIDE_SEEDS:
        os.makedirs(os.path.join(root, wid), exist_ok=True)
    return workflow, roles, specs, os.path.join(root, "shared_journal")
def _assert_atomic_release_and_revoke(testcase, orch2, specs, journal, claim):
    released_evt, caught, box = threading.Event(), [], {}
    orig_release = orch2.claim_manager.release_claim
    def wrapped_release(*a, **kw):
        res = orig_release(*a, **kw)
        released_evt.set()
        def _write():
            released_evt.wait(1.0)
            try:
                orch2.fencing.write_file(specs["stage:alpha"]["worktree_root"], journal, intent_id=None,
                                         work_ref="stage:alpha", claim_id=claim["claim_id"], epoch=claim["epoch"],
                                         rel_path="src/a.py", content_bytes=b"race-late")
            except FencingError as exc:
                caught.append(exc)
        box["writer"] = threading.Thread(target=_write, daemon=True)
        box["writer"].start()
        time.sleep(0.03)
        return res
    orch2.claim_manager.release_claim = wrapped_release
    try:
        status = orch2.finish_execution_and_verify("stage:alpha", verification_passed=True, qualified_stop_proven=True, now_ts=1100)
    finally:
        orch2.claim_manager.release_claim = orig_release
    box["writer"].join(2.0)
    testcase.assertEqual(status, "verified_awaiting_audit")
    testcase.assertEqual([exc.code for exc in caught], ["late_output_rejected"])
    with open(os.path.join(specs["stage:alpha"]["worktree_root"], "src/a.py"), "rb") as handle:
        testcase.assertEqual(handle.read(), b"fresh-orch")
class BusinessDagParallelClaimsTest(unittest.TestCase):
    def setUp(self):
        self._root = tempfile.mkdtemp(prefix="coop-dag-")
    def tearDown(self):
        shutil.rmtree(self._root, ignore_errors=True)
    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_same_pool_limit_two_admits_two_and_defers_third(self):
        workflow = _workflow()
        workflow["stages"][2]["depends_on"] = []
        orch = _new_dag(self._root, workflow)[0]
        writes, audits = _candidates()
        seeds = (("exec-e1", "tier_e1", "fam_e1"), ("exec-e2", "tier_e2", "fam_e2"), ("exec-e3", "tier_e2", "fam_e3"))
        shared = [dict(writes[0], profile_id=p, runtime_id="rt_" + p, tier=t, origin_family=f, backend_pool_id="pool_shared") for p, t, f in seeds]
        wave = orch.dispatch_ready_wave(shared + audits, now_ts=1000)
        self.assertEqual([i["stage_id"] for i in wave["dispatched"]], ["stage_core", "stage_util"])
        self.assertEqual(wave["deferred"], {"stage_app": "pool_concurrency_busy"})
        self.assertEqual(orch.claim_manager.active_pool_counts(), {"pool_shared": 2})
    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_parallel_business_dag_waves_and_decision_gate(self):
        orch, tracker = _new_dag(self._root)
        writes, audits = _candidates()
        all_cands = writes + audits
        journal = os.path.join(self._root, "journal")
        self.assertEqual(orch.stage_status("stage_app"), "pending")
        wave = orch.dispatch_ready_wave(all_cands, now_ts=1000)
        self.assertEqual([i["stage_id"] for i in wave["dispatched"]], ["stage_core", "stage_util"])
        self.assertEqual(wave["deferred"], {"stage_app": "dependency_pending"})
        core, util = wave["dispatched"]
        self.assertEqual(orch.stage_status("stage_core"), "claimed_running")
        families = [core["planned_audit_assignments"][seat]["origin_family"] for seat in SEATS]
        self.assertEqual(len(set(families)), 3)
        self.assertNotIn(core["exec_profile"]["origin_family"], families)
        self.assertEqual(_code(orch.commit_stage_files, "stage_core", {"src/leak.py": b"bad"}, journal_dir=journal), "undeclared_write_path")
        self.assertEqual(orch.dispatch_ready_wave(all_cands, now_ts=1020)["dispatched"], [])
        _close_stage(self, orch, core, self._root)
        _close_stage(self, orch, util, self._root)
        later = orch.dispatch_ready_wave(all_cands, now_ts=1040)
        self.assertEqual([i["stage_id"] for i in later["dispatched"]], ["stage_app"])
        self.assertEqual(later["deferred"], {})
        _close_stage(self, orch, later["dispatched"][0], self._root)
        self.assertTrue(orch.is_workflow_complete())
        self.assertEqual(orch.pending_decision_gates(), [])
        self.assertEqual(len(tracker.successes), 3)
    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_rate_limit_requeue_and_audit_failover(self):
        orch, tracker = _new_dag(self._root)
        writes, audits = _candidates()
        all_cands = writes + audits
        journal = os.path.join(self._root, "journal")
        item = orch.dispatch_ready_wave(all_cands, now_ts=1000)["dispatched"][0]
        sid = item["stage_id"]
        self.assertEqual(_code(orch.commit_stage_files, "stage_app", {"src/app.py": b"x"}, journal_dir=journal), "stage_not_running")
        orch.commit_stage_files(sid, {_SPEC_FILES[sid]: b"first-attempt"}, journal_dir=journal)
        self.assertEqual(orch.finish_execution_and_verify(sid, verification_passed=False, qualified_stop_proven=True, now_ts=1200, rate_limited=True, hard_pause=True), "pending")
        self.assertEqual(orch.stage_status(sid), "pending")
        self.assertEqual(tracker.rate_limits[-1][1:], (1200, True))
        self.assertEqual([c["work_ref"] for c in orch.claim_manager.active_claims()], ["stage_util"])
        retry = [i for i in orch.dispatch_ready_wave(all_cands, now_ts=1300)["dispatched"] if i["stage_id"] == sid]
        self.assertEqual(len(retry), 1)
        self.assertEqual(retry[0]["claim"]["epoch"], 2)
        self.assertIsInstance(orch.failover_audit_quorum(sid, audits, now_ts=1350), dict)
        orch.commit_stage_files(sid, {_SPEC_FILES[sid]: b"second-attempt"}, journal_dir=journal)
        self.assertEqual(orch.finish_execution_and_verify(sid, verification_passed=True, qualified_stop_proven=True, now_ts=1400), "verified_awaiting_audit")
        self.assertEqual(_audit_pass(self, orch, sid, retry[0]["planned_audit_assignments"]), "awaiting_decision_gate")
        self.assertEqual(orch.pending_decision_gates(), [sid])
        self.assertEqual(orch.resolve_decision_gate(sid, actor_id="independent-chair", actor_origin_family="fam_gate", approved=True), "accepted")
        self.assertEqual(orch.stage_status(sid), "accepted")
    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_runtime_id_pool_fallback_and_tainted_actor_gate(self):
        orch = _new_dag(self._root, _serial_workflow())[0]
        execs, audits = _pool_free_candidates()
        journal = os.path.join(self._root, "journal")
        item = [i for i in orch.dispatch_ready_wave(execs + audits, now_ts=1000)["dispatched"] if i["stage_id"] == "stage_core"][0]
        sid = item["stage_id"]
        self.assertEqual((item["exec_profile"]["runtime_id"], item["exec_profile"]["backend_pool_id"]), ("rt_exec_only", "rt_exec_only"))
        self.assertEqual(BusinessDagOrchestrator._pool_of({"runtime_id": "rt_raw_only"}), "rt_raw_only")
        orch.commit_stage_files(sid, {_SPEC_FILES[sid]: b"payload"}, journal_dir=journal)
        self.assertEqual(orch.finish_execution_and_verify(sid, verification_passed=True, qualified_stop_proven=True, now_ts=1100), "verified_awaiting_audit")
        self.assertEqual(_audit_pass(self, orch, sid, item["planned_audit_assignments"]), "awaiting_decision_gate")
        for actor_id, family in (("independent-chair", "fam_solo"), ("exec-solo", "fam_clean")):
            with self.assertRaises(OrchestrationError) as rejected:
                orch.resolve_decision_gate(sid, actor_id=actor_id, actor_origin_family=family, approved=True)
            self.assertEqual(rejected.exception.code, "tainted_gate_approver")
        self.assertEqual(orch.resolve_decision_gate(sid, actor_id="fresh-chair", actor_origin_family="fam_fresh", approved=True), "accepted")
        self.assertEqual(orch.stage_status(sid), "accepted")
    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_remediation_from_failed_verify_and_changes_requested(self):
        orch = _new_dag(self._root, _serial_workflow())[0]
        writes, audits = _candidates()
        all_cands, journal = writes + audits, os.path.join(self._root, "journal")
        self.assertEqual(_code(orch.requeue_stage_for_remediation, "stage_core"), "stage_not_remediable")
        e1 = orch.dispatch_ready_wave(all_cands, now_ts=1000)["dispatched"][0]
        sid = e1["stage_id"]
        self.assertEqual(e1["claim"]["epoch"], 1)
        orch.commit_stage_files(sid, {_SPEC_FILES[sid]: b"r1"}, journal_dir=journal)
        self.assertEqual(orch.finish_execution_and_verify(sid, verification_passed=False, qualified_stop_proven=True, now_ts=1050), "verification_failed")
        _partial_update_asserts(self, orch, sid)
        self.assertEqual(orch.requeue_stage_for_remediation(sid, new_input_digest="in-r2"), "pending")
        e2 = orch.dispatch_ready_wave(all_cands, now_ts=1100)["dispatched"][0]
        self.assertEqual(e2["claim"]["epoch"], 2)
        orch.commit_stage_files(sid, {_SPEC_FILES[sid]: b"r2"}, journal_dir=journal)
        self.assertEqual(orch.finish_execution_and_verify(sid, verification_passed=True, qualified_stop_proven=True, now_ts=1150), "verified_awaiting_audit")
        a1 = e2["planned_audit_assignments"][SEATS[0]]
        res = orch.record_audit_vote(sid, {"seat": SEATS[0], "verdict": "CHANGES_REQUESTED", "origin_family": a1["origin_family"], "actor_id": a1["profile_id"],
                                           "session_id": "s-r2", "input_digest": "in-r2", "policy_digest": "pol-" + sid}, finding_ids_opened=("FIND-1",))
        self.assertEqual((res["status"], res["open_findings"]), ("changes_requested", ["FIND-1"]))
        self.assertEqual(orch.requeue_stage_for_remediation(sid, new_input_digest="in-r3"), "pending")
        e3 = orch.dispatch_ready_wave(all_cands, now_ts=1200)["dispatched"][0]
        self.assertEqual(e3["claim"]["epoch"], 3)
        self.assertNotIn(e1["exec_profile"]["origin_family"], {e3["planned_audit_assignments"][s]["origin_family"] for s in SEATS})
        orch.commit_stage_files(sid, {_SPEC_FILES[sid]: b"r3"}, journal_dir=journal)
        self.assertEqual(orch.finish_execution_and_verify(sid, verification_passed=True, qualified_stop_proven=True, now_ts=1250), "verified_awaiting_audit")
        for idx, seat in enumerate(SEATS):
            a = e3["planned_audit_assignments"][seat]
            vote = {"seat": seat, "verdict": "PASS", "origin_family": a["origin_family"], "actor_id": a["profile_id"], "session_id": "s-r3-" + seat, "input_digest": "in-r3", "policy_digest": "pol-" + sid}
            orch.record_audit_vote(sid, vote, finding_ids_closed=("FIND-1",) if idx == 0 else ())
        self.assertEqual(orch.stage_status(sid), "awaiting_decision_gate")
        self.assertEqual(orch.resolve_decision_gate(sid, actor_id="chair-r3", actor_origin_family="fam_gate", approved=True), "accepted")
    @unittest.skipUnless(os.name == "nt", "NTFS fencing")
    def test_repeated_commits_and_colliding_sanitized_stage_ids_share_journal(self):
        workflow, roles, specs, journal = _collide_fixture(self._root)
        orch = BusinessDagOrchestrator(workflow, roles, specs, pool_tracker=_StubPoolTracker(), global_max_parallel=4, journal_dir=journal)
        writes, audits = _candidates()
        wave = orch.dispatch_ready_wave(writes + audits, now_ts=1000)
        self.assertEqual(sorted(i["stage_id"] for i in wave["dispatched"]), ["stage/alpha", "stage:alpha"])
        receipts = [orch.commit_stage_files("stage:alpha", payload, journal_dir=journal)
                    for payload in ({"src/a.py": b"one"}, {"src/b.py": b"two"}, {"src/a.py": b"one-v2"})]
        receipts.append(orch.commit_stage_files("stage/alpha", {"src/c.py": b"three"}, journal_dir=journal))
        ids = [i for receipt in receipts for i in _intent_ids(receipt)]
        self.assertEqual((len(ids), len(set(ids))), (4, 4))
        on_disk = (("wt_1", "src/a.py", b"one-v2"), ("wt_1", "src/b.py", b"two"), ("wt_2", "src/c.py", b"three"))
        for wid, rel, data in on_disk:
            with open(os.path.join(self._root, wid, rel), "rb") as handle:
                self.assertEqual(handle.read(), data)
        rogue = BusinessDagOrchestrator(workflow, roles, specs, pool_tracker=_StubPoolTracker(), global_max_parallel=4)
        rogue_claim = [i["claim"] for i in rogue.dispatch_ready_wave(writes + audits, now_ts=1000)["dispatched"] if i["stage_id"] == "stage:alpha"][0]
        self.assertEqual(rogue_claim["epoch"], 1)
        with self.assertRaises(FencingError) as fenced:
            rogue.commit_stage_files("stage:alpha", {"src/a.py": b"rogue"}, journal_dir=journal)
        self.assertEqual(fenced.exception.code, "late_output_rejected")
        self.assertEqual(orch.finish_execution_and_verify("stage:alpha", verification_passed=True, qualified_stop_proven=True, now_ts=1050), "verified_awaiting_audit")
        orch2 = BusinessDagOrchestrator(workflow, roles, specs, pool_tracker=_StubPoolTracker(), global_max_parallel=4, journal_dir=journal)
        claim = [i["claim"] for i in orch2.dispatch_ready_wave(writes + audits, now_ts=1000)["dispatched"] if i["stage_id"] == "stage:alpha"][0]
        self.assertEqual(claim["epoch"], 2)
        fresh = orch2.commit_stage_files("stage:alpha", {"src/a.py": b"fresh-orch"}, journal_dir=journal)
        self.assertNotIn(fresh[0]["intent_id"], set(ids))
        with open(os.path.join(self._root, "wt_1", "src/a.py"), "rb") as handle:
            self.assertEqual(handle.read(), b"fresh-orch")
        _assert_atomic_release_and_revoke(self, orch2, specs, journal, claim)
        self.assertIsNone(orch2.fencing.active_token("stage:alpha"))
