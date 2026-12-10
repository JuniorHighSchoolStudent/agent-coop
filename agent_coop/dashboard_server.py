"""Loopback HTTP and event stream for the dashboard."""
from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
import urllib.request
import webbrowser
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .dashboard_archify_bridge import build_archify_workflow_spec, discover_archify_renderer, render_archify_workflow_html
from .dashboard_snapshot_service import apply_dashboard_config, build_dashboard_snapshot, preview_dashboard_config
from .dashboard_ui_assets import render_dashboard_html
from .layered_config_manager import default_project_config_path
from .onboarded_project_registry import build_dashboard_binding, list_registered_projects, register_onboarded_project, resolve_registered_project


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

    def _resolve_target(self, selector: str | None) -> tuple[Path, dict, dict, dict]:
        state = self.server.coop_state
        entry = resolve_registered_project(
            selector, state['root'], registry_path=state['registry_path'])
        target_root = Path(entry['target_root'])
        if target_root.resolve() == state['root'].resolve():
            return target_root, entry, state['config'], state['snapshot_options']
        cfg_path = Path(entry['config_path']) if entry.get('config_path') else None
        cfg = {'global_config_path': state['config']['global_config_path'], 'project_config_path': cfg_path}
        opts = {**cfg, 'candidates_path': state['candidates_path'], 'status_projection_path': None}
        return target_root, entry, cfg, opts

    def _snapshot(self, audit=False, selector=None):
        state = self.server.coop_state
        target_root, _entry, _cfg, opts = self._resolve_target(selector)
        snap = build_dashboard_snapshot(target_root, run_doc_audit=audit, **opts)
        binding = build_dashboard_binding(snap['project_id'], target_root, self.server.server_port, probe_live=False)
        binding['config_path'] = snap['config_view']['project_path']
        snap['bound_project'] = binding
        snap['registered_projects'] = list_registered_projects(registry_path=state['registry_path'], primary_root=state['root'])
        return snap

    def _events(self, once, selector=None):
        self._resolve_target(selector)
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
                snapshot = self._snapshot(selector=selector)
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

    def _page_title(self, selector):
        state = self.server.coop_state
        fallback = state['root'].resolve().name or 'agent-coop'
        try:
            found = resolve_registered_project(selector, state['root'], registry_path=state['registry_path'])
        except (ValueError, OSError):
            return fallback
        return found.get('project_id') or fallback

    def _archify_fallback(self, reason):
        detail = escape(str(reason or 'unavailable'))
        return f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Archify workflow</title></head><body><p>{detail}</p><p><a href="/api/v1/archify/spec">Archify spec</a></p></body></html>'

    def _send_archify_workflow(self, selector=None):
        res = render_archify_workflow_html(self._snapshot(selector=selector))
        if res['rendered'] is True and res['html']:
            self._send_html(res['html'])
            return
        self._send_html(self._archify_fallback(res.get('reason')))

    def do_GET(self):
        parts = urlsplit(self.path)
        query = parse_qs(parts.query)
        selector = query.get('project', [None])[0]
        state = self.server.coop_state
        try:
            if parts.path == '/':
                self._send_html(render_dashboard_html(state['token'], self._page_title(selector)))
            elif parts.path == '/api/v1/projects':
                rows = list_registered_projects(registry_path=state['registry_path'], primary_root=state['root'])
                self._send(200, {'projects': rows})
            elif parts.path == '/api/v1/snapshot':
                self._send(200, self._snapshot(query.get('doc_audit') == ['1'], selector))
            elif parts.path == '/api/v1/events':
                self._events(query.get('once') == ['1'], selector)
            elif parts.path == '/api/v1/archify/spec':
                snap = self._snapshot(selector=selector)
                self._send(200, {'available': discover_archify_renderer() is not None, 'spec': build_archify_workflow_spec(snap)})
            elif parts.path == '/archify/workflow':
                self._send_archify_workflow(selector)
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
        selector = body.get('project_id') or parse_qs(urlsplit(self.path).query).get('project', [None])[0]
        root, _entry, cfg, _opts = self._resolve_target(selector)
        scope = body.get('target_scope', 'project')
        if path == '/api/v1/config/preview':
            return preview_dashboard_config(root, body.get('patch'), target_scope=scope, candidates_path=state['candidates_path'], **cfg)
        if path != '/api/v1/config/apply':
            from .verification import run_repository_doc_audit
            return run_repository_doc_audit(root)
        if 'expected_sha256' not in body:
            raise ValueError('expected_sha256_required')
        with state['write_lock']:
            result = apply_dashboard_config(root, body.get('patch'), target_scope=scope, expected_sha256=body['expected_sha256'], **cfg)
        with state['changed']:
            state['version'] += 1
            state['changed'].notify_all()
        return result

    def _shutdown_service(self):
        self._drain_unread_body()
        expected_ctrl = self.server.coop_state.get('control_token')
        supplied_ctrl = self.headers.get('X-Coop-Service-Control-Token', '')
        if not expected_ctrl or not hmac.compare_digest(supplied_ctrl.encode('utf-8'), expected_ctrl.encode('utf-8')):
            self._send(403, {'error': 'forbidden_service_control_token'})
            return
        self._send(200, {'ok': True, 'stopping': True})
        threading.Thread(target=self.server.shutdown, daemon=True).start()

    def do_POST(self):
        paths = ('/api/v1/config/preview', '/api/v1/config/apply', '/api/v1/docs/audit')
        path = urlsplit(self.path).path
        if path == '/api/v1/service/shutdown':
            self._shutdown_service()
            return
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
                          session_token: str | None = None,
                          registry_path: Path | None = None,
                          control_token: str | None = None) -> tuple[ThreadingHTTPServer, str]:
    token = secrets.token_urlsafe(24) if session_token is None else session_token
    if control_token is None:
        control_token = os.environ.get('AGENT_COOP_SERVICE_CONTROL_TOKEN') or None
    config = {'global_config_path': global_config_path, 'project_config_path': project_config_path}
    options = {**config, 'candidates_path': candidates_path, 'status_projection_path': status_projection_path}
    server = _DashboardServer(('127.0.0.1', port), _DashboardHandler)
    server.coop_state = {'root': Path(project_root), 'token': token, 'control_token': control_token, 'config': config, 'snapshot_options': options, 'candidates_path': candidates_path, 'registry_path': registry_path, 'changed': threading.Condition(), 'write_lock': threading.Lock(), 'version': 0}
    return server, token


def probe_coop_dashboard_api(port: int, timeout_sec: float = 0.4) -> bool:
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{int(port)}/api/v1/projects', timeout=timeout_sec) as resp:
            data = json.loads(resp.read().decode('utf-8')) if resp.status == 200 else None
        return isinstance(data, dict) and isinstance(data.get('projects'), list)
    except (OSError, ValueError):
        return False


def _maybe_open_browser(url: str, open_browser: bool, delay_sec: float = 0.0) -> bool:
    if not open_browser or os.environ.get('AGENT_COOP_NO_BROWSER') == '1':
        return False
    def _open() -> None:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    if delay_sec > 0:
        timer = threading.Timer(delay_sec, _open)
        timer.daemon = True
        timer.start()
        return True
    _open()
    return True


def serve_dashboard(project_root: Path, port: int = 8765, *, registry_path: Path | None = None,
                    open_browser: bool = False, project_id: str | None = None,
                    strict_port: bool = False, **kwargs) -> dict:
    resolved = Path(project_root).resolve()
    pid = project_id.strip() if isinstance(project_id, str) and project_id.strip() else (resolved.name or 'project')
    cfg_for_reg = kwargs.get('project_config_path') or default_project_config_path(resolved)
    register_onboarded_project(pid, resolved, cfg_for_reg, 'observe', port if port > 0 else 8765, registry_path=registry_path)
    if port > 0 and probe_coop_dashboard_api(port):
        binding = build_dashboard_binding(pid, resolved, port, probe_live=False)
        binding['server_running'] = True
        binding['reused_running_server'] = True
        print(binding['dashboard_url'], flush=True)
        binding['browser_opened'] = _maybe_open_browser(binding['dashboard_url'], open_browser)
        return binding
    try:
        server, _token = make_dashboard_server(resolved, port, registry_path=registry_path, **kwargs)
    except OSError:
        if strict_port or port == 0:
            raise
        server, _token = make_dashboard_server(resolved, 0, registry_path=registry_path, **kwargs)
    with server:
        actual_port = server.server_port
        if actual_port != port:
            register_onboarded_project(pid, resolved, cfg_for_reg, 'observe', actual_port, registry_path=registry_path)
        binding = build_dashboard_binding(pid, resolved, actual_port, probe_live=False)
        binding['server_running'] = True
        binding['reused_running_server'] = False
        print(binding['dashboard_url'], flush=True)
        binding['browser_opened'] = _maybe_open_browser(binding['dashboard_url'], open_browser, delay_sec=0.2)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        return binding
