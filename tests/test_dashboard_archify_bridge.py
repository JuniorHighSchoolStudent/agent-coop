"""仪表快照到 Archify 多泳道 workflow 的桥接测试。"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from agent_coop.dashboard_archify_bridge import (
    ARCHIFY_WORKFLOW_SCHEMA_VERSION,
    build_archify_workflow_spec,
    discover_archify_renderer,
    render_archify_workflow_html,
)

_FAKE_RENDERER = (
    "import pathlib, sys\n"
    "pathlib.Path(sys.argv[2]).write_text('<html><body><svg></svg></body></html>', encoding='utf-8')\n"
)
_LONG_LANE = "1. RuntimeAdapter & Cross-User Capability Discovery"

_SHOP = (
    ("ui", "Storefront UI", "checkout", "frontend"),
    ("api", "Order API", "orders", "backend"),
    ("db", "Ledger DB", "ledger", "database"),
)

_PIPE = (
    ("in", "Ingestion", "intake", "external"),
    ("tf", "Transform", "reshape", "backend"),
    ("wh", "Warehouse", "store", "database"),
    ("qa", "Quality Gate", "audit", "security"),
)


def _chain(project_id: str, rows: tuple) -> dict:
    lanes, stages, previous = [], [], None
    for lane_id, label, stage_id, kind in rows:
        lanes.append({"id": lane_id, "label": label, "variant": "normal"})
        stages.append({
            "id": stage_id, "lane_id": lane_id, "title": stage_id, "kind": kind,
            "depends_on": [previous] if previous else [],
        })
        previous = stage_id
    effective = {"project_id": project_id, "swimlanes": lanes, "workflow_stages": stages}
    return {"project_id": project_id, "config_view": {"effective": effective}}


def _parallel() -> dict:
    lanes = [
        {"id": "work", "label": "Parallel Work", "variant": "normal"},
        {"id": "gate", "label": "Merge Gate", "variant": "normal"},
    ]
    stages = [
        {"id": "left", "lane_id": "work", "title": "Left Job", "kind": "backend", "depends_on": []},
        {"id": "right", "lane_id": "work", "title": "Right Job", "kind": "backend", "depends_on": []},
        {"id": "join", "lane_id": "gate", "title": "Join", "kind": "security", "depends_on": ["left", "right"]},
    ]
    effective = {"project_id": "parallel-cell", "swimlanes": lanes, "workflow_stages": stages}
    return {"project_id": "parallel-cell", "config_view": {"effective": effective}}


def _labels(spec: dict) -> list[str]:
    return [lane["label"] for lane in spec["lanes"]]


def _idle_snapshot(active: int) -> dict:
    nodes = [
        {"id": "run", "lane_id": "core", "label": "Run Stage", "sublabel": "阶" * 45, "status": "running", "kind": "backend", "col": 0},
        {"id": "rdy", "lane_id": "core", "label": "Ready Stage", "status": "ready", "kind": "backend", "col": 1},
        {"id": "acc", "lane_id": "core", "label": "Accepted Stage", "status": "component_accepted", "kind": "security", "col": 2},
    ]
    topo = {
        "project_id": "idle-cell", "topology_source": "project_config_swimlanes", "max_col": 2,
        "cross_lane_edge_count": 0, "edges": [], "nodes": nodes,
        "lanes": [{"id": "core", "label": _LONG_LANE, "variant": "normal"}],
    }
    state = "idle" if active == 0 else "running"
    tel = {"active_count": active, "execution_state": state}
    return {"project_id": "idle-cell", "swimlane_topology": topo, "dev_execution_telemetry": tel}


class DashboardArchifyBridgeTest(unittest.TestCase):
    def test_custom_projects_emit_their_own_lane_counts(self) -> None:
        shop = build_archify_workflow_spec(_chain("shop", _SHOP))
        pipe = build_archify_workflow_spec(_chain("pipeline", _PIPE))
        self.assertEqual(shop["schema_version"], ARCHIFY_WORKFLOW_SCHEMA_VERSION)
        self.assertEqual(shop["diagram_type"], "workflow")
        self.assertEqual(pipe["diagram_type"], "workflow")
        self.assertEqual(_labels(shop), ["Storefront UI", "Order API", "Ledger DB"])
        self.assertEqual(_labels(pipe), ["Ingestion", "Transform", "Warehouse", "Quality Gate"])
        self.assertEqual(len(shop["lanes"]), 3)
        self.assertEqual(len(pipe["lanes"]), 4)
        self.assertNotEqual(len(shop["lanes"]), 5)
        self.assertEqual(len(shop["edges"]), 2)
        self.assertEqual(len(pipe["edges"]), 3)

    def test_parallel_cell_nodes_carry_distinct_y_offsets(self) -> None:
        spec = build_archify_workflow_spec(_parallel())
        placed = [node for node in spec["nodes"] if "yOffset" in node]
        cells = {(node["lane"], node["col"]) for node in placed}
        self.assertEqual(len(spec["lanes"]), 2)
        self.assertEqual(len(placed), 2)
        self.assertEqual(len(cells), 1)
        self.assertNotEqual(placed[0]["yOffset"], placed[1]["yOffset"])

    def test_missing_renderer_stays_unavailable(self) -> None:
        missing = Path(tempfile.gettempdir()) / "missing-archify-workflow-renderer.mjs"
        result = render_archify_workflow_html(_chain("shop", _SHOP), renderer_path=missing)
        self.assertFalse(result["available"])
        self.assertFalse(result["rendered"])
        self.assertFalse(result["cached"])
        self.assertIsNone(result["html"])
        self.assertEqual(result["reason"], "archify_renderer_unavailable")
        self.assertEqual(_labels(result["spec"]), ["Storefront UI", "Order API", "Ledger DB"])

    def test_fake_renderer_compiles_then_reuses_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "fake-renderer.py"
            script.write_text(_FAKE_RENDERER, encoding="utf-8")
            kwargs = {
                "cache_dir": root / "cache", "renderer_path": script, "node_executable": sys.executable,
            }
            snap = _chain("shop", _SHOP)
            first = render_archify_workflow_html(snap, **kwargs)
            self.assertTrue(first["available"])
            self.assertTrue(first["rendered"])
            self.assertFalse(first["cached"])
            self.assertIn("<svg", first["html"])
            second = render_archify_workflow_html(snap, **kwargs)
            self.assertTrue(second["rendered"])
            self.assertTrue(second["cached"])
            self.assertEqual(second["html"], first["html"])

    def test_real_renderer_compiles_business_and_parallel_dags(self) -> None:
        if discover_archify_renderer() is None or not shutil.which("node"):
            self.skipTest("archify workflow renderer or node is absent")
        for snap in (_chain("shop", _SHOP), _parallel()):
            with tempfile.TemporaryDirectory() as tmp:
                result = render_archify_workflow_html(snap, cache_dir=Path(tmp), timeout_sec=40.0)
            self.assertTrue(result["rendered"], result.get("detail", result["reason"]))
            self.assertTrue(result["available"])
            self.assertIn("<svg", result["html"])

    def _render_fake(self, snap: dict, root: Path) -> str:
        root.mkdir(parents=True, exist_ok=True)
        script = root / "fake-renderer.py"
        script.write_text(_FAKE_RENDERER, encoding="utf-8")
        kwargs = {"cache_dir": root / "cache", "renderer_path": script, "node_executable": sys.executable}
        first = render_archify_workflow_html(snap, **kwargs)
        second = render_archify_workflow_html(snap, **kwargs)
        self.assertTrue(first["rendered"], first.get("detail", first["reason"]))
        self.assertTrue(second["cached"])
        self.assertEqual(second["html"], first["html"])
        return first["html"] or ""

    def test_idle_snapshot_suppresses_running_state_compacts_lanes_and_sets_still_motion(self) -> None:
        snap = _idle_snapshot(0)
        spec = build_archify_workflow_spec(snap)
        label = spec["lanes"][0]["label"]
        self.assertEqual(label, "RuntimeAdapter &…")
        self.assertNotIn("1. ", label)
        self.assertLessEqual(len(label), 26)
        self.assertTrue(all(100 <= node["width"] <= 176 for node in spec["nodes"]))
        self.assertEqual(len(spec["nodes"][0]["sublabel"]), 22)
        self.assertEqual([node.get("tag") for node in spec["nodes"]], ["idle", "ready · idle", "accepted"])
        self.assertEqual(spec["cards"][2]["items"], ["idle (0 running)", "motion still"])
        live = build_archify_workflow_spec(_idle_snapshot(2))
        self.assertEqual(live["nodes"][0]["tag"], "running")
        self.assertEqual(live["cards"][2]["dot"], "emerald")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            still_html = self._render_fake(snap, root / "still")
            live_html = self._render_fake(_idle_snapshot(2), root / "live")
        self.assertIn('data-motion="still"', still_html)
        self.assertIn('data-coop-idle-motion="1"', still_html)
        self.assertNotIn('data-motion="still"', live_html)
        self.assertNotIn("data-coop-idle-motion", live_html)

    def test_dashboard_svg_client_layout_and_idle_edge_flow_contract(self) -> None:
        from agent_coop.dashboard_snapshot_service import build_dashboard_snapshot
        from agent_coop.dashboard_swimlane_client import get_dashboard_client_js
        script = get_dashboard_client_js()
        for marker in ("gutter = 148", "colW = 272", "w: 182", "ready · idle", "graph.activeTasks > 0"):
            self.assertIn(marker, script)
        self.assertNotIn("gutter = 300", script)
        if discover_archify_renderer() is None or not shutil.which("node"):
            return
        snap = build_dashboard_snapshot(Path(__file__).resolve().parent.parent)
        with tempfile.TemporaryDirectory() as tmp:
            result = render_archify_workflow_html(snap, cache_dir=Path(tmp), timeout_sec=40.0)
        self.assertTrue(result["rendered"], result.get("detail", result["reason"]))
        self.assertIn('data-motion="still"', result["html"])


if __name__ == "__main__":
    unittest.main()
