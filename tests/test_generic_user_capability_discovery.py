"""Exercise policy-driven runtime discovery and readiness."""

import unittest
from copy import deepcopy

from agent_coop.runtime_environment_discovery import (
    discover_user_environment,
    inspect_environment_readiness,
    resolve_runtime_executable,
    should_refresh_capability_snapshot,
)

READONLY = "readonly_zero_shell_zero_write"
WRITE = "verified_isolated_worktree_write"
NOW = 1000
BINARY_HASH = "a" * 64
OUTPUT_HASH = "b" * 64
EXEC_ROLES = ("EXEC-E1", "EXEC-E2", "EXEC-E3")
POOL_LIMITS = {"pool_work": 3, "pool_personal": 1, "pool_shared": 1, "pool_aux": 1}


def _normalized(path):
    return str(path).replace("\\", "/")


def _model(model_id, permission=READONLY, **overrides):
    item = {
        "model_id": model_id, "permission_set_id": permission,
        "handshake_rc": 0, "raw_output_sha256": OUTPUT_HASH,
    }
    key = "isolated_write_rc" if permission == WRITE else "readonly_invocation_rc"
    item[key] = 0
    item.update(overrides)
    return item


def _spec(runtime_id, pool_id, executable="cli_alpha"):
    return {"runtime_id": runtime_id, "account_group_id": pool_id,
            "executable_names": [executable]}


def _result(*models, auth_ok=True):
    return {"auth_ok": auth_ok, "runtime_version": "1.0",
            "executable_sha256": BINARY_HASH, "models": list(models)}


def _discover(specs, results, families, tiers, effort_tiers=None):
    def probe(spec, executable):
        assert _normalized(executable).startswith("/tools/")
        result = results[spec["runtime_id"]]
        if isinstance(result, Exception):
            raise result
        return result

    return discover_user_environment(
        specs, probe_driver=probe, lineage_policy={"exact_map": families},
        tier_policy={"exact_tiers": tiers, "effort_tiers": effort_tiers or {}},
        now_ts=NOW, ttl_seconds=3600, policy_digest="policy-v1", env_path="",
        extra_search_dirs=["/tools"],
        file_exists_fn=lambda path: _normalized(path) == "/tools/cli_alpha",
    )


def _enterprise_snapshot():
    specs = [
        _spec("rt_work", "pool_work"), _spec("rt_personal", "pool_personal"),
        _spec("rt_beta", "pool_shared"), _spec("rt_gamma", "pool_aux"),
        _spec("rt_missing", "pool_missing", "cli_absent"),
    ]
    execution = _model("m_exec", WRITE, expand_efforts=True,
                       supported_efforts=["low", "medium", "high"])
    results = {
        "rt_work": _result(execution, _model("m_custom_x9")),
        "rt_personal": _result(_model("m_ro_1")),
        "rt_beta": _result(_model("m_ro_2")),
        "rt_gamma": _result(_model("m_ro_3")),
    }
    families = {"m_exec": "fam_a", "m_ro_1": "fam_b",
                "m_ro_2": "fam_c", "m_ro_3": "fam_d"}
    tiers = {"m_exec": "tier_e3", "m_ro_1": "tier_s",
             "m_ro_2": "tier_s", "m_ro_3": "tier_s"}
    return _discover(specs, results, families, tiers,
                     effort_tiers={"high": "tier_e1", "medium": "tier_e2",
                                   "low": "tier_e3"})


def _assert_enterprise_profiles(snapshot):
    profiles = snapshot["dispatchable_profiles"]
    assert len(profiles) == 6
    assert len({item["profile_id"] for item in profiles}) == 6
    execution = [item for item in profiles if item["model_id"] == "m_exec"]
    assert len(execution) == 3
    assert {item["default_effort"] for item in execution} == {"low", "medium", "high"}
    for item in execution:
        assert item["profile_id"].endswith(":" + item["default_effort"])
        assert tuple(item["supported_efforts"]) == (item["default_effort"],)
        assert item["permission_set_id"] == WRITE
    readonly = [item for item in profiles if item["permission_set_id"] == READONLY]
    assert {item["model_id"] for item in readonly} == {"m_ro_1", "m_ro_2", "m_ro_3"}
    assert {item["origin_family"] for item in readonly} == {"fam_b", "fam_c", "fam_d"}
    assert {item["backend_pool_id"] for item in profiles} == set(POOL_LIMITS)


def _assert_profile_seal_enforced(snapshot):
    altered = deepcopy(snapshot)
    profile = next(item for item in altered["dispatchable_profiles"]
                   if item["model_id"] == "m_ro_1")
    profile["origin_family"] = "unknown"
    readiness = inspect_environment_readiness(
        altered, exec_roles=EXEC_ROLES, now_ts=NOW,
        pool_concurrency_limits=POOL_LIMITS,
    )
    assert readiness["ready"] is False
    assert readiness["sample_allocation"] is None


def _solo_snapshot():
    specs = [_spec("rt_solo", "pool_solo"), _spec("rt_peer", "pool_peer"),
             _spec("rt_signed_out", "pool_signed_out"),
             _spec("rt_failed", "pool_failed"), _spec("rt_untiered", "pool_untiered")]
    results = {
        "rt_solo": _result(_model("m_solo", WRITE), _model("m_solo_ro")),
        "rt_peer": _result(_model("m_peer")),
        "rt_signed_out": _result(_model("m_signed_out"), auth_ok=False),
        "rt_failed": RuntimeError("catalog unavailable"),
        "rt_untiered": _result(_model("m_untiered")),
    }
    families = {"m_solo": "fam_1", "m_solo_ro": "fam_1", "m_peer": "fam_2",
                "m_signed_out": "fam_3", "m_untiered": "fam_2"}
    tiers = {"m_solo": "tier_e3", "m_solo_ro": "tier_s",
             "m_peer": "tier_s", "m_signed_out": "tier_s"}
    return _discover(specs, results, families, tiers)


def _subscription_snapshot():
    models = [
        _model("model-pro", model_source="official", is_error=False),
        _model("model-lite", model_source="official", is_error=False),
        _model("model-user", model_source="custom", is_error=False,
               observed_model_id="model-user-observed", invocation_mode="subscription"),
        _model("model-unentitled", model_source="official", is_error=True),
    ]
    families = {"model-pro": "family-alpha", "model-lite": "family-beta",
                "model-user": "family-gamma", "model-unentitled": "family-delta"}
    return _discover(
        [_spec("runtime-subscription", "pool-a")],
        {"runtime-subscription": _result(*models)}, families,
        {model: "tier_s1" for model in families},
    )


class GenericUserCapabilityDiscoveryTests(unittest.TestCase):
    def test_gui_stripped_path_and_extra_shim_dir_resolution(self):
        checked = []

        def exists(path):
            checked.append(_normalized(path))
            return _normalized(path) == "/home/dev/.shims/cli_alpha"

        options = {"env_path": "/usr/bin",
                   "extra_search_dirs": ["/home/dev/.local/bin", "/home/dev/.shims"],
                   "file_exists_fn": exists}
        resolved = resolve_runtime_executable(["cli_alpha"], **options)
        assert _normalized(resolved) == "/home/dev/.shims/cli_alpha"
        assert checked == ["/home/dev/.local/bin/cli_alpha",
                           "/home/dev/.shims/cli_alpha"]
        checked.clear()
        assert resolve_runtime_executable(
            ["cli_alpha"], explicit_path="/missing/cli_alpha", **options) is None
        assert checked == ["/missing/cli_alpha"]

    def test_enterprise_multi_pool_user_non_aborting_discovery(self):
        snapshot = _enterprise_snapshot()
        _assert_enterprise_profiles(snapshot)
        quarantined = snapshot["quarantined_profiles"]
        assert len(quarantined) == 2
        assert {(item["runtime_id"], item["model_id"], item["exclusion_code"])
                for item in quarantined} == {
                    ("rt_missing", None, "runtime_not_installed"),
                    ("rt_work", "m_custom_x9", "origin_family_unclassified")}
        assert all(item["dispatch_eligible"] is False for item in quarantined)
        assert snapshot["discovered_executables"] == {
            runtime: BINARY_HASH
            for runtime in ("rt_work", "rt_personal", "rt_beta", "rt_gamma")}
        readiness = inspect_environment_readiness(
            snapshot, exec_roles=EXEC_ROLES, now_ts=NOW,
            pool_concurrency_limits=POOL_LIMITS,
        )
        assert readiness["ready"] is True
        assert readiness["hold_code"] is None
        assert readiness["sample_allocation"] is not None
        assert readiness["distinct_families"] == ["fam_a", "fam_b", "fam_c", "fam_d"]
        assert set(readiness["backend_pools"]) == set(POOL_LIMITS)
        _assert_profile_seal_enforced(snapshot)

    def test_solo_user_quorum_shortfall_gives_actionable_remediation(self):
        snapshot = _solo_snapshot()
        assert len(snapshot["dispatchable_profiles"]) == 3
        readiness = inspect_environment_readiness(snapshot, now_ts=NOW)
        assert readiness["ready"] is False
        assert readiness["hold_code"] == "insufficient_cross_family_audit_pool"
        assert readiness["sample_allocation"] is None
        assert readiness["distinct_families"] == ["fam_1", "fam_2"]
        actionable = readiness["actionable_quarantined"]
        assert len(actionable) == 3
        assert {item["exclusion_code"] for item in actionable} == {
            "unauthenticated", "catalog_probe_failed", "capability_tier_unclassified"}
        assert {item["runtime_id"] for item in actionable} == {
            "rt_signed_out", "rt_failed", "rt_untiered"}
        assert all(item["remediation_hint"] for item in actionable)
        assert all(item["dispatch_eligible"] is False for item in actionable)

    def test_subscription_discovery_preserves_custom_model_probe_truth(self):
        snapshot = _subscription_snapshot()
        profiles = {item["model_id"]: item for item in snapshot["dispatchable_profiles"]}
        self.assertEqual(set(profiles), {"model-pro", "model-lite", "model-user"})
        self.assertEqual(profiles["model-pro"]["origin_family"], "family-alpha")
        self.assertEqual(profiles["model-lite"]["origin_family"], "family-beta")
        for model in ("model-pro", "model-lite"):
            self.assertEqual(profiles[model]["model_source"], "official")
        self.assertEqual(profiles["model-user"]["model_source"], "custom")
        self.assertEqual(profiles["model-user"]["observed_model_id"],
                         "model-user-observed")
        self.assertEqual(profiles["model-user"]["invocation_mode"], "subscription")
        for profile in profiles.values():
            self.assertIs(profile["dispatch_eligible"], True)
            self.assertIsNone(profile["exclusion_code"])
        quarantined = snapshot["quarantined_profiles"]
        self.assertEqual(len(quarantined), 1)
        self.assertEqual(quarantined[0]["model_id"], "model-unentitled")
        self.assertEqual(quarantined[0]["exclusion_code"], "semantic_probe_error")
        self.assertIs(quarantined[0]["dispatch_eligible"], False)

    def test_semantic_quarantine_remains_actionable_when_readiness_holds(self):
        subscription = _subscription_snapshot()
        readiness = inspect_environment_readiness(subscription, now_ts=NOW)
        self.assertIs(readiness["ready"], False)
        self.assertEqual(readiness["hold_code"], "execution_pool_starved_or_quorum_conflict")
        self.assertIsNone(readiness["sample_allocation"])
        self.assertEqual(len(subscription["quarantined_profiles"]), 1)
        self.assertEqual(subscription["quarantined_profiles"][0]["exclusion_code"],
                         "semantic_probe_error")
        self.assertEqual(readiness["actionable_quarantined"],
                         subscription["quarantined_profiles"])
        snapshot = _enterprise_snapshot()
        snapshot["dispatchable_profiles"].extend(subscription["dispatchable_profiles"])
        snapshot["quarantined_profiles"] = subscription["quarantined_profiles"]
        readiness = inspect_environment_readiness(
            snapshot, exec_roles=EXEC_ROLES, now_ts=NOW,
            pool_concurrency_limits=dict(POOL_LIMITS, **{"pool-a": 3}),
        )
        self.assertIs(readiness["ready"], True)
        self.assertIsNone(readiness["hold_code"])
        self.assertIsNotNone(readiness["sample_allocation"])
        self.assertEqual(readiness["actionable_quarantined"], [])

    def test_hot_rescan_drift_detection(self):
        snapshot = {"expires_at": NOW + 3600, "policy_digest": "policy-v1",
                    "discovered_executables": {"rt_work": BINARY_HASH}}
        current = {"rt_work": BINARY_HASH}
        cases = [
            (snapshot, NOW, "policy-v1", current, (False, "snapshot_fresh")),
            (None, NOW, "policy-v1", current, (True, "snapshot_missing")),
            (snapshot, NOW, "policy-v1", dict(current, rt_new="c" * 64),
             (True, "newly_installed_runtime_detected")),
            (snapshot, NOW, "policy-v1", {"rt_work": "d" * 64},
             (True, "executable_binary_changed")),
            (snapshot, NOW, "policy-v2", current, (True, "policy_digest_changed")),
            (snapshot, NOW + 3600, "policy-v1", current, (True, "snapshot_expired")),
        ]
        for saved, timestamp, policy, executables, expected in cases:
            assert should_refresh_capability_snapshot(
                saved, now_ts=timestamp, expected_policy_digest=policy,
                current_executables=executables,
            ) == expected
