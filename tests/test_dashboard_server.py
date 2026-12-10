"""Integration checks for the loopback dashboard."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from agent_coop.dashboard_server import make_dashboard_server


class DashboardServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.global_path = self.root / 'global.json'
        self.project_path = self.root / 'project.json'
        self.global_path.write_text(json.dumps({
            'pool_usage_weights': {'pool-alpha': 1.0},
            'pool_gates': {'pool-alpha': True}}), encoding='utf-8')
        self.server, self.token = make_dashboard_server(
            self.root, port=0, global_config_path=self.global_path,
            project_config_path=self.project_path, session_token='test-session')
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.temp.cleanup()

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
            with urlopen(request, timeout=10) as response:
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


if __name__ == '__main__':
    unittest.main()
