"""C2 TEST-r2 唯一夹具；SIMULATED Win32 绑定，不是实现或 OS 证据。

未来 observer 内侧合同：_supported_runtime() -> bool，_load_kernel32()
返回正常 kernel32 绑定。只替换这两处，不替换观察/Store producer/事务。
所有 fixture 效果仅在获准测试实际调用后发生；import 不建库/进程/DLL。
"""
import copy
import ctypes
import importlib
import json
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest import mock

from agent_coop.store import Store, canonical_digest


def future(name):
    return importlib.import_module('agent_coop.' + name)


def request(kind, key, revision):
    return {'schema': 'reconciliation-' + kind + '-request/1',
            'idempotency_key': key, 'expected_revision': revision}


def claim(store):
    return store.read()['data']['claims'][0]


def observation(store):
    return store.read()['data']['reconciliation_observations'][0]


def snapshot(store):
    with closing(sqlite3.connect(store.db_path)) as conn:
        events = conn.execute(
            'SELECT revision, snapshot FROM events ORDER BY revision').fetchall()
    return copy.deepcopy(store.read()), events


@contextmanager
def unchanged(test, store):
    before = snapshot(store)
    yield
    test.assertEqual(snapshot(store), before)


def resign(value):
    """FAULT_INJECTION ONLY：修复负例的完整性，绝不证明 producer。"""
    value['record_digest'] = canonical_digest(
        {key: item for key, item in value.items() if key != 'record_digest'})


def inject_snapshot(store, mutate):
    """FAULT_INJECTION ONLY；公共 producer 之后改 snapshot，不追加事件。"""
    before = store.read()
    changed = copy.deepcopy(before)
    mutate(changed)
    if changed['revision'] != before['revision']:
        raise AssertionError('injection must preserve loaded revision')
    with closing(sqlite3.connect(store.db_path)) as conn:
        with conn:  # transaction commit/rollback and connection close are distinct.
            conn.execute('UPDATE state SET snapshot=? WHERE id=1',
                         (json.dumps(changed, sort_keys=True),))
    print('C2-FAULT-INJECTION', canonical_digest(before),
          canonical_digest(changed), flush=True)


class SimulatedPopen(subprocess.Popen):
    """无 Popen.__init__/Win32；析构不调用基类/native，不拥有真实资源。"""

    def __init__(self, pid=101, handle=1001):
        self.pid = pid
        self._handle = handle
        self.returncode = None
        self._child_created = False
        self.args = ('SIMULATED',)
        self.stdin = self.stdout = self.stderr = None
        self._closed_child_pipe_fds = True

    def __del__(self):
        pass  # 没有真实 child/handle；绝不走 Popen 的 native poll。


class Kernel32Simulation:
    """只有真实 API 参数/指针效果；不生成产品 observation 字典。"""

    def __init__(self):
        self.records = {1001: [132000000000001, 259],
                        1002: [132000000000002, 259]}
        self.error = 0
        self.times_ok = self.exit_ok = True
        self.GetProcessTimes = mock.Mock(side_effect=self._times)
        self.GetExitCodeProcess = mock.Mock(side_effect=self._exit)
        self.OpenProcess = mock.Mock(side_effect=AssertionError('PID reopen'))
        self.CloseHandle = mock.Mock(side_effect=AssertionError('borrow close'))

    def _key(self, handle):
        return int(getattr(handle, 'value', handle))

    def _times(self, handle, created, exited, kernel, user):
        if not self.times_ok:
            ctypes.set_last_error(self.error)
            return 0
        value = self.records[self._key(handle)][0]
        created._obj.dwLowDateTime = value & 0xffffffff
        created._obj.dwHighDateTime = value >> 32
        return 1

    def _exit(self, handle, code):
        if not self.exit_ok:
            ctypes.set_last_error(self.error)
            return 0
        code._obj.value = self.records[self._key(handle)][1]
        return 1


@contextmanager
def simulated_last_error():
    """SIMULATED ctypes slot; preserve and restore missing/native attributes."""
    slot = [0]
    def set_error(value):
        previous = slot[0]
        slot[0] = value
        return previous
    with mock.patch.object(ctypes, 'get_last_error', side_effect=lambda: slot[0],
                           create=True), mock.patch.object(
            ctypes, 'set_last_error', side_effect=set_error, create=True):
        yield


@contextmanager
def simulated_owner(proc=None):
    observer = future('process_observation')
    kernel = Kernel32Simulation()
    proc = proc if proc is not None else SimulatedPopen()
    with simulated_last_error(), \
            mock.patch.object(observer, '_supported_runtime', return_value=True), \
            mock.patch.object(observer, '_load_kernel32', return_value=kernel):
        yield proc, kernel
    kernel.OpenProcess.assert_not_called()
    kernel.CloseHandle.assert_not_called()


def persist_spawn(store, proc, key='spawn:one'):
    req = request('spawn', key, store.read()['revision'])
    store.record_spawn(req, proc)
    return req


def persist_stop(store, proc, kernel, key='stop:one'):
    kernel.records[proc._handle][1] = 0
    req = request('stop', key, store.read()['revision'])
    store.record_writer_stop(req, proc)
    return req


def successor(store, parent, revision=None):
    revision = store.read()['revision'] if revision is None else revision
    return store.commit_successor_claim(
        {'schema': 'claim-successor-request/1',
         'previous_claim_id': parent}, expected_revision=revision)


class StoreCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)

    def store(self, name='sample', authority='stage_store'):
        store = Store(self.base / name)
        store.initialize({'suite': 'c2-stage', 'authority_scope': authority},
                         ['A', 'B'])
        return store

    def held_store(self, name='held', authority='stage_store'):
        store = self.store(name, authority)
        store.commit_initial_claim(
            {'schema': 'claim-commit-request/1', 'work_ref': 'work:c2'},
            expected_revision=store.read()['revision'])
        self.assertEqual(claim(store)['occupancy'], 'held')
        return store

    def assert_stopped_pair(self, store):
        state, row, released = store.read(), observation(store), claim(store)
        self.assertEqual((row['occupancy'], released['occupancy']),
                         ('released', 'released'))
        self.assertEqual(row['stop']['stop_status'], 'writer_stopped')
        self.assertEqual(row['stop']['exit_code'], 0)
        self.assertEqual(row['stop']['observation']['exit_code'], 0)
        for item in (released, row, row['stop']):
            self.assertEqual(item['store_revision'], state['revision'])
        for item in (released, row, row['spawn'], row['stop']):
            self.assertEqual(item['record_digest'], canonical_digest(
                {k: v for k, v in item.items() if k != 'record_digest'}))
        self.assertTrue(future('reconciliation').qualified_release_pair(state, released))

    def assert_replay(self, result, nested):
        self.assertEqual(result['decision'], 'idempotent')
        for field, expected in (
                ('item_digest', nested['record_digest']),
                ('request_digest', nested['request_digest']),
                ('store_revision', nested['store_revision'])):
            self.assertEqual(result[field], expected)

    def assert_no_write(self, store, action):
        with unchanged(self, store):
            try:
                result = action()
            except ValueError:  # 原ConfigError族可拒绝；不吞TypeError/实现异常。
                return None
            self.assertIn(result['decision'], ('rejected', 'conflict'))
        return result

    def assert_business_failed(self, store):
        from agent_coop.dispatch_block import writer_verdict
        from agent_coop.publication import publication_of
        state = store.read()
        self.assertEqual([s['status'] for s in state['steps']],
                         ['failed', 'pending'])
        self.assertEqual(state['phase'], 'ready')
        self.assertIsNone(state['current_step'])
        self.assertEqual(writer_verdict(state), 'unbound')
        self.assertEqual(publication_of(store.root, state['revision']), 'ok')
        with unchanged(self, store), self.assertRaises(ValueError):
            store.begin('B')


def fail_then_ready(store):
    store.begin('A')
    store.fail('A', 'business failure retained')
    store.update(phase='ready')
