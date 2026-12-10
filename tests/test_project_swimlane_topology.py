"""项目业务泳道拓扑：工作流、架构分层与仓库目录发现。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_coop.project_swimlane_topology import (
    PROJECT_SWIMLANE_TOPOLOGY_SCHEMA,
    ProjectSwimlaneError,
    build_project_swimlane_topology,
    validate_swimlane_declarations,
)


def _business_lanes() -> list[dict]:
    return [
        {"id": "ui", "label": "Storefront UI"},
        {"id": "orders", "label": "Order Service"},
        {"id": "inventory", "label": "Inventory DB"},
        {"id": "qa", "label": "QA Release Gate"},
    ]


def _business_stages() -> list[dict]:
    specs = (
        ("catalog", "ui", "frontend", []),
        ("checkout", "orders", "backend", ["catalog"]),
        ("stock", "inventory", "database", ["checkout"]),
        ("release", "qa", "security", ["stock"]),
    )
    return [
        {"id": stage_id, "lane_id": lane_id, "kind": kind, "title": stage_id, "depends_on": deps}
        for stage_id, lane_id, kind, deps in specs
    ]


def _assert_business_chain(test: unittest.TestCase, topo: dict) -> None:
    test.assertEqual(topo["schema"], PROJECT_SWIMLANE_TOPOLOGY_SCHEMA)
    test.assertEqual([lane["label"] for lane in topo["lanes"]], [
        "Storefront UI", "Order Service", "Inventory DB", "QA Release Gate",
    ])
    cols = {node["id"]: node["col"] for node in topo["nodes"]}
    test.assertEqual(cols, {"catalog": 0, "checkout": 1, "stock": 2, "release": 3})
    test.assertEqual(topo["max_col"], 3)
    test.assertEqual([phase["label"] for phase in topo["phases"]], ["Wave 0", "Wave 1", "Wave 2", "Wave 3"])
    test.assertTrue(topo["edges"])
    test.assertTrue(all(edge["cross_lane"] is True for edge in topo["edges"]))
    test.assertEqual(topo["cross_lane_edge_count"], len(topo["edges"]))


def _roadmap_snapshot(blockers: list) -> dict:
    return {
        "project_id": "shop",
        "architecture_layers": [
            {"arch_layer": "Storefront Experience", "capability_ids": ["catalog", "cart"]},
            {"arch_layer": "Commerce API", "capability_ids": ["orders", "pricing"]},
        ],
        "roadmap_projection": [
            {"roadmap_item_id": "SLICE-API", "capability_ids": ["orders"], "depends_on": ["SLICE-UI"],
             "status": "pending", "requirement": "ship orders"},
            {"roadmap_item_id": "SLICE-UI", "capability_ids": ["catalog"], "depends_on": [],
             "status": "ready", "requirement": "catalog page"},
            {"roadmap_item_id": "NOTE", "capability_ids": [], "depends_on": [], "requirement": "unscoped"},
            {"roadmap_item_id": "NOTE-2", "capability_ids": [], "depends_on": [], "requirement": "also unscoped"},
        ],
        "open_blockers": blockers,
    }


class ProjectSwimlaneTopologyTest(unittest.TestCase):
    def test_explicit_workflow_file_business_chain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "coordination"
            folder.mkdir()
            payload = {"schema": "project-business-workflow/1", "swimlanes": _business_lanes(), "workflow_stages": _business_stages()}
            (folder / "project-workflow.json").write_text(json.dumps(payload), encoding="utf-8")
            snap = {"project_id": "store", "config_view": {"effective": {"swimlanes": [{"id": "x", "label": "Other"}]}}}
            topo = build_project_swimlane_topology(root, snap)
        self.assertEqual(topo["topology_source"], "explicit_workflow_file")
        self.assertEqual(topo["project_id"], "store")
        _assert_business_chain(self, topo)

    def test_git_workflow_file_business_chain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / ".git" / "agent-coop"
            folder.mkdir(parents=True)
            payload = {"swimlanes": _business_lanes(), "workflow_stages": _business_stages()}
            (folder / "project-workflow.json").write_text(json.dumps(payload), encoding="utf-8")
            topo = build_project_swimlane_topology(root, {"project_id": "store"})
        self.assertEqual(topo["topology_source"], "explicit_workflow_file")
        _assert_business_chain(self, topo)

    def test_config_swimlanes_business_chain(self) -> None:
        snap = {"project_id": "store", "config_view": {"effective": {
            "swimlanes": _business_lanes(), "workflow_stages": _business_stages(),
        }}}
        with tempfile.TemporaryDirectory() as tmp:
            topo = build_project_swimlane_topology(tmp, snap)
        self.assertEqual(topo["topology_source"], "project_config_swimlanes")
        self.assertEqual(topo["project_id"], "store")
        _assert_business_chain(self, topo)

    def test_rejects_cycles_and_unknown_lane(self) -> None:
        lanes = _business_lanes()
        cycle = [
            {"id": "a", "lane_id": "ui", "depends_on": ["b"]},
            {"id": "b", "lane_id": "orders", "depends_on": ["a"]},
        ]
        with self.assertRaises(ProjectSwimlaneError) as caught:
            validate_swimlane_declarations(lanes, cycle)
        self.assertEqual(caught.exception.code, "cyclic_stage_dependency")
        unknown = [{"id": "a", "lane_id": "missing", "depends_on": []}]
        with self.assertRaises(ProjectSwimlaneError) as caught:
            validate_swimlane_declarations(lanes, unknown)
        self.assertEqual(caught.exception.code, "unknown_stage_swimlane")

    def test_empty_swimlanes_follow_stage_order(self) -> None:
        stages = [
            {"id": "db", "lane_id": "Inventory DB", "depends_on": []},
            {"id": "api", "lane_id": "Order Service", "depends_on": ["db"]},
        ]
        lanes, normalized = validate_swimlane_declarations([], stages)
        self.assertEqual([lane["label"] for lane in lanes], ["Inventory DB", "Order Service"])
        self.assertEqual([lane["variant"] for lane in lanes], ["normal", "normal"])
        self.assertEqual(normalized[1]["depends_on"], ["db"])
        self.assertEqual(normalized[0]["kind"], "backend")

    def test_roadmap_layers_omit_empty_blockers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            topo = build_project_swimlane_topology(tmp, _roadmap_snapshot([]))
        labels = [lane["label"] for lane in topo["lanes"]]
        by_label = {lane["label"]: lane["id"] for lane in topo["lanes"]}
        lanes = {node["id"]: node["lane_id"] for node in topo["nodes"]}
        backlog = by_label["Project Backlog & Foundation"]
        rows = [node["row"] for node in topo["nodes"] if node["lane_id"] == backlog]
        self.assertEqual(topo["topology_source"], "project_layers_and_roadmap")
        self.assertEqual(labels, ["Storefront Experience", "Commerce API", "Project Backlog & Foundation"])
        self.assertEqual(lanes["SLICE-UI"], by_label["Storefront Experience"])
        self.assertEqual(lanes["SLICE-API"], by_label["Commerce API"])
        self.assertEqual(sorted(rows), [0, 1])
        self.assertNotIn("Active Project Blockers", labels)
        self.assertTrue(all(edge["cross_lane"] for edge in topo["edges"] if edge["to"] == "SLICE-API"))

    def test_open_blockers_append_exception_lane(self) -> None:
        blockers = [{"blocker_id": "HOLD-1", "roadmap_item_id": "SLICE-API", "exit_condition": "clear stock", "active": True}]
        with tempfile.TemporaryDirectory() as tmp:
            topo = build_project_swimlane_topology(tmp, _roadmap_snapshot(blockers))
        self.assertEqual(topo["lanes"][-1]["id"], "open_blockers")
        self.assertEqual(topo["lanes"][-1]["label"], "Active Project Blockers")
        self.assertEqual(topo["lanes"][-1]["variant"], "exception")
        node = next(item for item in topo["nodes"] if item["id"] == "HOLD-1")
        edge = next(item for item in topo["edges"] if item["to"] == "HOLD-1")
        self.assertEqual(node["depends_on"], ["SLICE-API"])
        self.assertEqual(node["sublabel"], "clear stock")
        self.assertEqual((edge["kind"], edge["dashed"], edge["cross_lane"]), ("rework", True, True))

    def test_discovers_repository_business_domains(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in ("migrations", "services/billing", "apps/portal", "tests", "node_modules/pkg", "coordination/notes"):
                (root / rel).mkdir(parents=True)
            (root / ".git").mkdir()
            snap = {"project_id": "shop", "config_view": {"effective": {"gate_commands": [["pytest"]]}}}
            topo = build_project_swimlane_topology(root, snap)
        labels = [lane["label"] for lane in topo["lanes"]]
        by_title = {node["title"]: node for node in topo["nodes"]}
        self.assertEqual(topo["topology_source"], "discovered_repo_domains")
        self.assertEqual(topo["project_id"], "shop")
        for name in ("migrations", "billing", "portal", "tests"):
            self.assertIn(name, labels)
        self.assertTrue(any(label.endswith(" verification") for label in labels))
        self.assertNotIn("pkg", labels)
        self.assertNotIn("notes", labels)
        self.assertEqual([by_title[name]["col"] for name in ("migrations", "billing", "portal", "tests", "pytest")], [0, 1, 2, 3, 3])
        self.assertEqual(by_title["billing"]["depends_on"], ["migrations"])
        self.assertEqual(by_title["portal"]["depends_on"], ["services/billing"])
        self.assertEqual(by_title["pytest"]["depends_on"], ["apps/portal"])
        self.assertGreater(topo["cross_lane_edge_count"], 0)
        self.assertTrue(all(edge["cross_lane"] for edge in topo["edges"]))


if __name__ == "__main__":
    unittest.main()
