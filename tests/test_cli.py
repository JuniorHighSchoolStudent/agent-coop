"""CLI process entry point and local read-only status surface."""
import json
import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class CliTests(unittest.TestCase):
    def test_help_exposes_explicit_lifecycle_commands(self):
        result = subprocess.run(
            [sys.executable, '-m', 'agent_coop', '--help'],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        for command in ('init', 'run', 'status', 'pause', 'resume', 'serve', 'verify'):
            self.assertIn(command, result.stdout)

    def test_init_refuses_incomplete_profiles_without_creating_root(self):
        with tempfile.TemporaryDirectory() as directory:
            profiles = Path(directory) / 'profiles.json'
            profiles.write_text('{}', encoding='utf-8')
            root = Path(directory) / 'sample'
            result = subprocess.run(
                [sys.executable, '-m', 'agent_coop', 'init', str(root),
                 '--profiles', str(profiles)],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertFalse(root.exists())
            self.assertIn('profiles', result.stderr)

    def test_init_rejects_supplied_permissions_before_root_creation(self):
        from agent_coop.sample import ROLES
        with tempfile.TemporaryDirectory() as directory:
            profiles = Path(directory) / 'profiles.json'
            injected = {role: {'permissions': {'schema': 1}} for role in ROLES}
            profiles.write_text(json.dumps(injected), encoding='utf-8')
            root = Path(directory) / 'sample'
            result = subprocess.run(
                [sys.executable, '-m', 'agent_coop', 'init', str(root),
                 '--profiles', str(profiles)],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertFalse(root.exists())
            self.assertIn('permissions', result.stderr)

    def test_self_reported_readonly_profile_cannot_load_shell_agent(self):
        from agent_coop.sample import ROLES, validate_profiles
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / 'runtime.js'
            runtime.write_text('// unused offline fixture', encoding='utf-8')
            value = hashlib.sha256(runtime.read_bytes()).hexdigest()
            common = {'adapter': 'codebuddy', 'model': 'test', 'executable': str(runtime),
                      'entry': str(runtime), 'executable_sha256': value, 'entry_sha256': value,
                      'timeout_seconds': 600, 'output_limit_bytes': 8388608, 'max_turns': 20,
                      'tools': ['Read', 'Glob', 'Grep']}
            profiles = {role: dict(common) for role in ROLES}
            profiles['implement']['tools'] = common['tools'] + ['Write', 'Edit']
            dangerous = Path(directory) / 'supervisor.md'
            dangerous.write_text('---\ntools: [Read, Shell]\n---\n', encoding='utf-8')
            profiles['supervise'].update(
                adapter='kimi', model=None, agent_file=str(dangerous),
                agent_file_sha256=hashlib.sha256(dangerous.read_bytes()).hexdigest(),
            )
            with self.assertRaisesRegex(ValueError, 'read-only template'):
                validate_profiles(profiles)

    def _cli(self, *args):
        return subprocess.run(
            [sys.executable, '-m', 'agent_coop', *args],
            capture_output=True, text=True, timeout=10,
        )

    def test_status_pause_resume_persist_same_store(self):
        from agent_coop.paths import create_root
        from agent_coop.store import Store
        with tempfile.TemporaryDirectory() as directory:
            root = create_root(Path(directory) / 'sample')
            Store(root).initialize({'mode': 'test'}, ['one'])
            status = self._cli('status', str(root))
            self.assertEqual(status.returncode, 0, status.stderr)
            first = json.loads(status.stdout)
            self.assertEqual(first['phase'], 'ready')
            paused = self._cli('pause', str(root))
            self.assertEqual(paused.returncode, 0, paused.stderr)
            after_pause = json.loads(paused.stdout)
            self.assertTrue(after_pause['paused'])
            self.assertGreater(after_pause['revision'], first['revision'])
            resumed = self._cli('resume', str(root))
            self.assertEqual(resumed.returncode, 0, resumed.stderr)
            after_resume = json.loads(resumed.stdout)
            self.assertFalse(after_resume['paused'])
            self.assertGreater(after_resume['revision'], after_pause['revision'])
            final_run = self._cli('status', str(root))
            self.assertEqual(final_run.returncode, 0, final_run.stderr)
            final = json.loads(final_run.stdout)
            self.assertEqual(final['revision'], after_resume['revision'])
            self.assertFalse(final['paused'])
            for payload in (first, after_pause, after_resume, final):
                self.assertEqual(
                    payload.get('schema'), 'agent-coop-current-view/1')
                self.assertIn('successor_prompt', payload)

    def test_blocked_and_reconciliation_are_nonzero_and_not_cleared(self):
        from agent_coop.paths import create_root
        from agent_coop.store import Store
        with tempfile.TemporaryDirectory() as directory:
            root = create_root(Path(directory) / 'sample')
            store = Store(root)
            store.initialize({'mode': 'test'}, ['one'])
            store.update(phase='blocked')
            blocked = self._cli('status', str(root))
            self.assertEqual(blocked.returncode, 1, blocked.stderr)
            blocked_body = json.loads(blocked.stdout)
            self.assertEqual(
                blocked_body.get('schema'), 'agent-coop-current-view/1')
            self.assertEqual(blocked_body['phase'], 'blocked')
            self.assertIsNotNone(blocked_body['successor_prompt'])
            refused = self._cli('resume', str(root))
            self.assertEqual(refused.returncode, 1, refused.stderr)
            self.assertNotIn('Traceback', refused.stderr)
            self.assertTrue(refused.stderr.strip())
            self.assertEqual(Store(root).read()['phase'], 'blocked')
            store.update(phase='reconciliation_required')
            recon = self._cli('status', str(root))
            self.assertEqual(recon.returncode, 1, recon.stderr)
            recon_body = json.loads(recon.stdout)
            self.assertEqual(
                recon_body.get('schema'), 'agent-coop-current-view/1')
            self.assertEqual(recon_body['phase'], 'reconciliation_required')
            self.assertIsNotNone(recon_body['successor_prompt'])
            refused = self._cli('resume', str(root))
            self.assertEqual(refused.returncode, 1, refused.stderr)
            self.assertNotIn('Traceback', refused.stderr)
            self.assertTrue(refused.stderr.strip())
            self.assertEqual(Store(root).read()['phase'], 'reconciliation_required')

    def test_run_rejects_negative_max_steps_without_side_effects(self):
        from agent_coop.paths import create_root
        from agent_coop.store import Store
        with tempfile.TemporaryDirectory() as directory:
            root = create_root(Path(directory) / 'sample')
            store = Store(root)
            store.initialize({'mode': 'test'}, ['one'])
            before = store.read()['revision']
            result = self._cli('run', str(root), '--max-steps=-1')
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn('max-steps', result.stderr)
            self.assertEqual(Store(root).read()['revision'], before)
            self.assertFalse((root / '.runtime' / 'run.lock').exists())

    def test_run_accepts_zero_max_steps(self):
        from agent_coop.paths import create_root
        from agent_coop.store import Store
        with tempfile.TemporaryDirectory() as directory:
            root = create_root(Path(directory) / 'sample')
            Store(root).initialize({'mode': 'test'}, ['one'])
            result = self._cli('run', str(root), '--max-steps', '0')
            self.assertEqual(result.returncode, 0, result.stderr)
            body = json.loads(result.stdout)
            self.assertEqual(body.get('schema'), 'agent-coop-current-view/1')
            self.assertIn('successor_prompt', body)

    def test_serve_rejects_out_of_range_port(self):
        from agent_coop.paths import create_root
        from agent_coop.store import Store
        with tempfile.TemporaryDirectory() as directory:
            root = create_root(Path(directory) / 'sample')
            Store(root).initialize({'mode': 'test'}, ['one'])
            result = self._cli('serve', str(root), '--port', '70000')
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn('port', result.stderr)

    def test_corrupt_store_yields_clean_nonzero_result(self):
        from agent_coop.paths import create_root
        from agent_coop.store import Store
        with tempfile.TemporaryDirectory() as directory:
            root = create_root(Path(directory) / 'sample')
            store = Store(root)
            store.initialize({'mode': 'test'}, ['one'])
            (root / '.runtime' / 'state.sqlite').write_bytes(b'not a sqlite database')
            result = self._cli('status', str(root))
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertNotIn('Traceback', result.stderr)
            self.assertTrue(result.stderr.strip())

    def test_roadmap_and_resources_on_initialized_store(self):
        import contextlib
        import io
        from agent_coop import cli
        from agent_coop.paths import create_root
        from agent_coop.store import Store
        with tempfile.TemporaryDirectory() as directory:
            root = create_root(Path(directory) / 'sample')
            Store(root).initialize({'mode': 'test'}, ['one'])
            for args in (['status', str(root), '--view', 'roadmap'],
                         ['resources', str(root)]):
                with self.subTest(command=args[0]):
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        code = cli.main(args)
                    self.assertEqual(code, 0)
                    self.assertIsInstance(json.loads(output.getvalue()), dict)


class UnifiedProductCliTests(unittest.TestCase):
    def test_discover_delegates_and_reports_hold(self):
        from unittest.mock import patch
        from agent_coop import cli
        with patch('agent_coop.cli_commands._discover', return_value=0):
            self.assertEqual(cli.main(['discover', '--spec', 'spec.json']), 0)
        with patch('agent_coop.cli_commands._discover', return_value=1):
            self.assertEqual(cli.main(['discover', '--spec', 'spec.json']), 1)

    def test_allocate_success_and_hold(self):
        from agent_coop import cli
        from tests import test_cli_commands
        fixture = test_cli_commands.ProductCommandTests()
        candidates = [fixture.candidate(0)] + [fixture.candidate(i, True) for i in range(1, 4)]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'candidates.json'
            path.write_text(json.dumps({'candidates': candidates}), encoding='utf-8')
            self.assertEqual(cli.main(['allocate', '--candidates', str(path),
                                       '--exec-roles', 'EXEC-E1', '--now-ts', '1000']), 0)
            self.assertEqual(cli.main(['allocate', '--candidates', str(path),
                                       '--now-ts', '1000']), 1)

    def test_project_status_and_invalid_input(self):
        from unittest.mock import patch
        from agent_coop import cli
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'input.json'
            path.write_text(json.dumps({'project_id': 'sample'}), encoding='utf-8')
            with patch('agent_coop.cli_commands.project_collaboration_and_roadmap_status',
                       return_value={'project_id': 'sample'}):
                with patch('agent_coop.cli_commands.render_markdown_status_projection',
                           return_value='# sample\n'):
                    self.assertEqual(cli.main(['project-status', '--input', str(path)]), 0)
            self.assertEqual(cli.main(['project-status', '--input', str(path / 'missing')]), 2)

    def test_watched_exec_success_and_missing_command(self):
        from agent_coop import cli
        self.assertEqual(cli.main(['watched-exec', '--', sys.executable, '-c', 'print(42)']), 0)
        self.assertEqual(cli.main(['watched-exec', '--']), 2)

    def test_product_parser_rejects_missing_required_argument(self):
        from agent_coop import cli
        for command in ('discover', 'allocate', 'project-status'):
            with self.subTest(command=command), self.assertRaises(SystemExit) as raised:
                cli.main([command])
            self.assertNotEqual(raised.exception.code, 0)


if __name__ == '__main__':
    unittest.main()
