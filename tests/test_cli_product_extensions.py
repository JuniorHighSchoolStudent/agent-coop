"""CLI coverage for config, onboard, dashboard, and architecture alignment."""
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import urlopen

from agent_coop import cli
from agent_coop.arch_layer_catalog import audit_architecture_catalog_and_imports
from agent_coop.dashboard_server import make_dashboard_server, probe_coop_dashboard_api


class ProductExtensionCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self._saved_service_env = (
            ('AGENT_COOP_DASHBOARD_SERVICE_PATH', os.environ.get('AGENT_COOP_DASHBOARD_SERVICE_PATH')),
            ('AGENT_COOP_WATCHDOG_TELEMETRY_PATH', os.environ.get('AGENT_COOP_WATCHDOG_TELEMETRY_PATH')),
        )
        os.environ['AGENT_COOP_DASHBOARD_SERVICE_PATH'] = str(self.root / 'dashboard-service.json')
        os.environ['AGENT_COOP_WATCHDOG_TELEMETRY_PATH'] = str(self.root / 'watchdog-telemetry.json')
        self.addCleanup(self._restore_service_env)
        self.repo = self.root / 'sample-repo'
        self.repo.mkdir()
        (self.repo / 'README.md').write_text('# sample-repo\n', encoding='utf-8')
        self.global_config = self.root / 'user-config.json'
        self.project_config = self.root / 'project-config.json'
        self.registry_path = self.root / 'onboarded-projects.json'
        self._saved_registry = os.environ.get('AGENT_COOP_REGISTRY_PATH')
        os.environ['AGENT_COOP_REGISTRY_PATH'] = str(self.registry_path)
        self.addCleanup(self._restore_registry)
        self._saved_no_browser = os.environ.get('AGENT_COOP_NO_BROWSER')
        os.environ['AGENT_COOP_NO_BROWSER'] = '1'
        self.addCleanup(self._restore_no_browser)

    def _restore_no_browser(self):
        if self._saved_no_browser is None:
            os.environ.pop('AGENT_COOP_NO_BROWSER', None)
            return
        os.environ['AGENT_COOP_NO_BROWSER'] = self._saved_no_browser

    def _restore_service_env(self):
        for key, saved in self._saved_service_env:
            if saved is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = saved

    def _restore_registry(self):
        if self._saved_registry is None:
            os.environ.pop('AGENT_COOP_REGISTRY_PATH', None)
        else:
            os.environ['AGENT_COOP_REGISTRY_PATH'] = self._saved_registry

    def _paths(self):
        return ['--project', str(self.repo), '--global-config', str(self.global_config),
                '--project-config', str(self.project_config)]

    def _run_config(self, action, *extra):
        stamp = len(list(self.root.glob('out-config-*.json')))
        out = self.root / f'out-config-{action}-{stamp}.json'
        code = cli.main(['config', action, *extra, *self._paths(), '--output', str(out)])
        return code, json.loads(out.read_text(encoding='utf-8'))

    def _invoke(self, argv):
        stamp = len(list(self.root.glob('cli-out-*.json')))
        out = self.root / f'cli-out-{stamp}.json'
        code = cli.main([*argv, '--output', str(out)])
        return code, json.loads(out.read_text(encoding='utf-8'))

    def _patch(self):
        return json.dumps({
            'pool_gates': {'pool-alpha': True, 'pool-beta': False},
            'pool_usage_weights': {'pool-alpha': 2.5, 'pool-beta': 0.5},
        })

    def _git(self, *args):
        subprocess.run(
            ['git', '-C', str(self.repo), *args], check=True, capture_output=True,
            text=True, encoding='utf-8')

    def test_onboard_observe_and_inspect_only(self):
        self._git('init')
        self._git('config', 'user.email', 'dev@example.com')
        self._git('config', 'user.name', 'dev')
        self._git('config', 'commit.gpgsign', 'false')
        self._git('add', '-A')
        self._git('commit', '-m', 'init')
        first = self.root / 'inspect-first.json'
        code = cli.main(['onboard', str(self.repo), '--inspect-only', '--output', str(first)])
        self.assertEqual(code, 0)
        snap = json.loads(first.read_text(encoding='utf-8'))
        self.assertFalse(snap['already_onboarded'])
        self.assertFalse((self.repo / '.agent-coop').exists())
        receipt_path = self.root / 'receipt.json'
        code = cli.main(['onboard', str(self.repo), '--mode', 'observe', '--project-id', 'sample-repo',
                         '--output', str(receipt_path)])
        self.assertEqual(code, 0)
        receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
        self.assertEqual(receipt['mode'], 'observe')
        self.assertEqual(receipt['project_id'], 'sample-repo')
        self.assertTrue(Path(receipt['config_path']).is_file())
        second = self.root / 'inspect-second.json'
        code = cli.main(['onboard', str(self.repo), '--inspect-only', '--output', str(second)])
        self.assertEqual(code, 0)
        again = json.loads(second.read_text(encoding='utf-8'))
        self.assertTrue(again['already_onboarded'])
        self.assertIn('README.md', again['protected_paths'])

    def test_config_show_preview_set_and_cas_conflict(self):
        code, shown = self._run_config('show')
        self.assertEqual(code, 0)
        self.assertEqual(shown['effective']['project_id'], 'sample-repo')
        code, preview = self._run_config('preview', '--patch-json', self._patch(), '--scope', 'project')
        self.assertEqual(code, 0)
        self.assertTrue(preview['ok'])
        self.assertEqual(preview['next_effective']['pool_usage_weights']['pool-alpha'], 2.5)
        self.assertFalse(self.project_config.exists())
        code, applied = self._run_config('set', '--patch-json', self._patch(), '--no-cas')
        self.assertEqual(code, 0)
        self.assertTrue(applied['applied'])
        gates = applied['effective_config']['effective']['pool_gates']
        self.assertTrue(gates['pool-alpha']['enabled'])
        self.assertFalse(gates['pool-beta']['enabled'])
        before = self.project_config.read_bytes()
        code, conflict = self._run_config(
            'set', '--patch-json', self._patch(), '--expected-sha256', 'ab' * 32)
        self.assertEqual(code, 2)
        self.assertEqual(conflict['code'], 'config_cas_conflict')
        self.assertEqual(self.project_config.read_bytes(), before)

    def test_dashboard_dump_snapshot_reflects_pool_policy(self):
        code, _applied = self._run_config('set', '--patch-json', self._patch(), '--no-cas')
        self.assertEqual(code, 0)
        snap_out = self.root / 'snapshot.json'
        code = cli.main(['dashboard', '--project', str(self.repo), '--dump-snapshot',
                         '--global-config', str(self.global_config),
                         '--project-config', str(self.project_config),
                         '--output', str(snap_out)])
        self.assertEqual(code, 0)
        snapshot = json.loads(snap_out.read_text(encoding='utf-8'))
        pools = {row['backend_pool_id']: row for row in snapshot['pools']}
        self.assertEqual(snapshot['schema'], 'agent-coop-dashboard-snapshot/1')
        self.assertEqual(pools['pool-alpha']['usage_weight'], 2.5)
        self.assertEqual(pools['pool-beta']['usage_weight'], 0.5)
        self.assertTrue(pools['pool-alpha']['configured_enabled'])
        self.assertTrue(pools['pool-alpha']['allowed'])
        self.assertFalse(pools['pool-beta']['configured_enabled'])
        self.assertFalse(pools['pool-beta']['allowed'])

    def test_mcp_empty_stdin_exits_zero(self):
        original = sys.stdin
        sys.stdin = io.TextIOWrapper(io.BytesIO(b''), encoding='utf-8')
        try:
            code = cli.main(['mcp', *self._paths()])
        finally:
            sys.stdin = original
        self.assertEqual(code, 0)

    def test_onboard_positional_matches_project_flag(self):
        common = ['--mode', 'observe', '--project-id', 'sample-repo']
        code_a, left = self._invoke(['onboard', str(self.repo), *common])
        code_b, right = self._invoke(['onboard', '--project', str(self.repo), *common, '--force'])
        self.assertEqual((code_a, code_b), (0, 0))
        binding = left['dashboard_binding']
        self.assertEqual(binding, right['dashboard_binding'])
        self.assertTrue(binding['dashboard_url'])
        self.assertTrue(binding['archify_workflow_url'])
        self.assertTrue(binding['start_server_command'])

    def test_dashboard_dump_positional_matches_project_flag(self):
        code, _applied = self._run_config('set', '--patch-json', self._patch(), '--no-cas')
        self.assertEqual(code, 0)
        shared = ['--dump-snapshot', '--global-config', str(self.global_config),
                  '--project-config', str(self.project_config)]
        code_a, left = self._invoke(['dashboard', str(self.repo), *shared])
        code_b, right = self._invoke(['dashboard', '--project', str(self.repo), *shared])
        self.assertEqual((code_a, code_b, left), (0, 0, right))

    def test_config_show_and_set_accept_position_flag_and_set_json(self):
        extra = ['--global-config', str(self.global_config), '--project-config', str(self.project_config)]
        shown = []
        for root_args in ([str(self.repo)], ['--project', str(self.repo)]):
            code, payload = self._invoke(['config', 'show', *root_args, *extra])
            self.assertEqual(code, 0)
            shown.append(payload['effective']['project_id'])
        self.assertEqual(shown, ['sample-repo', 'sample-repo'])
        patch = self._patch()
        for flag in ('--patch-json', '--set-json'):
            for root_args in ([str(self.repo)], ['--project', str(self.repo)]):
                code, applied = self._invoke(['config', 'set', *root_args, flag, patch, '--no-cas', *extra])
                self.assertEqual(code, 0)
                self.assertTrue(applied['applied'])

    def test_repository_architecture_catalog_is_aligned(self):
        root = Path(__file__).resolve().parent.parent
        result = audit_architecture_catalog_and_imports(root)
        self.assertTrue(result['aligned'], result)
        self.assertEqual(result['unmapped_modules'], [])
        self.assertEqual(result['dependency_violations'], [])
        self.assertEqual(result['total_modules'], 218)

    def test_cli_repeat_onboard_and_serve_reuses_running_dashboard_and_preserves_config(self):
        self._git('init')
        cfg_file = self.repo / '.git' / 'agent-coop' / 'project-config.json'
        cfg_file.parent.mkdir(parents=True)
        cfg_file.write_text(json.dumps({
            'schema': 'project-coop-config/1', 'project_id': 'sample-repo', 'mode': 'observe',
            'pool_usage_weights': {'pool-alpha': 8.0},
            'pool_gates': {'pool-beta': {'enabled': False, 'reason': 'paused'}}}), encoding='utf-8')
        before_bytes = cfg_file.read_bytes()
        code1, out1 = self._invoke(['onboard', str(self.repo), '--mode', 'observe'])
        self.assertEqual((code1, out1['onboarding_status'], out1['config_preserved']), (0, 'reused_existing', True))
        self.assertEqual(cfg_file.read_bytes(), before_bytes)
        code_strict, out_strict = self._invoke(['onboard', str(self.repo), '--strict-new'])
        self.assertEqual((code_strict, out_strict['code']), (2, 'already_onboarded'))
        srv, _token = make_dashboard_server(self.repo, port=0, registry_path=self.registry_path)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            live_port = srv.server_port
            ready = any(probe_coop_dashboard_api(live_port) for _ in range(25))
            self.assertTrue(ready)
            args = ['onboard', str(self.repo), '--serve', '--port', str(live_port), '--no-open']
            code_serve, out_serve = self._invoke(args)
            self.assertEqual((code_serve, out_serve['config_preserved']), (0, True))
            self.assertEqual(cfg_file.read_bytes(), before_bytes)
            url = f'http://127.0.0.1:{live_port}/api/v1/snapshot?project=sample-repo'
            with urlopen(url, timeout=5) as resp:
                snap = json.loads(resp.read().decode('utf-8'))
                self.assertEqual(resp.status, 200)
            pools = {row['backend_pool_id']: row['usage_weight'] for row in snap['pools']}
            self.assertEqual(pools['pool-alpha'], 8.0)
        finally:
            srv.shutdown()
            srv.server_close()
            thread.join(timeout=5)

    def test_decoupled_dashboard_service_lifecycle(self):
        from agent_coop.dashboard_service_manager import stop_dashboard_service
        import socket
        probe = socket.socket(); probe.bind(('127.0.0.1', 0)); port = str(probe.getsockname()[1]); probe.close()
        self.addCleanup(stop_dashboard_service, port=int(port))
        code, before = self._invoke(['dashboard', 'status', '--port', port])
        self.assertEqual(code, 0)
        self.assertIs(before['online'], False)
        code, started = self._invoke(['onboard', str(self.repo), '--serve', '--port', port, '--no-open'])
        self.assertEqual(code, 0)
        service = started['dashboard_service']
        self.assertIs(service['online'], True)
        self.assertIs(service['decoupled_from_dev_tasks'], True)
        live_port = str(service['port'])
        code, live = self._invoke(['dashboard', 'status', '--port', live_port])
        self.assertEqual(code, 0)
        self.assertIs(live['online'], True)
        code, stopped = self._invoke(['dashboard', 'stop', '--port', live_port])
        self.assertEqual(code, 0)
        self.assertIs(stopped['online'], False)
