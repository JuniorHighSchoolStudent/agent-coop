"""Typed-terminal 测试共享 harness（单一 owner）。

本模块只提供 helper 与无 `test_*` 的基类，不拥有产品合同。低层 capture 形状
来自 tests/test_runtime.py 与既有被拒 test_store_terminal.py 的机械块；新用例
只在这里扩展，避免第二份 fixture。
"""
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from unittest import mock

from agent_coop import sample
from agent_coop.authority_guard import ConfigError
from agent_coop.paths import create_root
from agent_coop.store import Store, canonical_digest
from agent_coop.store_lifecycle import (
    invoke_process_request, submit_lifecycle_receipt)

OWNER_TEXT = '# Agent Coop\n'
DISPLAY_TEXT = '1  # Agent Coop\n'
MODEL = 'fixture-model'
SHA_A = 'a' * 64
SHA_B = 'b' * 64
_UNSET = object()
_EXTRA_FIELDS = {
    'observed_tool_results': [], 'coverage_status': 'unsupported',
    'required_read_proven': True, 'process_receipt_id': 'invoke:sess-1',
    'seal_final_sha256': SHA_A, 'observed_final_sha256': SHA_A,
    'final_sha256': SHA_A, 'observed_tool_names': ['Read'],
    'process_exit_code': 0, 'completed': True, 'closed': False, 'owner': 'x',
    'disposition': 'completed', 'accepted_by': 'someone',
}
_CHILD = '''import json, sys
from pathlib import Path
sid = sys.argv[sys.argv.index("--session-id") + 1]
model = sys.argv[sys.argv.index("--model") + 1]
payload = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
for event in payload["events"]:
    sys.stdout.write(json.dumps(event).replace("__SESSION__", sid).replace("__MODEL__", model) + "\\n")
sys.exit(payload.get("exit", 0))
'''
_KIMI_CHILD = '''import json, sys
from pathlib import Path
payload = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
for event in payload["events"]:
    sys.stdout.write(json.dumps(event) + "\\n")
sys.exit(0)
'''


class Capture:
    def __init__(self, store, log_dir, receipt, error, profile=None):
        self.store = store
        self.log_dir = log_dir
        self.receipt = receipt
        self.error = error
        self.profile = profile


def _module(name):
    return import_module('agent_coop.' + name)


def _sha(data):
    raw = data.encode('utf-8') if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def _script(base, events, name, exit_code=0):
    script = Path(base) / f'{name}.py'
    script.write_text(_CHILD, encoding='utf-8')
    script.with_suffix('.json').write_text(
        json.dumps({'events': events, 'exit': exit_code}, ensure_ascii=True),
        encoding='utf-8')
    return script


def _kimi_script(base, events, name):
    script = Path(base) / f'{name}.py'
    script.write_text(_KIMI_CHILD, encoding='utf-8')
    script.with_suffix('.json').write_text(
        json.dumps({'events': events}, ensure_ascii=True), encoding='utf-8')
    return script


def _stream(*, tool=True, target='AGENTS.md', tool_name='Read',
            tool_use_id='t1', result_id='t1', content=DISPLAY_TEXT,
            is_error=False, include_is_error=True, final=True,
            result_is_error=False, result='{"verdict":"PASS"}'):
    events = [{'type': 'system', 'subtype': 'init',
               'session_id': '__SESSION__', 'model': '__MODEL__'}]
    if tool:
        item = {'type': 'tool_result', 'tool_use_id': result_id,
                'content': content}
        if include_is_error:
            item['is_error'] = is_error
        events += [
            {'type': 'assistant', 'message': {'content': [
                {'type': 'tool_use', 'id': tool_use_id, 'name': tool_name,
                 'input': {'file_path': target}}]}},
            {'type': 'user', 'message': {'content': [item]}}]
    if final:
        events.append({'type': 'result', 'is_error': result_is_error,
                       'result': result})
    return events


def _kimi_stream(session='sess-kimi', result='{"verdict":"SUPPORT"}'):
    return [
        {'role': 'meta', 'type': 'session.resume_hint', 'session_id': session},
        {'role': 'assistant', 'content': None, 'tool_calls': [
            {'id': 't1', 'function': {
                'name': 'Read', 'arguments': {'file_path': 'AGENTS.md'}}}]},
        {'role': 'tool', 'tool_call_id': 't1', 'is_error': False,
         'content': DISPLAY_TEXT},
        {'role': 'assistant', 'content': result},
    ]


def _profile(script, role='implement', adapter='codebuddy', model=MODEL,
             output_limit=8388608):
    entry = Path(script)
    tools = ['Read', 'Glob', 'Grep'] + (
        ['Write', 'Edit'] if role == 'implement' else [])
    return {'adapter': adapter, 'model': model, 'executable': sys.executable,
            'entry': str(entry),
            'executable_sha256': _sha(Path(sys.executable).read_bytes()),
            'entry_sha256': _sha(entry.read_bytes()), 'tools': tools,
            'timeout_seconds': 600, 'output_limit_bytes': output_limit,
            'max_turns': 20}


def _kimi_profile(script):
    profile = _profile(script, 'supervise', 'kimi', None)
    template = Path(sample.__file__).with_name('supervisor-agent.md')
    profile.update(agent_file=str(template),
                   agent_file_sha256=_sha(template.read_bytes()))
    return profile


def _sample_profiles(script):
    profiles = {role: _profile(script, role) for role in sample.ROLES}
    profiles['supervise'] = _kimi_profile(script)
    return profiles


def _pin(profile):
    keys = ('adapter', 'model', 'tools', 'executable', 'executable_sha256',
            'entry', 'entry_sha256')
    pin = {key: copy.deepcopy(profile[key]) for key in keys}
    if profile.get('adapter') == 'kimi':
        pin['agent_file'] = profile['agent_file']
        pin['agent_file_sha256'] = profile['agent_file_sha256']
    return pin


def _seal_request(store, attempt, work_ref, *, subject=SHA_A,
                  input_digest=SHA_B, required_reads=None,
                  config_digest=None):
    reads = required_reads if required_reads is not None else [
        {'tool': 'Read', 'owner_path': 'AGENTS.md', 'owner': 'agents',
         'revision': 'rev-1', 'sha256': _sha(OWNER_TEXT)}]
    return {'attempt_id': attempt, 'work_ref': work_ref, 'actor_id': 'actor-1',
            'subject_sha256': subject, 'input_digest': input_digest,
            'config_digest': config_digest or store.read()['config_digest'],
            'required_reads': reads}


def _terminal_request(log_dir, **overrides):
    request = {'schema': _module('store_terminal').REQUEST_SCHEMA,
               'idempotency_key': 'terminal:' + Path(log_dir).name,
               'work_ref': 'step:implement', 'log_dir': str(log_dir),
               'authority_scope': 'stage_store'}
    request.update(overrides)
    return request


def _append(store, request, expected=None):
    if expected is None:
        expected = store.read()['revision']
    return store.append_typed_terminal(request, expected_revision=expected)


def _rows(store):
    return store.read().get('data', {}).get('typed_terminals', [])


def _submit(store, session, work_ref, exit_code):
    role = work_ref.split(':', 1)[1]
    submit_lifecycle_receipt(
        store, invoke_process_request(session, role, exit_code))


class TerminalHarness(unittest.TestCase):
    """无 test_* 的共享基类；子类只添加场景。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.default_script = _script(self.base, _stream(), 'default-capture')
        self.default_profile = _profile(self.default_script)
        self.pin = _pin(self.default_profile)
        self.store, self.root = self._new_store(
            'stage', config={'profiles': {'implement': self.pin}})

    def _new_store(self, name, authority='stage_store', *, config=None,
                   steps=('implement',)):
        base = {'suite': 'typed-terminal', 'authority_scope': authority}
        if config:
            base.update(copy.deepcopy(config))
        store = Store(create_root(self.base / name))
        store.initialize(base, list(steps))
        (store.root / 'AGENTS.md').write_text(OWNER_TEXT, encoding='utf-8')
        return store, store.root

    def _capture(self, *, store=None, root=None, events=None, exit_code=0,
                 attempt='attempt-1', session='sess-1',
                 work_ref='step:implement', process_work_ref=None,
                 output_limit=8388608, submit=True, process_exit='auto',
                 log_dir=None, prompt='prompt', profile=None, script=None,
                 seal_overrides=None):
        store, root = store or self.store, Path(root or self.root)
        default_script = (script is None and profile is None
                          and hasattr(self, 'default_script'))
        name = ('default-capture' if default_script
                else 'child-' + uuid.uuid4().hex[:10])
        if script is None:
            script = _script(self.base, events or _stream(), name, exit_code)
        if profile is None:
            profile = (copy.deepcopy(self.default_profile)
                       if hasattr(self, 'default_profile')
                       and script == self.default_script
                       else _profile(script, output_limit=output_limit))
        else:
            profile = copy.deepcopy(profile)
        profile['output_limit_bytes'] = output_limit
        profile['permissions'] = sample._derive_permissions(
            root, work_ref.split(':', 1)[1], profile)
        log_dir = (Path(log_dir) if log_dir is not None
                   else root / '.runtime'
                   / ('capture-' + uuid.uuid4().hex[:10]))
        seal = _seal_request(store, attempt, work_ref, **(seal_overrides or {}))
        error, receipt = None, None
        try:
            receipt = _module('runtime').invoke_sealed(
                profile, prompt, str(root), str(log_dir), session, seal)
        except (RuntimeError, ValueError, TypeError) as exc:
            error = exc
        if submit and receipt is not None:
            _submit(store, session, process_work_ref or work_ref,
                    receipt['exit_code'] if process_exit == 'auto'
                    else process_exit)
        return Capture(store, log_dir, receipt, error, profile)

    def _copy_log_dir(self, cap):
        log_dir = cap.log_dir.with_name(
            cap.log_dir.name + '-' + uuid.uuid4().hex[:6])
        shutil.copytree(cap.log_dir, log_dir)
        return Capture(cap.store, log_dir, cap.receipt, cap.error, cap.profile)

    def _variant(self, cap, field, value):
        variant = self._copy_log_dir(cap)
        seal_path = variant.log_dir / 'terminal-seal.json'
        seal = json.loads(seal_path.read_text(encoding='utf-8'))
        seal[field] = value
        seal_path.write_text(json.dumps(seal), encoding='utf-8')
        return variant

    def _seed(self, cap, *, profile_pin=None, prompt='prompt',
              input_digest=_UNSET, subject=_UNSET, head=_UNSET,
              write_input=True):
        seal_path = cap.log_dir / 'terminal-seal.json'
        seal = json.loads(seal_path.read_text(encoding='utf-8'))
        if profile_pin is not None:
            seal['profile'] = copy.deepcopy(profile_pin)
        if input_digest is _UNSET:
            input_digest = _sha(prompt)
        seal['input_digest'] = input_digest
        if subject is not _UNSET:
            seal['subject_sha256'] = subject
        seal['head_identity'] = None if head is _UNSET else head
        seal_path.write_text(json.dumps(seal), encoding='utf-8')
        if write_input:
            (cap.log_dir / 'input.txt').write_text(prompt, encoding='utf-8')
        return cap

    def _reject(self, cap, code=None):
        before = copy.deepcopy(cap.store.read())
        try:
            result = _append(cap.store, _terminal_request(cap.log_dir))
        except (ConfigError, ValueError, OSError) as exc:
            self.assertIsNone(code, f'expected code {code}, got {exc}')
            self.assertEqual(before, cap.store.read())
            return exc
        self.assertNotEqual('appended', result.get('decision'), result)
        if code is not None:
            self.assertEqual(code, result.get('code'), result)
        self.assertEqual(before, cap.store.read())
        return result

    def _written(self, cap, content=DISPLAY_TEXT, kind='text'):
        result = _append(cap.store, _terminal_request(cap.log_dir))
        self.assertEqual('appended', result.get('decision'), result)
        state = cap.store.read()
        document, = [row['document'] for row in state['data']['typed_terminals']]
        item = document['observed_tool_results'][0]
        self.assertEqual(
            ('Read', 'AGENTS.md', False, 't1', kind),
            (item['name'], item['target'], item['is_error'],
             item['tool_use_id'], item['content_kind']))
        self.assertEqual(canonical_digest(content), item['tool_result_sha256'])
        self.assertEqual('unsupported', item['coverage_status'])
        self.assertEqual('unsupported', document['coverage_status'])
        self.assertIs(False, document['required_read_proven'])
        self.assertEqual(
            {'name', 'target', 'is_error', 'tool_use_id', 'content_kind',
             'tool_result_sha256', 'coverage_status'}, set(item))
        return state, document, item

    @contextmanager
    def _reads(self):
        entries = []
        original_text, original_bytes = Path.read_text, Path.read_bytes

        def record(kind, path_self):
            entries.append((kind, str(path_self),
                            os.path.abspath(str(path_self))))

        def read_text(path_self, *args, **kwargs):
            record('read_text', path_self)
            return original_text(path_self, *args, **kwargs)

        def read_bytes(path_self, *args, **kwargs):
            record('read_bytes', path_self)
            return original_bytes(path_self, *args, **kwargs)

        with mock.patch.object(Path, 'read_text', read_text), \
                mock.patch.object(Path, 'read_bytes', read_bytes):
            yield entries

    def _reads_in(self, entries, log_dir, names=None):
        root = os.path.abspath(str(log_dir))
        hits = []
        for kind, raw, absolute in entries:
            inside = absolute == root or absolute.startswith(root + os.sep)
            if inside and (names is None or Path(raw).name in names):
                hits.append((kind, Path(raw).name))
        return hits

    def _reparse(self, path, target, *, directory=False):
        path, target = Path(path), Path(target)
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
        try:
            os.symlink(str(target), str(path),
                       target_is_directory=directory or target.is_dir())
            return 'symlink'
        except (OSError, NotImplementedError) as exc:
            if os.name != 'nt':
                raise unittest.SkipTest(f'reparse unavailable: {exc}')
            target = target if target.is_dir() else target.parent
            result = subprocess.run(
                ['cmd', '/c', 'mklink', '/J', str(path), str(target)],
                capture_output=True, text=True, check=False)
            if result.returncode != 0:
                raise unittest.SkipTest(
                    f'reparse unavailable: {exc}; {result.stderr.strip()}')
            return 'junction'
