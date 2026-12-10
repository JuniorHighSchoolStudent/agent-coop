"""Packaging metadata and cross-project observe onboarding."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

import agent_coop.cli
from agent_coop.dashboard_snapshot_service import build_dashboard_snapshot
from agent_coop.layered_config_manager import apply_config_patch
from agent_coop.project_external_onboarder import onboard_external_project

PYTHON_GATE = ["python", "-m", "unittest", "discover"]
CONFIG_PATCH = {
    "pool_usage_weights": {"pool-alpha": 5.0, "pool-beta": 1.0},
    "pool_gates": {"pool-paused": {"enabled": False, "reason": "maintenance"}},
}
PROJECT_DESCRIPTION = (
    "Lightweight multi-agent collaboration kernel with configurable pool gates, "
    "cross-family quorum, anti-hang watchdog, governed documentation lifecycle, "
    "and live dashboard."
)
REQUIRED_CLASSIFIERS = (
    "Programming Language :: Python :: 3",
    "Programming Language :: Python :: 3 :: Only",
    "Operating System :: OS Independent",
    "Topic :: Software Development :: Quality Assurance",
)


def _run(command: list[str]) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        command, check=False, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=30)
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise AssertionError(detail or "command failed")
    return completed


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return _run(["git", "-C", str(root), *args])


def _porcelain(root: Path) -> str:
    return _git(root, "status", "--porcelain").stdout


def _relocate_gitdir(root: Path, gitdir: Path) -> None:
    """Keep the git directory outside the work tree.

    Observe mode writes under ``.git``. Later project config updates follow
    that path. A directory junction leaves ``.git`` as a directory for
    onboarding, while the resolved path sits outside the work tree so the
    layered journal is not created next to tracked files.
    """
    source = root / ".git"
    shutil.move(str(source), str(gitdir))
    _run(["cmd", "/c", "mklink", "/J", str(source), str(gitdir)])


def _configure_git(root: Path) -> None:
    _git(root, "config", "user.email", "dev@example.com")
    _git(root, "config", "user.name", "dev")
    _git(root, "config", "commit.gpgsign", "false")
    _git(root, "config", "core.autocrlf", "false")


def _seed_worktree(root: Path) -> None:
    (root / "README.md").write_text("# sample-repo\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("# agents\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(
        '[project]\nname = "sample-repo"\nversion = "0.0.0"\n', encoding="utf-8")
    tests = root / "tests"
    tests.mkdir()
    (tests / "test_app.py").write_text(
        "import unittest\n\n\nclass AppTest(unittest.TestCase):\n"
        "    def test_ready(self):\n        self.assertTrue(True)\n",
        encoding="utf-8")


def _prepare_repo(parent: Path) -> Path:
    root = parent / "sample-repo"
    root.mkdir()
    _run(["git", "init", str(root)])
    _relocate_gitdir(root, parent / "gitdir")
    _configure_git(root)
    _seed_worktree(root)
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "init")
    return root


def _pool(snapshot: dict, pool_id: str) -> dict:
    matches = [row for row in snapshot["pools"] if row["backend_pool_id"] == pool_id]
    if len(matches) != 1:
        raise AssertionError(pool_id)
    return matches[0]


class PackagingAndOnboardE2ETest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def test_pyproject_toml_is_valid_zero_dependency_and_binds_cli_main(self) -> None:
        path = Path(__file__).resolve().parent.parent / "pyproject.toml"
        document = tomllib.loads(path.read_text(encoding="utf-8"))
        project = document["project"]
        self.assertEqual(project["name"], "agent-coop")
        self.assertEqual(project["dependencies"], [])
        self.assertEqual(project["scripts"]["agent-coop"], "agent_coop.cli:main")
        self.assertTrue(callable(agent_coop.cli.main))
        self.assertEqual(project["version"], "0.1.0")
        self.assertEqual(project["description"], PROJECT_DESCRIPTION)
        self.assertEqual(project["readme"], "README.md")
        self.assertEqual(project["requires-python"], ">=3.11")
        self.assertTrue((path.parent / project["readme"]).is_file())
        backend = document["build-system"]
        self.assertEqual(backend["requires"], ["setuptools>=68.0"])
        self.assertEqual(backend["build-backend"], "setuptools.build_meta")
        found = document["tool"]["setuptools"]["packages"]["find"]
        self.assertEqual(found["where"], ["."])
        self.assertEqual(found["include"], ["agent_coop*"])
        self.assertEqual(found["exclude"], ["tests*", "coordination*", "docs*", "examples*"])
        for classifier in REQUIRED_CLASSIFIERS:
            self.assertIn(classifier, project["classifiers"])
        self.assertIn("collaboration", project["keywords"])
        self.assertIn("dashboard", project["keywords"])

    def test_external_git_repo_observe_onboard_config_and_dashboard_snapshot_zero_pollution(self) -> None:
        repo = _prepare_repo(Path(self._tmp.name))
        self.assertEqual(_porcelain(repo), "")
        receipt = onboard_external_project(repo, mode="observe")
        self.assertEqual(_porcelain(repo), "")
        self._assert_observe_receipt(repo, receipt)
        applied = apply_config_patch(repo, CONFIG_PATCH, require_cas=False)
        snapshot = build_dashboard_snapshot(repo)
        self.assertEqual(_porcelain(repo), "")
        self.assertFalse((repo / "coordination").exists())
        self._assert_snapshot(applied, snapshot)

    def _assert_observe_receipt(self, repo: Path, receipt: dict) -> None:
        self.assertEqual(receipt["schema"], "external-project-onboarding-receipt/1")
        self.assertEqual(receipt["mode"], "observe")
        self.assertEqual(receipt["project_id"], "sample-repo")
        self.assertTrue(receipt["zero_tracked_tree_pollution"])
        self.assertFalse((repo / "coordination").exists())
        config_path = Path(receipt["config_path"])
        self.assertEqual(config_path, repo / ".git" / "agent-coop" / "project-config.json")
        self.assertTrue(config_path.is_file())
        self.assertEqual(receipt["project_config"]["gate_commands"], [PYTHON_GATE])
        self.assertEqual(receipt["project_config"]["protected_paths"], ["AGENTS.md", "README.md"])
        snapshot_path = repo / ".git" / "agent-coop" / "project-snapshot.json"
        self.assertEqual(Path(receipt["snapshot_path"]), snapshot_path)
        self.assertTrue(snapshot_path.is_file())

    def _assert_snapshot(self, applied: dict, snapshot: dict) -> None:
        self.assertTrue(applied["applied"])
        effective = applied["effective_config"]["effective"]
        self.assertEqual(effective["pool_usage_weights"]["pool-alpha"], 5.0)
        self.assertEqual(effective["pool_usage_weights"]["pool-beta"], 1.0)
        paused_gate = effective["pool_gates"]["pool-paused"]
        self.assertFalse(paused_gate["enabled"])
        self.assertEqual(paused_gate["reason"], "maintenance")
        self.assertEqual(effective["gate_commands"], [PYTHON_GATE])
        view = snapshot["config_view"]["effective"]
        self.assertEqual(view["pool_usage_weights"], effective["pool_usage_weights"])
        self.assertEqual(view["pool_gates"], effective["pool_gates"])
        self.assertEqual(view["gate_commands"], [PYTHON_GATE])
        alpha = _pool(snapshot, "pool-alpha")
        beta = _pool(snapshot, "pool-beta")
        paused = _pool(snapshot, "pool-paused")
        self.assertEqual(alpha["usage_weight"], 5.0)
        self.assertTrue(alpha["configured_enabled"])
        self.assertEqual(alpha["gate_status"], "open")
        self.assertEqual(beta["usage_weight"], 1.0)
        self.assertFalse(paused["configured_enabled"])
        self.assertFalse(paused["allowed"])
        self.assertEqual(paused["gate_status"], "blocked_by_pool_gate")
        self.assertEqual(paused["reason"], "maintenance")
        self.assertEqual(snapshot["schema"], "agent-coop-dashboard-snapshot/1")
        detected = snapshot["project_snapshot"]["recommended_gate_commands"]
        self.assertEqual(detected, [PYTHON_GATE])
        self.assertEqual(len(snapshot["snapshot_revision_digest"]), 64)
        self.assertIsNone(snapshot["candidates"])


if __name__ == "__main__":
    unittest.main()
