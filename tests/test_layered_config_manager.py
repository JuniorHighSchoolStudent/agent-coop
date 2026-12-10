"""Layered configuration merge, preview, and atomic apply."""

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_coop.layered_config_manager import (
    EFFECTIVE_CONFIG_VIEW_SCHEMA, GLOBAL_USER_CONFIG_SCHEMA, PROJECT_COOP_CONFIG_SCHEMA,
    LayeredConfigError, apply_config_patch, default_global_config_path,
    default_project_config_path, load_effective_config, preview_config_patch,
)


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _git(repo: Path, *args: str) -> str:
    env = dict(os.environ)
    env.update({
        "GIT_AUTHOR_NAME": "dev", "GIT_AUTHOR_EMAIL": "dev@example.com",
        "GIT_COMMITTER_NAME": "dev", "GIT_COMMITTER_EMAIL": "dev@example.com",
    })
    done = subprocess.run(
        ["git", "-c", "core.autocrlf=false", "-C", str(repo), *args],
        check=True, capture_output=True, text=True, encoding="utf-8", env=env)
    return done.stdout


def _porcelain(repo: Path) -> str:
    return _git(repo, "status", "--porcelain").strip()


def _profile(profile, family, pool, audit=False) -> dict:
    if audit:
        permission, evidence, tier, model = (
            "readonly_zero_shell_zero_write", "verified_readonly_invocation", "tier_s1", "audit-model")
    else:
        permission, evidence, tier, model = (
            "verified_isolated_worktree_write", "verified_isolated_write", "tier_e1", "exec-model")
    return {
        "profile_id": profile, "runtime_id": "runtime-a", "model_id": model,
        "permission_set_id": permission, "origin_family": family, "backend_pool_id": pool,
        "tier": tier, "evidence_tier": evidence, "handshake_passed": True, "available": True,
        "quota_exhausted": False, "expires_at": 100, "credit_multiplier": 0.2,
    }


def _candidates() -> list:
    rows = [
        _profile("a-beta", "family-b", "pool-beta"),
        _profile("b-other", "family-o", "pool-other"),
        _profile("c-alpha", "family-aa", "pool-alpha"),
        _profile("d-alpha", "family-ab", "pool-alpha"),
    ]
    for index, family in enumerate(("family-r", "family-q", "family-s")):
        rows.append(_profile("audit-{0}".format(index), family, "pool-audit", True))
    return rows


class LayeredConfigManagerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "sample-repo"
        self.root.mkdir()
        self.home = Path(self._tmp.name) / "home"
        self.global_path = self.home / ".agent-coop" / "user-config.json"
        self.project_path = self.root / "coordination" / "project-config.json"

    def tearDown(self):
        self._tmp.cleanup()

    def _load(self, project_path=None):
        return load_effective_config(
            self.root, global_config_path=self.global_path,
            project_config_path=project_path or self.project_path)

    def _preview(self, patch, **kwargs):
        return preview_config_patch(
            self.root, patch, global_config_path=self.global_path,
            project_config_path=self.project_path, **kwargs)

    def _apply(self, patch, **kwargs):
        return apply_config_patch(
            self.root, patch, global_config_path=self.global_path,
            project_config_path=self.project_path, **kwargs)

    def _seed(self):
        _write(self.global_path, {
            "schema": GLOBAL_USER_CONFIG_SCHEMA, "ranking_preference": "cost_first",
            "mode": "observe", "pool_gates": {
                "pool-alpha": True, "pool-beta": {"enabled": True, "reason": "keep"}},
            "pool_usage_weights": {"pool-alpha": 1.5, "pool-beta": 1},
        })
        _write(self.project_path, {
            "schema": PROJECT_COOP_CONFIG_SCHEMA, "mode": "active",
            "pool_gates": {"pool-beta": False},
            "pool_usage_weights": {"pool-beta": 3, "pool-gamma": 2},
            "gate_commands": [["python", "-m", "unittest"]],
            "protected_paths": ["coordination/keep.txt"], "dashboard_port": 9000,
        })

    def test_path_resolution_and_defaults(self):
        self.assertEqual(default_global_config_path(self.home), self.global_path)
        nested = self.root / "nested"
        nested.mkdir()
        coord = nested / "coordination" / "project-config.json"
        self.assertEqual(default_project_config_path(nested), coord)
        obs = nested / ".git" / "agent-coop" / "project-config.json"
        _write(obs, {"mode": "active"})
        self.assertEqual(default_project_config_path(nested), obs)
        _write(coord, {"mode": "observe"})
        self.assertEqual(default_project_config_path(nested), coord)
        view = self._load()
        self.assertEqual(view["schema"], EFFECTIVE_CONFIG_VIEW_SCHEMA)
        self.assertEqual(view["effective"]["project_id"], "sample-repo")
        self.assertEqual(view["provenance"]["mode"], "default")
        self.assertIsNone(view["project_sha256"])
        self.assertEqual(view["project_root"], str(self.root.resolve()))

    def test_three_layer_merge_and_dict_keys(self):
        self._seed()
        view = self._load()
        gates = view["effective"]["pool_gates"]
        weights = view["effective"]["pool_usage_weights"]
        self.assertTrue(gates["pool-alpha"]["enabled"])
        self.assertFalse(gates["pool-beta"]["enabled"])
        self.assertEqual(gates["pool-beta"]["reason"], None)
        self.assertEqual(weights, {"pool-alpha": 1.5, "pool-beta": 3.0, "pool-gamma": 2.0})
        self.assertEqual(view["provenance"]["pool_gates"], "project")
        self.assertEqual(view["provenance"]["pool_usage_weights"], "project")
        self.assertEqual(view["provenance"]["ranking_preference"], "global")
        self.assertEqual(view["provenance"]["mode"], "project")
        self.assertEqual(view["provenance"]["enforce_pool_gates"], "default")
        self.assertEqual(view["effective"]["mode"], "active")
        self.assertEqual(view["effective"]["ranking_preference"], "cost_first")
        self.assertEqual(view["effective"]["dashboard_port"], 9000)
        self.assertEqual(view["effective"]["gate_commands"], [["python", "-m", "unittest"]])
        self.assertEqual(view["effective"]["protected_paths"], ["coordination/keep.txt"])
        self.assertEqual(len(view["effective_digest"]), 64)
        self.assertEqual(len(view["global_sha256"]), 64)
        self.assertEqual(view["selection_policy"]["schema"], "user-model-selection-policy/1")

    def test_none_patch_reverts_provenance(self):
        self._seed()
        before = self.project_path.read_bytes()
        preview = self._preview({"mode": None, "dashboard_port": None})
        self.assertEqual(self.project_path.read_bytes(), before)
        sources = {row["field"]: row["new_source"] for row in preview["changed_fields"]}
        self.assertEqual(sources["mode"], "global")
        self.assertEqual(sources["dashboard_port"], "default")
        self.assertEqual(preview["next_effective"]["mode"], "observe")
        self.assertEqual(preview["next_effective"]["dashboard_port"], 8765)
        dropped = self._preview({"pool_usage_weights": {"pool-beta": None, "pool-gamma": None}})
        self.assertEqual(dropped["next_effective"]["pool_usage_weights"], {"pool-alpha": 1.5, "pool-beta": 1.0})
        self.assertEqual(dropped["next_provenance"]["pool_usage_weights"], "global")
        applied = self._apply({"mode": None}, expected_sha256=self._load()["project_sha256"])
        self.assertEqual(applied["effective_config"]["effective"]["mode"], "observe")
        self.assertEqual(applied["effective_config"]["provenance"]["mode"], "global")
        self.assertEqual(applied["effective_config"]["effective"]["dashboard_port"], 9000)

    def test_preview_weight_shift_and_audit_hold(self):
        rows = _candidates()
        low = self._preview({"pool_usage_weights": {"pool-alpha": 1}}, candidates=rows)
        high = self._preview({"pool_usage_weights": {"pool-alpha": 8}}, candidates=rows)
        low_pool = low["allocation_preview"]["allocation"]["exec_assignments"]["EXEC-E1"]["backend_pool_id"]
        high_pool = high["allocation_preview"]["allocation"]["exec_assignments"]["EXEC-E1"]["backend_pool_id"]
        self.assertTrue(low["allocation_preview"]["ok"])
        self.assertEqual(low_pool, "pool-beta")
        self.assertEqual(high_pool, "pool-alpha")
        self.assertEqual(low["in_flight_policy"], "existing_attempts_keep_pinned_version")
        held = self._preview({"pool_gates": {"pool-audit": False}}, candidates=rows)
        self.assertFalse(held["allocation_preview"]["ok"])
        self.assertIsNone(held["allocation_preview"]["allocation"])
        self.assertEqual(held["allocation_preview"]["hold_reason"], "insufficient_cross_family_audit_pool")
        self.assertFalse(self.project_path.exists())
        self.assertFalse(self.global_path.exists())

    def test_cas_conflict_and_wal_persistence(self):
        with self.assertRaises(LayeredConfigError) as stale:
            self._apply({"mode": "active"}, expected_sha256="ab" * 32)
        self.assertEqual(stale.exception.code, "config_cas_conflict")
        self.assertFalse(self.project_path.exists())
        first = self._apply({"mode": "active"}, expected_sha256=None)
        digest = hashlib.sha256(self.project_path.read_bytes()).hexdigest()
        self.assertEqual(first["applied_sha256"], digest)
        self.assertEqual(first["effective_config"]["effective"]["mode"], "active")
        journal = self.root / "coordination" / ".runtime" / "config_wal" / "intents.json"
        intents = json.loads(journal.read_text(encoding="utf-8"))
        self.assertTrue(any(item.get("status") == "committed" for item in intents.values()))
        with self.assertRaises(LayeredConfigError) as conflict:
            self._apply({"dashboard_port": 9100}, expected_sha256="0" * 64)
        self.assertEqual(conflict.exception.code, "config_cas_conflict")
        self.assertEqual(self._load()["effective"]["dashboard_port"], 8765)
        second = self._apply({"dashboard_port": 9100}, expected_sha256=digest)
        self.assertEqual(second["previous_sha256"], digest)
        self.assertEqual(second["effective_config"]["effective"]["dashboard_port"], 9100)
        self.assertEqual(second["effective_config"]["effective"]["mode"], "active")
        saved = json.loads(self.project_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["schema"], PROJECT_COOP_CONFIG_SCHEMA)

    def test_global_scope_uses_replace_outside_root(self):
        result = self._apply(
            {"ranking_preference": "cost_first"}, target_scope="global", expected_sha256=None)
        self.assertTrue(self.global_path.is_file())
        self.assertEqual(result["effective_config"]["provenance"]["ranking_preference"], "global")
        self.assertFalse((self.root / "coordination" / ".runtime" / "config_wal").exists())
        body = json.loads(self.global_path.read_text(encoding="utf-8"))
        self.assertEqual(body["schema"], GLOBAL_USER_CONFIG_SCHEMA)
        self.assertEqual(body["ranking_preference"], "cost_first")

    def test_fail_closed_rejections(self):
        cases = (
            ({"not_a_field": 1}, "unknown_config_field"),
            ({"audit_role_min_tiers": {"SUP": "tier_s2"}}, "auditor_capability_floor_violation"),
            ({"gate_commands": "python -m unittest"}, "gate_commands_invalid"),
            ({"gate_commands": ["python", "-m"]}, "gate_commands_invalid"),
            ({"gate_commands": [[]]}, "gate_commands_invalid"),
            ({"protected_paths": ["../secret"]}, "protected_paths_invalid"),
            ({"protected_paths": ["C:/secret"]}, "protected_paths_invalid"),
        )
        for patch, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(LayeredConfigError) as caught:
                    self._preview(patch)
                self.assertEqual(caught.exception.code, code)
        with self.assertRaises(LayeredConfigError) as empty:
            self._preview({})
        self.assertEqual(empty.exception.code, "empty_config_patch")
        with self.assertRaises(LayeredConfigError) as scope:
            self._preview({"mode": "active"}, target_scope="user")
        self.assertEqual(scope.exception.code, "invalid_target_scope")
        self.assertFalse(self.project_path.exists())

    def test_observe_mode_config_apply_preserves_clean_git_status(self):
        repo = Path(self._tmp.name) / "observe-repo"
        repo.mkdir()
        _git(repo, "init")
        (repo / "README.md").write_text("sample\n", encoding="utf-8")
        _git(repo, "add", "README.md")
        _git(repo, "commit", "-m", "init")
        self.assertEqual(_porcelain(repo), "")
        cfg = repo / ".git" / "agent-coop" / "project-config.json"
        _write(cfg, {"pool_usage_weights": {"pool-alpha": 1.0}})
        applied = apply_config_patch(
            repo, {"pool_usage_weights": {"pool-alpha": 6.0}}, require_cas=False,
            global_config_path=self.global_path)
        saved = json.loads(cfg.read_text(encoding="utf-8"))
        self.assertEqual(saved["pool_usage_weights"]["pool-alpha"], 6.0)
        effective = applied["effective_config"]["effective"]["pool_usage_weights"]
        self.assertEqual(effective["pool-alpha"], 6.0)
        self.assertEqual(_porcelain(repo), "")
        self.assertFalse((repo / "coordination" / ".runtime" / "config_wal").exists())
