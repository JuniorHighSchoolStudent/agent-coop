"""Loopback HTTP and event stream for the dashboard."""
from __future__ import annotations

import hmac
import json
import secrets
import threading
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .dashboard_archify_bridge import (
    build_archify_workflow_spec, discover_archify_renderer, render_archify_workflow_html,
)
from .dashboard_snapshot_service import (
    apply_dashboard_config, build_dashboard_snapshot, preview_dashboard_config,
)
from .dashboard_ui_assets import render_dashboard_html


class _DashboardServer(ThreadingHTTPServer):
    daemon_threads = True


class _DashboardHandler(BaseHTTPRequestHandler):
    def _send(self, status, body, kind='application/json; charset=utf-8'):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Connection', 'close')
        self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    def _snapshot(self, audit=False):
        state = self.server.coop_state
        return build_dashboard_snapshot(
            state['root'], run_doc_audit=audit, **state['snapshot_options'])

    def _events(self, once):
        state = self.server.coop_state
        changed = state['changed']
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
        self.send_header('Cache-Control', 'no-cache')
        self.end_headers()
        last = None
        try:
            while True:
                with changed:
                    current = state['version']
                snapshot = self._snapshot()
                digest = snapshot['snapshot_revision_digest']
                if digest != last:
                    data = json.dumps(snapshot, ensure_ascii=False, separators=(',', ':'))
                    self.wfile.write(('event: snapshot\ndata: ' + data + '\n\n').encode('utf-8'))
                    last = digest
                else:
                    self.wfile.write(b': heartbeat\n\n')
                self.wfile.flush()
                if once:
                    return
                with changed:
                    changed.wait_for(lambda: state['version'] != current, timeout=5)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return

    def _send_html(self, page):
        self._send(200, page.encode('utf-8'), 'text/html; charset=utf-8')

    def _send_home(self):
        state = self.server.coop_state
        self._send_html(render_dashboard_html(state['token'], state['root'].name))

    def _send_archify_spec(self):
        snap = self._snapshot()
        self._send(200, {
            'available': discover_archify_renderer() is not None,
            'spec': build_archify_workflow_spec(snap),
        })

    def _archify_fallback(self, reason):
        detail = escape(str(reason or 'unavailable'))
        link = '<a href="/api/v1/archify/spec">Archify spec</a>'
        return f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Archify workflow</title></head><body><p>{detail}</p><p>{link}</p></body></html>'

    def _send_archify_workflow(self):
        res = render_archify_workflow_html(self._snapshot())
        if res['rendered'] is True and res['html']:
            self._send_html(res['html'])
            return
        self._send_html(self._archify_fallback(res.get('reason')))

    def do_GET(self):
        parts = urlsplit(self.path)
        query = parse_qs(parts.query)
        try:
            if parts.path == '/':
                self._send_home()
            elif parts.path == '/api/v1/snapshot':
                self._send(200, self._snapshot(query.get('doc_audit') == ['1']))
            elif parts.path == '/api/v1/events':
                self._events(query.get('once') == ['1'])
            elif parts.path == '/api/v1/archify/spec':
                self._send_archify_spec()
            elif parts.path == '/archify/workflow':
                self._send_archify_workflow()
            else:
                self._send(404, {'error': 'not_found'})
        except (ValueError, OSError) as error:
            self._send(400, {'error': getattr(error, 'code', str(error))})

    def _drain_unread_body(self):
        if getattr(self, '_post_body_read', False):
            return
        self._post_body_read = True
        try:
            pending = min(max(int(self.headers.get('Content-Length', '0')), 0), 1048576)
        except (TypeError, ValueError):
            return
        if pending > 0:
            self.rfile.read(pending)

    def _body(self):
        self._post_body_read = True
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length < 0 or length > 1048576:
                raise ValueError('invalid_body_length')
            value = json.loads(self.rfile.read(length).decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError('invalid_json') from None
        if not isinstance(value, dict):
            raise ValueError('invalid_json_object')
        return value

    def _dispatch(self, path, body):
        state = self.server.coop_state
        root, config = state['root'], state['config']
        scope = body.get('target_scope', 'project')
        if path == '/api/v1/config/preview':
            return preview_dashboard_config(
                root, body.get('patch'), target_scope=scope,
                candidates_path=state['candidates_path'], **config)
        if path == '/api/v1/config/apply':
            if 'expected_sha256' not in body:
                raise ValueError('expected_sha256_required')
            with state['write_lock']:
                result = apply_dashboard_config(
                    root, body.get('patch'), target_scope=scope,
                    expected_sha256=body['expected_sha256'], **config)
            with state['changed']:
                state['version'] += 1
                state['changed'].notify_all()
            return result
        from .verification import run_repository_doc_audit
        return run_repository_doc_audit(root)

    def do_POST(self):
        paths = ('/api/v1/config/preview', '/api/v1/config/apply', '/api/v1/docs/audit')
        path = urlsplit(self.path).path
        if path not in paths:
            self._drain_unread_body()
            self._send(404, {'error': 'not_found'})
            return
        supplied = self.headers.get('X-Coop-Session-Token', '')
        token = self.server.coop_state['token']
        if not hmac.compare_digest(supplied.encode('utf-8'), token.encode('utf-8')):
            self._drain_unread_body()
            self._send(403, {'error': 'forbidden_csrf_token'})
            return
        try:
            self._send(200, self._dispatch(path, self._body()))
        except (ValueError, OSError) as error:
            code = getattr(error, 'code', str(error))
            self._send(409 if code == 'config_cas_conflict' else 400, {'error': code})

    def log_message(self, format, *args):
        pass


def make_dashboard_server(project_root: Path, port: int = 8765, *,
                          global_config_path: Path | None = None,
                          project_config_path: Path | None = None,
                          candidates_path: Path | None = None,
                          status_projection_path: Path | None = None,
                          session_token: str | None = None) -> tuple[ThreadingHTTPServer, str]:
    token = secrets.token_urlsafe(24) if session_token is None else session_token
    config = {'global_config_path': global_config_path, 'project_config_path': project_config_path}
    options = {**config, 'candidates_path': candidates_path,
               'status_projection_path': status_projection_path}
    server = _DashboardServer(('127.0.0.1', port), _DashboardHandler)
    server.coop_state = {'root': Path(project_root), 'token': token, 'config': config,
                         'snapshot_options': options, 'candidates_path': candidates_path,
                         'changed': threading.Condition(), 'write_lock': threading.Lock(),
                         'version': 0}
    return server, token


def serve_dashboard(project_root: Path, port: int = 8765, **kwargs):
    server, _token = make_dashboard_server(project_root, port, **kwargs)
    with server:
        print(f'http://127.0.0.1:{server.server_port}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
