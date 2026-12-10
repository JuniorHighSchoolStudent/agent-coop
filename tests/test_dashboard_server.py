"""Integration checks for the loopback dashboard."""
import contextlib
import io
import json
import os
import socket
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from agent_coop.cli import main as handle_product_extension_command
from agent_coop.dashboard_server import make_dashboard_server, probe_coop_dashboard_api, serve_dashboard
from agent_coop.dashboard_snapshot_service import build_dashboard_snapshot
from agent_coop.mcp_stdio_server import handle_mcp_request
from agent_coop.project_external_onboarder import onboard_external_project


class DashboardServerTests(unittest.TestCase):
    def setUp(self):
        self._saved_no_browser = os.environ.get('AGENT_COOP_NO_BROWSER')
        os.environ['AGENT_COOP_NO_BROWSER'] = '1'
        self.addCleanup(self._restore_no_browser)
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.global_path = self.root / 'global.json'
        self.project_path = self.root / 'project.json'
        self.registry_path = self.root / 'registry.json'
        self.global_path.write_text(json.dumps({
            'pool_usage_weights': {'pool-alpha': 1.0},
            'pool_gates': {'pool-alpha': True}}), encoding='utf-8')
        self.server, self.token = make_dashboard_server(
            self.root, port=0, global_config_path=self.global_path,
            project_config_path=self.project_path, session_token='test-session',
            registry_path=self.registry_path)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self._restore_no_browser()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.temp.cleanup()

    def _restore_no_browser(self):
        if self._saved_no_browser is None:
            os.environ.pop('AGENT_COOP_NO_BROWSER', None)
            return
        os.environ['AGENT_COOP_NO_BROWSER'] = self._saved_no_browser

    def request(self, path, body=None, token=None):
        headers = {}
        data = None
        if body is not None:
            data = json.dumps(body).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        if token is not None:
            headers['X-Coop-Session-Token'] = token
        request = Request(self.base + path, data=data, headers=headers)
        try:
            with urlopen(request, timeout=40) as response:
                return response.status, response.read().decode('utf-8')
        except HTTPError as error:
            return error.code, error.read().decode('utf-8')

    def test_reads_and_events(self):
        status, html = self.request('/')
        self.assertEqual(status, 200)
        self.assertIn('content="test-session"', html)
        self.assertIn('Pool Gates &amp; Usage Weights Radar', html)
        self.assertIn('Governed Docs Health', html)
        status, raw = self.request('/api/v1/snapshot')
        snapshot = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertEqual(snapshot['pools'][0]['usage_weight'], 1.0)
        self.assertEqual(snapshot['config_view']['provenance']['pool_gates'], 'global')
        self.assertEqual(len(snapshot['snapshot_revision_digest']), 64)
        status, raw = self.request('/api/v1/events?once=1')
        self.assertEqual(status, 200)
        self.assertTrue(raw.startswith('event: snapshot\ndata: '))
        event = json.loads(raw.split('\ndata: ', 1)[1].strip())
        self.assertEqual(event['schema'], 'agent-coop-dashboard-snapshot/1')

    def test_preview_apply_and_cas(self):
        patch = {'pool_gates': {'pool-alpha': False},
                 'pool_usage_weights': {'pool-alpha': 0.5}}
        body = {'patch': patch, 'target_scope': 'project'}
        for path in ('/api/v1/config/preview', '/api/v1/config/apply'):
            for token in (None, 'incorrect'):
                status, raw = self.request(path, body, token)
                self.assertEqual(status, 403)
                self.assertEqual(json.loads(raw)['error'], 'forbidden_csrf_token')
        status, raw = self.request('/api/v1/config/preview', body, self.token)
        self.assertEqual(status, 200)
        preview = json.loads(raw)
        apply_body = {**body, 'expected_sha256': preview['base_sha256']}
        status, raw = self.request('/api/v1/config/apply', apply_body, self.token)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)['applied'])
        saved = json.loads(self.project_path.read_text(encoding='utf-8'))
        self.assertEqual(saved['pool_usage_weights']['pool-alpha'], 0.5)
        self.assertFalse(saved['pool_gates']['pool-alpha'])
        status, raw = self.request('/api/v1/config/apply', apply_body, self.token)
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(raw)['error'], 'config_cas_conflict')

    def test_doc_audit_snapshot_http_cli_and_mcp(self):
        (self.root / 'docs').mkdir()
        (self.root / 'docs' / 'roadmap.md').write_text('# Roadmap\n', encoding='utf-8')
        (self.root / 'README.md').write_text('# Notes\n', encoding='utf-8')
        snap = build_dashboard_snapshot(
            self.root, global_config_path=self.global_path,
            project_config_path=self.project_path, run_doc_audit=True)
        self.assertIsInstance(snap['doc_audit']['aligned'], bool)
        self.assertTrue(snap['project_id'])
        status, raw = self.request('/api/v1/snapshot?doc_audit=1')
        self.assertEqual(status, 200)
        self.assertIsInstance(json.loads(raw)['doc_audit']['aligned'], bool)
        argv = ['dashboard', '--project', str(self.root), '--global-config',
                str(self.global_path), '--project-config', str(self.project_path),
                '--dump-snapshot', '--doc-audit']
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = handle_product_extension_command(argv)
        self.assertEqual(code, 0)
        self.assertIn('aligned', json.loads(buf.getvalue())['doc_audit'])
        message = {'jsonrpc': '2.0', 'id': 9, 'method': 'tools/call', 'params': {
            'name': 'coop_status_snapshot', 'arguments': {'run_doc_audit': True}}}
        reply = handle_mcp_request(
            message, project_root=self.root, global_config_path=self.global_path,
            project_config_path=self.project_path)
        self.assertFalse(reply['result']['isError'])
        audit = reply['result']['structuredContent']['doc_audit']
        self.assertIn('aligned', audit)

    def _apply_project(self, patch):
        body = {'patch': patch, 'target_scope': 'project'}
        status, raw = self.request('/api/v1/config/preview', body, self.token)
        self.assertEqual(status, 200)
        body['expected_sha256'] = json.loads(raw)['base_sha256']
        status, raw = self.request('/api/v1/config/apply', body, self.token)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)['applied'])

    def test_swimlane_ui_and_archify_endpoints(self):
        status, html = self.request('/')
        self.assertEqual(status, 200)
        for marker in ('id="swimlane-svg"', 'id="passport-panel"', 'id="archify-frame"', 'drawSwimlanes'):
            self.assertIn(marker, html)
        lanes = [
            {'id': 'ui', 'label': 'Web Storefront'},
            {'id': 'api', 'label': 'Order Service'},
            {'id': 'db', 'label': 'Order Database'},
        ]
        stages = [
            {'id': 'schema_v1', 'lane_id': 'db', 'depends_on': []},
            {'id': 'order_api', 'lane_id': 'api', 'depends_on': ['schema_v1']},
            {'id': 'checkout_ui', 'lane_id': 'ui', 'depends_on': ['order_api']},
        ]
        self._apply_project({'swimlanes': lanes, 'workflow_stages': stages})
        status, raw = self.request('/api/v1/snapshot')
        topo = json.loads(raw)['swimlane_topology']
        labels = ['Web Storefront', 'Order Service', 'Order Database']
        self.assertEqual(status, 200)
        self.assertEqual(topo['topology_source'], 'project_config_swimlanes')
        self.assertEqual([item['label'] for item in topo['lanes']], labels)
        self.assertEqual(topo['cross_lane_edge_count'], 2)
        status, raw = self.request('/api/v1/archify/spec')
        spec = json.loads(raw)['spec']
        self.assertEqual([item['label'] for item in spec['lanes']], labels)
        status, page = self.request('/archify/workflow')
        self.assertEqual(status, 200)
        self.assertIn('Web Storefront', page)
        self.assertIn('Order Service', page)

    def test_multi_project_registry_switching_and_allowlist(self):
        shop = self.root / 'shop-service'
        shop.mkdir()
        (shop / 'migrations').mkdir()
        (shop / 'frontend').mkdir()
        (shop / 'README.md').write_text('# shop\n', encoding='utf-8')
        onboard_external_project(
            shop, mode='observe', project_id='shop-service', registry_path=self.registry_path)
        status, html = self.request('/')
        self.assertEqual(status, 200)
        self.assertIn('id="project-switcher"', html)
        self.assertIn('id="bound-root"', html)
        status, raw = self.request('/api/v1/projects')
        ids = {item['project_id'] for item in json.loads(raw)['projects']}
        self.assertEqual(status, 200)
        self.assertIn(self.root.resolve().name, ids)
        self.assertIn('shop-service', ids)
        status, raw = self.request('/api/v1/snapshot?project=shop-service')
        snap = json.loads(raw)
        lanes = {lane['id'] for lane in snap['swimlane_topology']['lanes']}
        self.assertEqual(snap['project_id'], 'shop-service')
        self.assertEqual(snap['bound_project']['target_root'], str(shop.resolve()))
        self.assertTrue({'migrations', 'frontend'} <= lanes)
        self.assertEqual(status, 200)
        status, page = self.request('/archify/workflow?project=shop-service')
        self.assertEqual(status, 200)
        self.assertIn('shop-service', page)
        status, raw = self.request('/api/v1/snapshot?project=../unregistered')
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)['error'], 'unknown_registered_project')
        status, raw = self.request('/api/v1/events?once=1&project=../unregistered')
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)['error'], 'unknown_registered_project')

    def test_serve_dashboard_reuses_live_server_and_falls_back_on_foreign_socket(self):
        self.assertTrue(probe_coop_dashboard_api(self.server.server_port))
        extra = self.root / 'extra-proj'
        extra.mkdir()
        (extra / '.agent-coop').mkdir()
        cfg = extra / '.agent-coop' / 'project-config.json'
        cfg.write_text(json.dumps({
            'schema': 'project-coop-config/1', 'project_id': 'extra-proj', 'mode': 'observe',
            'pool_usage_weights': {'pool-alpha': 4.5}}), encoding='utf-8')
        onboard_external_project(extra, mode='observe', registry_path=self.registry_path)
        binding = serve_dashboard(
            extra, port=self.server.server_port, registry_path=self.registry_path,
            open_browser=False, project_id='extra-proj')
        self.assertIs(binding['reused_running_server'], True)
        self.assertEqual(binding['port'], self.server.server_port)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(sock.close)
        sock.bind(('127.0.0.1', 0))
        busy_port = sock.getsockname()[1]
        sock.listen(1)
        self.assertFalse(probe_coop_dashboard_api(busy_port))
        saved_serve = ThreadingHTTPServer.serve_forever

        def _skip_serve(self, poll_interval=0.5):
            return None

        ThreadingHTTPServer.serve_forever = _skip_serve
        try:
            fallen = serve_dashboard(
                extra, port=busy_port, registry_path=self.registry_path,
                open_browser=False, project_id='extra-proj')
        finally:
            ThreadingHTTPServer.serve_forever = saved_serve
        self.assertIs(fallen['reused_running_server'], False)
        self.assertNotEqual(fallen['port'], busy_port)


if __name__ == '__main__':
    unittest.main()
