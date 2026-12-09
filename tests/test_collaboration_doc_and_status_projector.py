import copy
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "component"))

from agent_coop.collaboration_doc_governance import (
    DocGovernanceError,
    audit_design_arch_roadmap_alignment,
    evaluate_doc_update_gate,
    stage_governed_doc_successor,
)
from agent_coop.collaboration_status_projector import (
    project_collaboration_and_roadmap_status,
    render_markdown_status_projection,
)
from agent_coop.headless_subprocess_watchdog import run_watched_headless_subprocess
from agent_coop.live_capability_scanner import AdaptivePoolConcurrencyTracker


def item(name, deps=(), coverage="full_item"):
    return {"roadmap_item_id": name, "work_ref": "work-" + name,
            "requirement": "initial", "coverage": coverage, "depends_on": list(deps)}


def proof():
    return {"author_families": ["family-alpha"],
            "reviewer_families": ["family-beta", "family-gamma", "family-delta"],
            "supervisor_families": ["family-epsilon", "family-zeta"],
            "backend_pools": ["pool-alpha", "pool-beta"],
            "coordinator_code_bytes": 0, "coordinator_votes": 0}


def capability(name="first", coverage="bounded_component", stage="bounded_overlay_accepted"):
    return {"capability_id": "cap-" + name, "arch_layer": "layer<one>",
            "roadmap_item_id": name, "work_ref": "work-" + name,
            "component_modules": ["component.py"], "design_refs": ["design.md"],
            "coverage": coverage, "maturity_stage": stage,
            "merged_to_main": stage in ("merged_to_main", "released"),
            "released": stage == "released", "collaboration_proof": proof()}


def digest_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def pin_for(ref):
    return {"pin_owner_id": "owner", "path": ref["path"], "sha256": ref["sha256"],
            "exit_condition": "finish review"}


class CollaborationDocAndStatusProjectorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.design = Path(self.temp.name) / "design.md"
        self.status = Path(self.temp.name) / "status.md"
        self.design.write_text("design", encoding="utf-8")
        self.status.write_text("status", encoding="utf-8")
        self.refs = {"design": {"path": str(self.design), "sha256": digest_file(self.design)},
                     "status": {"path": str(self.status), "sha256": digest_file(self.status)}}
        self.items = [item("first"), item("second", ["first"])]
        self.caps = [capability()]
        self.sections = [{"section_id": "overview", "title": "Overview", "summary": "Update"}]

    def assert_error(self, code, function, *args, **kwargs):
        with self.assertRaises(DocGovernanceError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)

    def project(self, **changes):
        args = {"project_id": "project", "recorded_at": "2026-01-01",
                "capabilities": self.caps, "roadmap_items": self.items, "doc_refs": self.refs}
        args.update(changes)
        return project_collaboration_and_roadmap_status(**args)

    def stage(self, gate, migration=None):
        return stage_governed_doc_successor(
            doc_slot="design", current_ref=self.refs["design"],
            proposed_sections=self.sections, gate_report=gate, roadmap_migration=migration)

    def assert_quorum_failure(self, changes):
        cap = capability()
        cap["collaboration_proof"].update(changes)
        audit = audit_design_arch_roadmap_alignment([cap], roadmap_items=self.items)
        self.assertFalse(audit["aligned"])
        self.assertIn("quorum_or_independence_unproven", [v["code"] for v in audit["violations"]])

    def test_windows_case_and_slash_aliased_pins_block_in_place_and_detect_drift(self):
        pin = pin_for(self.refs["design"])
        if os.name == "nt":
            pin["path"] = pin["path"].swapcase().replace("\\", "/")
        gate = evaluate_doc_update_gate(self.refs, active_pins=[pin])
        self.assertEqual(gate["slots"]["design"]["decision"], "in_place_blocked_stage_successor")
        self.assertEqual(gate["slots"]["status"]["decision"], "direct_fenced_update_allowed")
        self.assertIs(gate["all_pins_intact"], True)
        mismatch = dict(self.refs["design"], sha256="0" * 64)
        self.assert_error("gate_ref_mismatch", stage_governed_doc_successor,
                          doc_slot="design", current_ref=mismatch,
                          proposed_sections=self.sections, gate_report=gate)
        self.design.write_text("changed", encoding="utf-8")
        self.assertIs(evaluate_doc_update_gate(self.refs, active_pins=[pin])["all_pins_intact"], False)
        self.assert_error("active_pin_drift_detected", self.project, active_pins=[pin])

    def test_staged_doc_successor_enforces_roadmap_prefix_acyclicity_and_tamper_check(self):
        gate = evaluate_doc_update_gate(self.refs)
        proposed = copy.deepcopy(self.items) + [item("third", ["second"])]
        proposed[0]["requirement"] = "refined"
        migration = {"previous_items": self.items, "proposed_items": proposed}
        staged = self.stage(gate, migration)
        self.assertEqual(staged["roadmap_proposed_items"], proposed)
        other = copy.deepcopy(migration)
        other["proposed_items"][0]["requirement"] = "another refinement"
        self.assertNotEqual(staged["proposal_digest"], self.stage(gate, other)["proposal_digest"])
        cases = [("roadmap_item_removed", self.items[:1]),
                 ("roadmap_item_reordered", list(reversed(self.items))),
                 ("roadmap_item_replaced", [self.items[0], item("second")]),
                 ("cyclic_roadmap_dependency", [item("first", ["second"]), item("second", ["first"])])]
        for code, bad in cases:
            with self.subTest(code=code):
                self.assert_error(code, self.stage, gate,
                                  {"previous_items": self.items, "proposed_items": bad})
        staged["roadmap_proposed_items"][0]["requirement"] = "tampered"
        self.assert_error("invalid_staged_successors", self.project, staged_successors=[staged])

    def test_alignment_audit_rejects_self_review_overlap_and_quorum_shortfall(self):
        changes = [{"coordinator_code_bytes": 1}, {"coordinator_votes": 1},
                   {"reviewer_families": ["family-alpha", "family-beta", "family-gamma"]},
                   {"supervisor_families": ["family-alpha", "family-zeta"]},
                   {"supervisor_families": ["family-beta", "family-zeta"]},
                   {"reviewer_families": ["family-beta", "family-gamma"]},
                   {"supervisor_families": ["family-epsilon"]},
                   {"reviewer_families": [" FAMILY-ALPHA ", "family-beta", "family-gamma"]},
                   {"reviewer_families": ["family-beta", " FAMILY-BETA ", "family-gamma"]}]
        for change in changes:
            with self.subTest(change=change):
                self.assert_quorum_failure(change)
        for key in ("reviewer_families", "backend_pools"):
            with self.subTest(key=key):
                cap = capability()
                cap["collaboration_proof"][key] = ["unknown"]
                self.assert_error("invalid_capabilities", audit_design_arch_roadmap_alignment,
                                  [cap], roadmap_items=self.items)

    def test_alignment_audit_rejects_maturity_merge_release_and_full_slice_conflation(self):
        cases = [(capability(), {"merged_to_main": True}, "premature_main_merge_claim"),
                 (capability(), {"released": True}, "premature_release_claim"),
                 (capability(), {"claims_full_slice_accepted": True}, "bounded_component_overclaim"),
                 (capability(stage="merged_to_main"), {"merged_to_main": False}, "premature_main_merge_claim"),
                 (capability(stage="released"), {"released": False}, "premature_release_claim")]
        for cap, change, code in cases:
            with self.subTest(change=change, stage=cap["maturity_stage"]):
                cap.update(change)
                audit = audit_design_arch_roadmap_alignment([cap], roadmap_items=self.items)
                self.assertFalse(audit["aligned"])
                self.assertIn(code, [v["code"] for v in audit["violations"]])

    def test_deterministic_status_projection_digest_and_bounded_component_cap(self):
        inactive = {"blocker_id": "old", "owner": "owner", "exit_condition": "done", "active": False}
        first = self.project(open_blockers=[inactive])
        second = self.project(open_blockers=[inactive])
        self.assertEqual(first["projection_digest"], second["projection_digest"])
        self.assertRegex(first["projection_digest"], r"^[0-9a-f]{64}$")
        self.assertEqual(first["open_blockers"], [])
        self.assertEqual([x["status"] for x in first["roadmap_projection"]],
                         ["component_accepted", "pending"])
        accepted = capability(coverage="full_item", stage="merged_to_main")
        ready = self.project(capabilities=[accepted])
        self.assertEqual([x["status"] for x in ready["roadmap_projection"]], ["accepted", "ready"])
        blocked = {"blocker_id": "hold", "owner": "owner", "exit_condition": "resolve",
                   "roadmap_item_id": "first"}
        held = self.project(capabilities=[accepted], open_blockers=[blocked])
        self.assertEqual(held["roadmap_projection"][1]["status"], "pending")

    def test_markdown_renderer_emits_valid_mermaid_tables_and_pin_governance(self):
        projection = self.project(active_pins=[pin_for(self.refs["design"])])
        rendered = render_markdown_status_projection(projection)
        for text in ("```mermaid", "flowchart LR", "in_place_blocked_stage_successor",
                     "component_accepted", "| --- |", "layer(one)"):
            self.assertIn(text, rendered)
        self.assertNotIn("&lt;", rendered)
        self.assertNotIn("&gt;", rendered)
        self.assert_error("invalid_projection_payload", render_markdown_status_projection, {"schema": "wrong"})
        tampered = copy.deepcopy(projection)
        tampered["project_id"] = "changed"
        self.assert_error("invalid_projection_payload", render_markdown_status_projection, tampered)
        partial = copy.deepcopy(projection)
        del partial["architecture_layers"]
        body = {key: value for key, value in partial.items() if key != "projection_digest"}
        encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        partial["projection_digest"] = hashlib.sha256(encoded).hexdigest()
        self.assert_error("invalid_projection_payload", render_markdown_status_projection, partial)

    def test_pool_concurrency_and_watchdog_telemetry_aggregation(self):
        pool = {"backend_pool_id": "pool-alpha", "adaptive_limit": 2,
                "ceiling": 4, "hard_paused": False}
        runs = [{"status": "wall_timed_out", "qualified_stop_proven": True},
                {"status": "idle_stalled", "qualified_stop_proven": True},
                {"status": "completed", "qualified_stop_proven": True}]
        summary = self.project(pool_states=[pool], watchdog_invocations=runs)["multi_agent_collaboration"]
        self.assertEqual(summary["watchdog_summary"]["timed_out_or_stalled_count"], 2)
        self.assertEqual(summary["watchdog_summary"]["completed_count"], 1)
        self.assertTrue(summary["watchdog_summary"]["all_stop_proven"])
        self.assertEqual(summary["pool_concurrency"], [pool])
        self.assertFalse(self.project()["multi_agent_collaboration"]["watchdog_summary"]["all_stop_proven"])
        for limit in (5, True, 0):
            with self.subTest(limit=limit):
                self.assert_error("invalid_pool_states", self.project,
                                  pool_states=[dict(pool, adaptive_limit=limit)])
        self.assert_error("invalid_pool_states", self.project, pool_states=[pool, dict(pool)])
        paused = dict(pool, adaptive_limit=0, hard_paused=True)
        self.assertEqual(self.project(pool_states=[paused])["multi_agent_collaboration"]["pool_concurrency"], [paused])
        self.assert_error("invalid_pool_states", self.project, pool_states=[dict(paused, ceiling=0)])
        self.assert_error("invalid_watchdog_invocations", self.project,
                          watchdog_invocations=[{"status": "completed", "qualified_stop_proven": "false"}])

    def test_end_to_end_live_watchdog_discovery_to_status_projection(self):
        result = run_watched_headless_subprocess(
            [sys.executable, "-c", "print('ok')"], wall_timeout_sec=5.0, idle_timeout_sec=3.0)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["qualified_stop_proven"])
        self.assertEqual(result["returncode"], 0)
        self.assertGreaterEqual(result["elapsed_sec"], 0)
        tracker = AdaptivePoolConcurrencyTracker({"pool-alpha": 8}, default_limit=4)
        limit = tracker.record_success("pool-alpha", now_ts=100)
        pin = pin_for(self.refs["design"])
        gate = evaluate_doc_update_gate(self.refs, active_pins=[pin])
        staged = self.stage(gate, {"previous_items": self.items, "proposed_items": self.items})
        projection = self.project(
            active_pins=[pin], staged_successors=[staged],
            pool_states=[{"backend_pool_id": "pool-alpha", "adaptive_limit": limit,
                          "ceiling": 8, "hard_paused": False}],
            watchdog_invocations=[{"status": result["status"],
                                   "qualified_stop_proven": result["qualified_stop_proven"]}])
        self.assertEqual(projection["doc_governance"]["staged_successor_digests"], [staged["proposal_digest"]])
        self.assertEqual(projection["multi_agent_collaboration"]["watchdog_summary"]["completed_count"], 1)
        self.assertIn("component_accepted", render_markdown_status_projection(projection))

    def test_unreferenced_pin_drift_and_missing_unpinned_document(self):
        extra = Path(self.temp.name) / "extra_pinned.md"
        extra.write_text("original", encoding="utf-8")
        pin = pin_for({"path": str(extra), "sha256": digest_file(extra)})
        gate = evaluate_doc_update_gate(self.refs, active_pins=[pin])
        self.assertIs(gate["all_pins_intact"], True)
        self.assertEqual(gate["unreferenced_drifted_pins"], ())
        self.assertTrue(self.project(active_pins=[pin])["doc_governance"]["all_pins_intact"])
        extra.write_text("changed", encoding="utf-8")
        for state in ("mutated", "deleted"):
            with self.subTest(state=state):
                if state == "deleted":
                    extra.unlink()
                gate = evaluate_doc_update_gate(self.refs, active_pins=[pin])
                self.assertIs(gate["all_pins_intact"], False)
                self.assertEqual(gate["unreferenced_drifted_pins"], (str(extra),))
                self.assert_error("active_pin_drift_detected", self.project, active_pins=[pin])
        self.status.unlink()
        gate = evaluate_doc_update_gate(self.refs)
        self.assertIs(gate["slots"]["status"]["ref_drift"], True)
        self.assert_error("gate_ref_mismatch", stage_governed_doc_successor,
                          doc_slot="status", current_ref=self.refs["status"],
                          proposed_sections=self.sections, gate_report=gate)


if __name__ == "__main__":
    unittest.main()
