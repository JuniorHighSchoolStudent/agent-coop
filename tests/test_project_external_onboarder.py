"""Tests for read-only external project inspection and onboarding."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_coop.onboarded_project_registry import list_registered_projects, resolve_registered_project
from agent_coop.project_external_onboarder import (
    ONBOARDING_RECEIPT_SCHEMA,
    PROJECT_SNAPSHOT_SCHEMA,
    ExternalOnboardingError,
    inspect_external_project,
    onboard_external_project,
)

def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=30)

def _init_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init")
    _git(root, "config", "user.email", "dev@example.com")
    _git(root, "config", "user.name", "dev")
    _git(root, "config", "commit.gpgsign", "false")
    _git(root, "config", "core.autocrlf", "false")

def _commit_all(root: Path) -> None:
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "init", "--allow-empty")

def _status(root: Path) -> str:
    return _git(root, "status", "--porcelain").stdout

def _head(root: Path) -> str:
    return _git(root, "rev-parse", "HEAD").stdout.strip()

def _branch(root: Path) -> str:
    return _git(root, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()

def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))

class ExternalProjectOnboarderTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.registry = self.root / "onboarded-projects.json"
        self._saved_registry = os.environ.get("AGENT_COOP_REGISTRY_PATH")
        os.environ["AGENT_COOP_REGISTRY_PATH"] = str(self.registry)
        self.addCleanup(self._restore_registry_env)

    def _restore_registry_env(self) -> None:
        if self._saved_registry is None:
            os.environ.pop("AGENT_COOP_REGISTRY_PATH", None)
            return
        os.environ["AGENT_COOP_REGISTRY_PATH"] = self._saved_registry

    def _repo(self, name: str) -> Path:
        path = self.root / name
        _init_repo(path)
        return path

    def test_inspect_python_git_repo_is_read_only(self) -> None:
        repo = self._repo("sample-repo")
        (repo / "pyproject.toml").write_text("[project]\nname = 'sample'\n", encoding="utf-8")
        agents = b"# sample agents\n"
        (repo / "AGENTS.md").write_bytes(agents)
        (repo / "docs").mkdir()
        design = b"# design\n"
        (repo / "docs" / "design.md").write_bytes(design)
        _commit_all(repo)
        before = _status(repo)
        snap = inspect_external_project(repo)
        self.assertEqual(_status(repo), before)
        self.assertEqual(before, "")
        self.assertEqual(snap["schema"], PROJECT_SNAPSHOT_SCHEMA)
        self.assertEqual(snap["project_id"], "sample-repo")
        self.assertEqual(snap["target_root"], str(repo.resolve()))
        self.assertEqual(snap["git_branch"], _branch(repo))
        self.assertEqual(snap["git_head"], _head(repo))
        self.assertEqual(snap["detected_ecosystems"], ["python"])
        self.assertEqual(snap["recommended_gate_commands"], [["python", "-m", "unittest", "discover"]])
        self.assertEqual(snap["protected_paths"], ["AGENTS.md", "docs/design.md"])
        self.assertEqual(snap["detected_docs"][0]["sha256"], hashlib.sha256(agents).hexdigest())
        self.assertEqual(snap["detected_docs"][1], {"path": "docs/design.md", "sha256": hashlib.sha256(design).hexdigest()})
        self.assertFalse(snap["already_onboarded"])
        self.assertIsNone(snap["existing_config_path"])

    def test_inspect_node_and_rust_git_repos(self) -> None:
        node = self._repo("node-sample")
        (node / "package.json").write_text('{"name":"sample"}\n', encoding="utf-8")
        _commit_all(node)
        before = _status(node)
        snap = inspect_external_project(node)
        self.assertEqual(_status(node), before)
        self.assertEqual(snap["detected_ecosystems"], ["node"])
        self.assertEqual(snap["recommended_gate_commands"], [["npm", "test"]])
        self.assertEqual(snap["git_head"], _head(node))
        rust = self._repo("rust-sample")
        (rust / "Cargo.toml").write_text('[package]\nname = "sample"\nversion = "0.1.0"\n', encoding="utf-8")
        _commit_all(rust)
        before = _status(rust)
        snap = inspect_external_project(rust)
        self.assertEqual(_status(rust), before)
        self.assertEqual(snap["detected_ecosystems"], ["rust"])
        self.assertEqual(snap["recommended_gate_commands"], [["cargo", "test"]])
        self.assertTrue(snap["is_git_repo"])
        self.assertEqual(snap["detected_docs"], [])

    def test_python_gate_variants_and_ecosystem_order(self) -> None:
        pytest_repo = self.root / "pytest-sample"
        pytest_repo.mkdir()
        (pytest_repo / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
        snap = inspect_external_project(pytest_repo)
        self.assertEqual(snap["recommended_gate_commands"], [["python", "-m", "pytest"]])
        tests_repo = self.root / "tests-sample"
        tests_repo.mkdir()
        (tests_repo / "tests").mkdir()
        snap = inspect_external_project(tests_repo)
        self.assertEqual(snap["recommended_gate_commands"], [["python", "-m", "unittest", "discover"]])
        verify_repo = self.root / "verify-sample"
        verify_repo.mkdir()
        (verify_repo / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        (verify_repo / "agent_coop").mkdir()
        snap = inspect_external_project(verify_repo)
        self.assertEqual(snap["recommended_gate_commands"], [["python", "-B", "-m", "agent_coop", "verify"]])
        multi = self.root / "multi-sample"
        multi.mkdir()
        (multi / "setup.py").write_text("print('ok')\n", encoding="utf-8")
        (multi / "package.json").write_text("{}\n", encoding="utf-8")
        (multi / "Cargo.toml").write_text("[package]\nname = 'sample'\n", encoding="utf-8")
        (multi / "go.mod").write_text("module sample\n", encoding="utf-8")
        snap = inspect_external_project(multi)
        self.assertEqual(snap["detected_ecosystems"], ["python", "node", "rust", "go"])
        self.assertEqual(snap["recommended_gate_commands"][3], ["go", "test", "./..."])

    def test_git_without_commits_has_null_identity(self) -> None:
        repo = self._repo("empty-git")
        snap = inspect_external_project(repo)
        self.assertTrue(snap["is_git_repo"])
        self.assertIsNone(snap["git_branch"])
        self.assertIsNone(snap["git_head"])
        self.assertEqual(snap["detected_ecosystems"], [])
        self.assertEqual(snap["recommended_gate_commands"], [])

    def test_observe_mode_keeps_git_status_clean(self) -> None:
        repo = self._repo("observe-sample")
        (repo / "pyproject.toml").write_text("[project]\nname = 'sample'\n", encoding="utf-8")
        (repo / "README.md").write_text("# sample\n", encoding="utf-8")
        _commit_all(repo)
        self.assertEqual(_status(repo), "")
        receipt = onboard_external_project(repo, mode="observe", project_id="  ")
        self.assertEqual(_status(repo), "")
        self.assertEqual(receipt["schema"], ONBOARDING_RECEIPT_SCHEMA)
        self.assertTrue(receipt["zero_tracked_tree_pollution"])
        self.assertEqual(receipt["project_id"], "observe-sample")
        self.assertEqual(receipt["onboarding_status"], "created")
        self.assertIs(receipt["config_preserved"], False)
        cfg = repo / ".git" / "agent-coop" / "project-config.json"
        snap = repo / ".git" / "agent-coop" / "project-snapshot.json"
        self.assertEqual(receipt["config_path"], str(cfg))
        self.assertEqual(_load(cfg), receipt["project_config"])
        self.assertEqual(_load(snap)["schema"], PROJECT_SNAPSHOT_SCHEMA)
        self.assertEqual(receipt["project_config"]["quorum_min_reviewers"], 3)
        self.assertEqual(receipt["project_config"]["quorum_min_supervisors"], 2)
        self.assertEqual(receipt["project_config"]["dashboard_port"], 8765)
        binding = receipt["dashboard_binding"]
        self.assertEqual(binding["dashboard_url"], "http://127.0.0.1:8765/?project=observe-sample")
        self.assertEqual(binding["archify_workflow_url"], "http://127.0.0.1:8765/archify/workflow?project=observe-sample")
        self.assertIsInstance(binding["server_running"], bool)
        command = f'python -m agent_coop dashboard --project "{repo.resolve()}" --port 8765'
        self.assertEqual(binding["start_server_command"], command)
        again = inspect_external_project(repo)
        self.assertTrue(again["already_onboarded"])
        self.assertEqual(again["existing_config_path"], str(cfg.resolve()))

    def test_active_mode_wal_rejects_duplicate_until_force(self) -> None:
        repo = self._repo("active-sample")
        (repo / "go.mod").write_text("module sample\n", encoding="utf-8")
        _commit_all(repo)
        receipt = onboard_external_project(repo, mode="active")
        self.assertFalse(receipt["zero_tracked_tree_pollution"])
        self.assertEqual(receipt["mode"], "active")
        cfg = repo / "coordination" / "project-config.json"
        snap = repo / "coordination" / "project-snapshot.json"
        self.assertEqual(_load(cfg)["gate_commands"], [["go", "test", "./..."]])
        self.assertEqual(_load(snap)["project_id"], "active-sample")
        journal = repo / "coordination" / ".runtime" / "onboard_wal" / "intents.json"
        intents = _load(journal)
        committed = [item for item in intents.values() if item.get("status") == "committed"]
        rels = {item["rel_path"] for item in committed}
        self.assertIn("coordination/project-config.json", rels)
        self.assertIn("coordination/project-snapshot.json", rels)
        with self.assertRaises(ExternalOnboardingError) as ctx:
            onboard_external_project(repo, mode="active", reuse_existing=False)
        self.assertEqual(ctx.exception.code, "already_onboarded")
        reused = onboard_external_project(repo, mode="active")
        self.assertEqual((reused["onboarding_status"], reused["config_preserved"]), ("reused_existing", True))
        updated = onboard_external_project(repo, mode="active", force_update=True, project_id="  pool-alpha  ")
        self.assertEqual((updated["onboarding_status"], updated["config_preserved"], updated["project_id"]), ("force_updated", False, "pool-alpha"))
        self.assertEqual(_load(cfg)["project_id"], "pool-alpha")
        self.assertGreater(len(_load(journal)), len(intents))

    def test_state_dir_and_plain_tree_locations(self) -> None:
        repo = self._repo("state-sample")
        _commit_all(repo)
        state = self.root / "external-state"
        receipt = onboard_external_project(repo, mode="active", state_dir=state)
        self.assertTrue(receipt["zero_tracked_tree_pollution"])
        self.assertEqual(_status(repo), "")
        self.assertTrue((state / "project-config.json").is_file())
        self.assertTrue((state / "project-snapshot.json").is_file())
        self.assertFalse((repo / "coordination").exists())
        self.assertFalse((state / ".runtime").exists())
        plain = self.root / "plain-sample"
        plain.mkdir()
        (plain / "README.md").write_text("# sample\n", encoding="utf-8")
        plain_receipt = onboard_external_project(plain, mode="observe")
        cfg = plain / ".agent-coop" / "project-config.json"
        self.assertFalse(plain_receipt["zero_tracked_tree_pollution"])
        self.assertFalse(plain_receipt["inspection"]["is_git_repo"])
        self.assertEqual(_load(cfg)["protected_paths"], ["README.md"])

    def test_invalid_mode_and_target_fail_closed(self) -> None:
        repo = self._repo("bad-sample")
        with self.assertRaises(ExternalOnboardingError) as bad_mode:
            onboard_external_project(repo, mode="sideways")
        self.assertEqual(bad_mode.exception.code, "invalid_onboarding_mode")
        self.assertFalse((repo / "coordination").exists())
        self.assertFalse((repo / ".agent-coop").exists())
        for invalid_port in (80, 65536, True):
            with self.assertRaises(ExternalOnboardingError) as bad_port:
                onboard_external_project(repo, mode="observe", dashboard_port=invalid_port)
            self.assertEqual(bad_port.exception.code, "dashboard_port_invalid")
        self.assertFalse(self.registry.exists())
        missing = self.root / "missing-root"
        with self.assertRaises(ExternalOnboardingError) as missing_inspect:
            inspect_external_project(missing)
        self.assertEqual(missing_inspect.exception.code, "invalid_target_root")
        with self.assertRaises(ExternalOnboardingError) as missing_onboard:
            onboard_external_project(missing, mode="observe")
        self.assertEqual(missing_onboard.exception.code, "invalid_target_root")
        file_root = self.root / "not-a-dir.txt"
        file_root.write_text("x", encoding="utf-8")
        with self.assertRaises(ExternalOnboardingError) as file_err:
            onboard_external_project(file_root, mode="active")
        self.assertEqual(file_err.exception.code, "invalid_target_root")

    def test_registry_resolves_project_id_and_rejects_traversal(self) -> None:
        bare = self.root / "bare-primary"
        bare.mkdir()
        ahead = list_registered_projects(registry_path=self.registry, primary_root=bare)
        self.assertEqual(ahead[0]["project_id"], "bare-primary")
        self.assertEqual(ahead[0]["target_root"], str(bare.resolve()))
        repo = self._repo("listed-sample")
        other = self._repo("other-sample")
        _commit_all(repo)
        _commit_all(other)
        onboard_external_project(other, mode="observe", registry_path=self.registry)
        onboard_external_project(repo, mode="observe", registry_path=self.registry)
        self.assertEqual(_status(repo), "")
        self.assertEqual(_status(other), "")
        listed = list_registered_projects(registry_path=self.registry, primary_root=repo)
        self.assertEqual([item["project_id"] for item in listed], ["listed-sample", "other-sample"])
        found = resolve_registered_project("  other-sample  ", repo, registry_path=self.registry)
        self.assertEqual(found["target_root"], str(other.resolve()))
        first = resolve_registered_project(None, repo, registry_path=self.registry)
        self.assertEqual(first["project_id"], "listed-sample")
        with self.assertRaises(ValueError) as ctx:
            resolve_registered_project("../secret", repo, registry_path=self.registry)
        self.assertEqual(str(ctx.exception), "unknown_registered_project")

    def test_repeat_observe_onboard_preserves_custom_weights_and_gates(self) -> None:
        repo = self._repo("repeat-observe")
        _commit_all(repo)
        onboard_external_project(repo, mode="observe")
        cfg = repo / ".git" / "agent-coop" / "project-config.json"
        custom = {"schema": "project-coop-config/1", "project_id": "custom-id", "mode": "observe", "dashboard_port": 8912, "pool_usage_weights": {"pool-alpha": 8.0}, "pool_gates": {"pool-beta": {"enabled": False, "reason": "paused"}}}
        cfg.write_text(json.dumps(custom) + "\n", encoding="utf-8")
        raw_before = cfg.read_bytes()
        again = onboard_external_project(repo, mode="observe")
        binding = again["dashboard_binding"]
        self.assertEqual((again["onboarding_status"], again["config_preserved"], again["project_id"]), ("reused_existing", True, "custom-id"))
        self.assertIs(again["config_preserved"], True)
        self.assertEqual(cfg.read_bytes(), raw_before)
        self.assertEqual((binding["port"], binding["dashboard_url"]), (8912, "http://127.0.0.1:8912/?project=custom-id"))
