"""仪表快照到 Archify 多泳道 workflow 的桥接测试。"""

from __future__ import annotations

import os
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

_MAIN_PATH = [
    "layered_cfg", "cas_preview", "diverse_alloc", "wave_dag", "watched_exec",
    "wal_freeze", "four_review", "dual_sup", "docs_verify", "main_merge", "sse_live",
]
_FAKE_RENDERER = (
    "import pathlib, sys\n"
    "pathlib.Path(sys.argv[2]).write_text('<html><svg></svg></html>', encoding='utf-8')\n"
)


def _snapshot() -> dict:
    return {
        "project_id": "sample-repo",
        "config_view": {"effective": {"mode": "enforce", "project_id": "other-repo"}},
        "pools": [
            {"backend_pool_id": "pool-alpha", "usage_weight": 6.0, "allowed": True},
            {"backend_pool_id": "pool-beta", "usage_weight": 9.0, "allowed": False},
        ],
        "roadmap_projection": [
            {"status": "component_accepted"},
            {"status": "merged_to_main"},
            {"status": "accepted"},
            {"status": "done"},
            {"status": "planned"},
        ],
        "multi_agent_collaboration": {
            "origin_families": ["family-a", "family-b"],
            "watchdog_summary": {"completed_count": 7, "total_invocations": 9},
        },
        "doc_audit": {"available": True, "aligned": True},
        "open_blockers": [{"id": "hold-1"}, {"id": "hold-2"}],
    }


def _nodes(spec: dict) -> dict:
    return {node["id"]: node for node in spec["nodes"]}


def _restore(name: str, previous: str | None) -> None:
    if previous is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = previous


def _assert_live_copy(test: unittest.TestCase, spec: dict) -> None:
    nodes = _nodes(spec)
    test.assertIn("mode=enforce", nodes["layered_cfg"]["sublabel"])
    test.assertIn("启用池 1/2", nodes["layered_cfg"]["sublabel"])
    test.assertIn("pool-alpha (6.0x)", nodes["cas_preview"]["sublabel"])
    test.assertNotIn("pool-beta", nodes["cas_preview"]["sublabel"])
    test.assertIn("切片进度 4/5", nodes["wave_dag"]["sublabel"])
    test.assertIn("已识别家族 2 个", nodes["cap_probe"]["sublabel"])
    test.assertIn("合格退出 7/9", nodes["watched_exec"]["sublabel"])
    test.assertEqual(nodes["docs_verify"]["tag"], "aligned")
    test.assertIn("当前待决阻断 2 项", nodes["hold_rework"]["sublabel"])
    test.assertEqual(spec["meta"]["title"], "sample-repo · 多泳道依赖与状态转换流")
    hold = next(edge for edge in spec["edges"] if edge["id"] == "hold-to-rework")
    test.assertEqual(
        (hold["from"], hold["to"], hold["label"], hold["variant"], hold["role"], hold["fromSide"], hold["toSide"]),
        ("hold_rework", "watched_exec", "后继修复包", "dashed", "return", "left", "bottom"),
    )


class DashboardArchifyBridgeTest(unittest.TestCase):
    def test_spec_projects_live_swimlanes(self) -> None:
        spec = build_archify_workflow_spec(_snapshot())
        self.assertEqual(spec["schema_version"], ARCHIFY_WORKFLOW_SCHEMA_VERSION)
        self.assertEqual(spec["diagram_type"], "workflow")
        self.assertNotIn("repository", spec["meta"])
        self.assertEqual([lane["id"] for lane in spec["lanes"]], [
            "config_ui", "scheduler_dag", "worker_watchdog", "quorum_gate", "repair_hold",
        ])
        self.assertEqual(spec["lanes"][4]["variant"], "exception")
        self.assertEqual(len(spec["phases"]), 3)
        self.assertEqual(len(spec["nodes"]), 13)
        self.assertEqual(len(spec["edges"]), 13)
        self.assertEqual(spec["mainPath"], _MAIN_PATH)
        self.assertEqual([card["dot"] for card in spec["cards"]], ["cyan", "rose"])
        self.assertTrue(all("sources" not in node for node in spec["nodes"]))
        columns = {node["id"]: node["col"] for node in spec["nodes"]}
        previous = -1
        for node_id in _MAIN_PATH:
            self.assertGreaterEqual(columns[node_id], previous)
            previous = columns[node_id]
        _assert_live_copy(self, spec)

    def test_empty_snapshot_uses_neutral_defaults(self) -> None:
        nodes = _nodes(build_archify_workflow_spec({}))
        self.assertIn("mode=observe", nodes["layered_cfg"]["sublabel"])
        self.assertIn("neutral 1.0x", nodes["cas_preview"]["sublabel"])
        self.assertEqual(nodes["docs_verify"]["tag"], "optional")
        ready = _nodes(build_archify_workflow_spec({"doc_audit": {"available": True}}))
        self.assertEqual(ready["docs_verify"]["tag"], "ready")

    def test_missing_renderer_stays_unavailable(self) -> None:
        missing = Path(tempfile.gettempdir()) / "missing-archify-workflow-renderer.mjs"
        result = render_archify_workflow_html(_snapshot(), renderer_path=missing)
        self.assertFalse(result["available"])
        self.assertFalse(result["rendered"])
        self.assertFalse(result["cached"])
        self.assertIsNone(result["html"])
        self.assertEqual(result["reason"], "archify_renderer_unavailable")
        self.assertEqual(result["spec"]["diagram_type"], "workflow")

    def test_fake_renderer_compiles_then_reuses_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "fake-renderer.py"
            script.write_text(_FAKE_RENDERER, encoding="utf-8")
            kwargs = {"cache_dir": root / "cache", "renderer_path": script, "node_executable": sys.executable}
            first = render_archify_workflow_html(_snapshot(), **kwargs)
            self.assertTrue(first["available"])
            self.assertTrue(first["rendered"])
            self.assertFalse(first["cached"])
            self.assertIn("<svg", first["html"])
            second = render_archify_workflow_html(_snapshot(), **kwargs)
            self.assertTrue(second["rendered"])
            self.assertTrue(second["cached"])
            self.assertEqual(second["html"], first["html"])

    def test_discover_checks_explicit_env_then_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            explicit = root / "explicit.mjs"
            env_file = root / "from-env.mjs"
            direct = root / "render-workflow.mjs"
            cli = root / "bin" / "archify.mjs"
            bundled = root / "renderers" / "workflow" / "render-workflow.mjs"
            for path in (explicit, env_file, direct):
                path.write_text("// renderer\n", encoding="utf-8")
            cli.parent.mkdir(parents=True)
            cli.write_text("// cli\n", encoding="utf-8")
            bundled.parent.mkdir(parents=True)
            bundled.write_text("// bundled\n", encoding="utf-8")
            self.assertEqual(discover_archify_renderer(explicit), explicit)
            previous_renderer = os.environ.get("ARCHIFY_WORKFLOW_RENDERER")
            previous_cli = os.environ.get("ARCHIFY_CLI")
            try:
                os.environ["ARCHIFY_WORKFLOW_RENDERER"] = str(env_file)
                os.environ["ARCHIFY_CLI"] = str(cli)
                self.assertEqual(discover_archify_renderer(root / "missing.mjs"), env_file)
                os.environ.pop("ARCHIFY_WORKFLOW_RENDERER")
                self.assertEqual(discover_archify_renderer(None), bundled.resolve())
                os.environ["ARCHIFY_CLI"] = str(direct)
                self.assertEqual(discover_archify_renderer(None), direct)
            finally:
                _restore("ARCHIFY_WORKFLOW_RENDERER", previous_renderer)
                _restore("ARCHIFY_CLI", previous_cli)

    def test_real_renderer_emits_svg_when_installed(self) -> None:
        if discover_archify_renderer() is None or not shutil.which("node"):
            self.skipTest("archify workflow renderer or node is absent")
        with tempfile.TemporaryDirectory() as tmp:
            result = render_archify_workflow_html(_snapshot(), cache_dir=Path(tmp), timeout_sec=20.0)
        self.assertTrue(result["rendered"], result.get("detail", result["reason"]))
        self.assertTrue(result["available"])
        self.assertIn("<svg", result["html"])
