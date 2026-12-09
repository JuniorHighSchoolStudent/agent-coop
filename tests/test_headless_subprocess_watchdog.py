import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from agent_coop.headless_subprocess_watchdog import (
    WatchdogConfigError,
    WatchdogExecutionError,
    WatchdogTamperError,
    build_headless_env,
    compile_headless_argv,
    make_watched_probe_driver,
    run_watched_headless_subprocess,
)
from agent_coop.runtime_environment_discovery import discover_user_environment


class HeadlessSubprocessWatchdogTests(unittest.TestCase):
    def assert_config_error(self, code, **kwargs):
        with self.assertRaises(WatchdogConfigError) as caught:
            run_watched_headless_subprocess(**kwargs)
        self.assertEqual(caught.exception.code, code)

    def assert_driver_config_error(self, code, **kwargs):
        with self.assertRaises(WatchdogConfigError) as caught:
            make_watched_probe_driver(
                argv_builder=lambda spec, exe: [exe],
                response_parser=lambda spec, exe, out: out, **kwargs,
            )
        self.assertEqual(caught.exception.code, code)

    def test_config_validation_fails_closed(self):
        good = [sys.executable, "-c", "pass"]
        for argv in ("echo hello", [], ["bad\x00argument"]):
            with self.subTest(argv=argv):
                self.assert_config_error("invalid_argv", argv=argv)
        for flags in ("--no-config", ["bad\x00flag"], [42]):
            with self.subTest(flags=flags):
                self.assert_config_error("invalid_isolation_flags", argv=good, isolation_flags=flags)
        for key in ("idle_timeout_sec", "wall_timeout_sec", "poll_interval_sec"):
            for value in (True, math.nan, 0, -1):
                with self.subTest(key=key, value=value):
                    self.assert_config_error("invalid_timeout", argv=good, **{key: value})
        self.assert_config_error("invalid_stdin_payload", argv=good, stdin_bytes="text")
        self.assert_config_error("conflicting_env_policy", argv=good,
                                 blocked_env_keys=("BLOCKED",), forced_env={"BLOCKED": "value"})
        self.assert_config_error("ambiguous_cwd_policy", argv=good, cwd=os.getcwd(),
                                 use_isolated_scratch_cwd=True)
        for key in ("artifact_validator",):
            with self.subTest(callback=key):
                self.assert_config_error("invalid_probe_callbacks", argv=good, **{key: 42})
        for key in ("argv_builder", "response_parser"):
            args = {"argv_builder": lambda spec, exe: [exe],
                    "response_parser": lambda spec, exe, out: out}
            args[key] = 42
            with self.subTest(callback=key), self.assertRaises(WatchdogConfigError) as caught:
                make_watched_probe_driver(**args)
            self.assertEqual(caught.exception.code, "invalid_probe_callbacks")
        for code, kwargs in (
            ("invalid_timeout", {"idle_timeout_sec": 0}),
            ("invalid_isolation_flags", {"isolation_flags": "--bad"}),
            ("conflicting_env_policy", {"blocked_env_keys": ("X",), "forced_env": {"X": "1"}}),
            ("invalid_protected_paths", {"protected_paths": "not-a-seq"}),
        ):
            with self.subTest(factory_policy=code):
                self.assert_driver_config_error(code, **kwargs)

    def test_transient_winerror32_on_tempdir_cleanup_preserves_outcome(self):
        real_rmtree = shutil.rmtree
        calls = []

        def transient_rmtree(path, *args, **kwargs):
            calls.append(path)
            if len(calls) == 1:
                raise PermissionError(13, 'WinError 32')
            return real_rmtree(path, *args, **kwargs)

        with patch("agent_coop.headless_subprocess_watchdog.shutil.rmtree", side_effect=transient_rmtree):
            outcome = run_watched_headless_subprocess([sys.executable, "-c", "pass"])
        self.assertEqual(outcome["status"], "completed")
        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual(calls[0], calls[1])

    def test_open_stdin_reader_gets_immediate_eof_and_large_payload_eof(self):
        program = (
            "import sys; data = sys.stdin.buffer.read(); "
            "sys.stdout.buffer.write(str(len(data)).encode())"
        )
        for payload, expected in ((None, b"0"), (b"x" * 150000, b"150000")):
            with self.subTest(size=0 if payload is None else len(payload)):
                start = time.monotonic()
                outcome = run_watched_headless_subprocess(
                    argv=[sys.executable, "-c", program], stdin_bytes=payload,
                    idle_timeout_sec=2.0, wall_timeout_sec=5.0,
                )
                self.assertLess(time.monotonic() - start, 3.0)
                self.assertEqual(outcome["status"], "completed")
                self.assertEqual(outcome["stdout_bytes"], expected)
                self.assertIs(outcome["qualified_stop_proven"], True)

    def test_silent_hung_parent_and_grandchild_tree_killed_by_idle_watchdog(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "held.lock"
            ready = Path(tmp) / "ready"
            grandchild = (
                "import pathlib,sys,time; "
                "f=open(sys.argv[1],'wb'); f.write(str(__import__('os').getpid()).encode()); "
                "f.flush(); pathlib.Path(sys.argv[2]).write_text('ready'); time.sleep(60)"
            )
            parent = (
                "import pathlib,subprocess,sys,time\n"
                "subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2],sys.argv[3]])\n"
                "while not pathlib.Path(sys.argv[3]).exists(): time.sleep(0.01)\n"
                "time.sleep(60)\n"
            )
            outcome = run_watched_headless_subprocess(
                argv=[sys.executable, "-c", parent, grandchild, str(lock), str(ready)],
                idle_timeout_sec=0.5, wall_timeout_sec=20.0, poll_interval_sec=0.05,
            )
            self.assertTrue(ready.exists(), "grandchild never acquired the file")
            self.assertEqual(outcome["status"], "idle_stalled")
            self.assertLess(outcome["elapsed_sec"], 8.0)
            self.assertIs(outcome["killed_tree"], True)
            self.assertIs(outcome["qualified_stop_proven"], True)
            lock.unlink()
            self.assertFalse(lock.exists())

    def test_chatty_infinite_output_never_deadlocks_pipes_and_hits_wall_timeout(self):
        program = (
            "import sys,time\n"
            "while True:\n"
            " sys.stdout.buffer.write(b'A'*32768); sys.stdout.buffer.flush()\n"
            " sys.stderr.buffer.write(b'A'*32768); sys.stderr.buffer.flush()\n"
            " time.sleep(0.04)\n"
        )
        outcome = run_watched_headless_subprocess(
            argv=[sys.executable, "-c", program], idle_timeout_sec=0.25,
            wall_timeout_sec=0.85, poll_interval_sec=0.04,
        )
        self.assertEqual(outcome["status"], "wall_timed_out")
        self.assertGreaterEqual(outcome["elapsed_sec"], 0.75)
        self.assertIs(outcome["killed_tree"], True)
        self.assertIs(outcome["qualified_stop_proven"], True)
        self.assertGreaterEqual(len(outcome["stdout_bytes"]), 32768)
        self.assertGreater(len(outcome["stdout_bytes"]) + len(outcome["stderr_bytes"]), 256 * 1024)

    def test_early_valid_completion_artifact_reaps_lingering_helper_and_invalid_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            artifact = Path(tmp) / "result.json"
            validator = lambda raw: json.loads(raw.decode("utf-8")).get("ok") is True
            program = "import pathlib,sys,time; pathlib.Path(sys.argv[1]).write_bytes(b'{\"ok\": true}'); time.sleep(60)"
            outcome = run_watched_headless_subprocess(
                argv=[sys.executable, "-c", program, str(artifact)],
                completion_artifact_path=artifact, artifact_validator=validator,
                artifact_grace_sec=0.2, idle_timeout_sec=10.0, wall_timeout_sec=20.0,
            )
            self.assertEqual(outcome["status"], "completed")
            self.assertIs(outcome["reaped_after_artifact"], True)
            self.assertIs(outcome["qualified_stop_proven"], True)
            self.assertLess(outcome["elapsed_sec"], 8.0)
            artifact.unlink()
            invalid = "import pathlib,sys; pathlib.Path(sys.argv[1]).write_bytes(b'not-json')"
            outcome = run_watched_headless_subprocess(
                argv=[sys.executable, "-c", invalid, str(artifact)],
                completion_artifact_path=artifact, artifact_validator=validator,
                idle_timeout_sec=3.0, wall_timeout_sec=5.0,
            )
            self.assertEqual(outcome["status"], "artifact_invalid")

    def test_headless_env_case_insensitive_blocking_isolation_flags_and_scratch_cwd(self):
        before = dict(os.environ)
        source = {"Desktop_Pipe": "1", "KEEP_ME": "yes"}
        env = build_headless_env(
            source, blocked_env_keys=("desktop_pipe",), forced_env={"MODE": "headless"}
        )
        self.assertEqual(dict(os.environ), before)
        self.assertEqual(source, {"Desktop_Pipe": "1", "KEEP_ME": "yes"})
        self.assertEqual("Desktop_Pipe" in env, os.name != "nt")
        self.assertEqual(env["KEEP_ME"], "yes")
        for key, value in {"CI": "1", "TERM": "dumb", "NO_COLOR": "1", "MODE": "headless"}.items():
            self.assertEqual(env[key], value)
        exact = build_headless_env(source, blocked_env_keys=("Desktop_Pipe",))
        self.assertNotIn("Desktop_Pipe", exact)
        program = "import json,os,sys; print(json.dumps({'cwd':os.getcwd(),'args':sys.argv[1:]}))"
        argv = [sys.executable, "-c", program]
        compiled = compile_headless_argv(argv, isolation_flags=("--no-config",))
        self.assertIn("--no-config", compiled)
        outcome = run_watched_headless_subprocess(
            argv=argv, isolation_flags=("--no-config",), use_isolated_scratch_cwd=True,
            idle_timeout_sec=3.0, wall_timeout_sec=5.0,
        )
        self.assertEqual(outcome["status"], "completed")
        data = json.loads(outcome["stdout_bytes"].decode("utf-8"))
        self.assertIn("--no-config", data["args"])
        self.assertNotEqual(os.path.normcase(data["cwd"]), os.path.normcase(os.getcwd()))
        self.assertEqual(os.path.normcase(data["cwd"]), os.path.normcase(str(outcome["scratch_cwd"])))

    def test_protected_directory_mutation_raises_workspace_tamper_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            protected = Path(tmp) / "protected"
            protected.mkdir()
            pinned = protected / "pinned.txt"
            pinned.write_bytes(b"immutable")
            program = "import pathlib,sys; pathlib.Path(sys.argv[1]).write_bytes(b'tampered')"
            with self.assertRaises(WatchdogTamperError) as caught:
                run_watched_headless_subprocess(
                    argv=[sys.executable, "-c", program, str(pinned)],
                    protected_paths=[protected], idle_timeout_sec=3.0, wall_timeout_sec=5.0,
                )
            self.assertEqual(caught.exception.code, "workspace_tamper_detected")
            drift = [str(path) for path in caught.exception.drifted_paths]
            self.assertTrue(any("pinned.txt" in path or str(protected) in path for path in drift))

    def test_protected_root_replaced_with_junction_or_link_raises_tamper(self):
        with tempfile.TemporaryDirectory() as tmp:
            protected, target = Path(tmp) / "protected_root", Path(tmp) / "decoy_root"
            protected.mkdir()
            target.mkdir()
            (protected / "a.txt").write_bytes(b"safe")
            pre_link = Path(tmp) / "pre_link"
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(pre_link), str(target)],
                               check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                os.symlink(target, pre_link)
            with self.assertRaises(WatchdogConfigError) as caught:
                run_watched_headless_subprocess([sys.executable, "-c", "pass"], protected_paths=[pre_link])
            self.assertEqual(caught.exception.code, "invalid_protected_paths")
            program = (
                "import os,shutil,subprocess,sys\n"
                "shutil.rmtree(sys.argv[1])\n"
                "if os.name == 'nt':\n"
                " subprocess.run(['cmd','/c','mklink','/J',sys.argv[1],sys.argv[2]],check=True)\n"
                "else:\n os.symlink(sys.argv[2],sys.argv[1])\n"
            )
            with self.assertRaises(WatchdogTamperError) as caught:
                run_watched_headless_subprocess(
                    [sys.executable, "-c", program, str(protected), str(target)], protected_paths=[protected])
            self.assertEqual(caught.exception.code, "workspace_tamper_detected")
            self.assertIn(str(protected), [str(p) for p in caught.exception.drifted_paths])
            self.assertIsNotNone(caught.exception.outcome)

    def test_watched_probe_driver_quarantines_hanging_runtime_and_discovers_healthy_pool(self):
        with tempfile.TemporaryDirectory() as tmp:
            temp_bin = Path(tmp)
            hung, healthy = temp_bin / "hung_rt.py", temp_bin / "healthy_rt.py"
            hung.write_text("import sys,time; sys.stdin.read(); time.sleep(60)\n", encoding="utf-8")
            result = {"auth_ok": True, "runtime_version": "1.0.0", "account_group_id": "pool-healthy",
                      "models": [{"model_id": "alpha-1", "permission_set_id": "readonly_zero_shell_zero_write",
                                  "handshake_rc": 0, "readonly_invocation_rc": 0, "raw_output_sha256": "a" * 64}]}
            healthy.write_text("import json; print(json.dumps(" + repr(result) + "))\n", encoding="utf-8")
            driver = make_watched_probe_driver(
                argv_builder=lambda spec, exe: [sys.executable, exe],
                response_parser=lambda spec, exe, out: json.loads(out["stdout_bytes"].decode("utf-8")),
                idle_timeout_sec=0.4, wall_timeout_sec=5.0,
            )
            specs = [
                {"runtime_id": "hung-runtime", "executable_names": (hung.name,), "account_group_id": "pool-hung"},
                {"runtime_id": "healthy-runtime", "executable_names": (healthy.name,), "account_group_id": "pool-healthy"},
            ]
            start = time.monotonic()
            snap = discover_user_environment(
                adapter_specs=specs, probe_driver=driver,
                lineage_policy={"exact_map": {"alpha-1": "family-a"}},
                tier_policy={"exact_tiers": {"alpha-1": "tier_e1"}},
                now_ts=1000, extra_search_dirs=[str(temp_bin)],
            )
            self.assertLess(time.monotonic() - start, 8.0)
            excluded = [item for item in snap["quarantined_profiles"] if item["runtime_id"] == "hung-runtime"]
            self.assertEqual(len(excluded), 1)
            self.assertEqual(excluded[0]["exclusion_code"], "catalog_probe_failed")
            self.assertEqual(len(snap["dispatchable_profiles"]), 1)
            profile = snap["dispatchable_profiles"][0]
            self.assertEqual(profile["runtime_id"], "healthy-runtime")
            self.assertEqual(profile["exact_model_id"], "alpha-1")
            self.assertEqual(profile["origin_family"], "family-a")
            self.assertEqual(profile["evidence_tier"], "verified_readonly_invocation")
            self.assertRegex(profile["executable_sha256"], re.compile(r"^[0-9a-f]{64}$"))
            self.assertEqual(profile["executable_sha256"], snap["discovered_executables"]["healthy-runtime"])


if __name__ == "__main__":
    unittest.main()
