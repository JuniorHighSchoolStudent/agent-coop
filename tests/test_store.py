"""Store 持久状态、单写权威与发布投影的合同测试。

断言的是 SQLite 权威的对外行为；发布投影假定写在 root/STATUS 与
root/state.json（具体路径由集成者统一收敛）。
"""
import hashlib
import inspect
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_coop.authority_guard import ConfigError


def _expected_digest(value):
    text = json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _make_store(root):
    from agent_coop.store import Store
    return Store(root)


def _snapshot_files(root):
    root = Path(root)
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob('*')) if p.is_file()}


class StoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / 'sample'
        (self.root / '.runtime').mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def test_initialize_sets_initial_fields(self):
        from agent_coop.store import canonical_digest
        store = _make_store(self.root)
        config = {'policy': 'isolated-sample', 'retention_seconds': 0}
        store.initialize(config, ['implement', 'verify'])
        state = store.read()
        self.assertEqual(state['schema'], 1)
        self.assertEqual(state['phase'], 'ready')
        self.assertFalse(state['paused'])
        self.assertIsNone(state['current_step'])
        self.assertEqual(state['data'], {})
        self.assertIsNone(state['error'])
        self.assertEqual(state['calls_used'], 0)
        self.assertEqual(state['config'], config)
        self.assertEqual(state['config_digest'], canonical_digest(config))
        self.assertEqual(state['steps'], [
            {'name': 'implement', 'status': 'pending'},
            {'name': 'verify', 'status': 'pending'},
        ])
        self.assertIsInstance(state['revision'], int)

    def test_initialize_refuses_to_reset_existing_db(self):
        store = _make_store(self.root)
        store.initialize({'a': 1}, ['implement'])
        store.update(calls_used=5)
        with self.assertRaises(Exception):
            store.initialize({'b': 2}, ['other'])
        state = store.read()
        self.assertEqual(state['calls_used'], 5)
        self.assertEqual(state['config'], {'a': 1})

    def test_initialize_validates_inputs(self):
        store = _make_store(self.root)
        with self.assertRaises(TypeError):
            store.initialize('not-a-dict', ['a'])
        with self.assertRaises(ValueError):
            store.initialize({}, [])
        with self.assertRaises(ValueError):
            store.initialize({}, ['a', 'a'])
        with self.assertRaises(ValueError):
            store.initialize({}, ['', 'b'])

    def test_canonical_digest_is_sorted_compact_utf8_sha256(self):
        from agent_coop.store import canonical_digest
        value = {'b': 1, 'a': '你好'}
        self.assertEqual(canonical_digest(value), _expected_digest(value))
        self.assertEqual(canonical_digest({'a': '你好', 'b': 1}),
                         _expected_digest(value))
        ascii_escaped = json.dumps(value, sort_keys=True,
                                   separators=(',', ':')).encode('utf-8')
        self.assertNotEqual(canonical_digest(value),
                            hashlib.sha256(ascii_escaped).hexdigest())

    def test_update_merges_data_field(self):
        store = _make_store(self.root)
        store.initialize({}, ['implement'])
        store.update(data={'hold': True})
        self.assertEqual(store.read()['data'], {'hold': True})
        store.update(data={'extra': 1})
        self.assertEqual(store.read()['data'], {'hold': True, 'extra': 1})

    def test_update_increments_revision(self):
        store = _make_store(self.root)
        store.initialize({}, ['implement'])
        first = store.read()['revision']
        store.update(calls_used=1)
        second = store.read()['revision']
        store.update(data={'hold': True})
        third = store.read()['revision']
        self.assertGreater(second, first)
        self.assertGreater(third, second)

    def test_update_rejects_protected_fields(self):
        store = _make_store(self.root)
        store.initialize({}, ['implement'])
        for field in ('revision', 'schema', 'config_digest', 'config',
                      'steps', 'current_step'):
            with self.assertRaises(ValueError):
                store.update(**{field: 'x'})
        store.update(phase='reconciliation_required', calls_used=3)
        state = store.read()
        self.assertEqual(state['phase'], 'reconciliation_required')
        self.assertEqual(state['calls_used'], 3)

    def test_update_publishes_projections(self):
        store = _make_store(self.root)
        store.initialize({}, ['implement'])
        store.update(calls_used=2)
        projected = json.loads(
            (self.root / 'state.json').read_text(encoding='utf-8'))
        self.assertEqual(projected['revision'], store.read()['revision'])
        self.assertEqual(projected['calls_used'], 2)

    def test_begin_marks_step_running(self):
        store = _make_store(self.root)
        store.initialize({}, ['implement', 'verify'])
        store.begin('implement')
        state = store.read()
        self.assertEqual(state['current_step'], 'implement')
        self.assertEqual(state['phase'], 'running')
        self.assertEqual(state['steps'][0]['status'], 'running')
        self.assertEqual(state['steps'][1]['status'], 'pending')

    def test_begin_refuses_after_pause(self):
        from agent_coop.store import PausedError
        store = _make_store(self.root)
        store.initialize({}, ['implement'])
        store.pause()
        with self.assertRaises(PausedError):
            store.begin('implement')
        self.assertEqual(store.read()['steps'][0]['status'], 'pending')

    def test_finish_merges_updates_and_marks_done(self):
        store = _make_store(self.root)
        store.initialize({}, ['implement'])
        store.begin('implement')
        store.finish('implement', {'delivered': True})
        state = store.read()
        self.assertEqual(state['steps'][0]['status'], 'done')
        self.assertIsNone(state['current_step'])
        self.assertEqual(state['data'], {'delivered': True})
        self.assertEqual(state['phase'], 'complete')

    def test_finish_preserves_concurrent_pause_hold_and_calls_used(self):
        writer = _make_store(self.root)
        writer.initialize({}, ['implement', 'verify'])
        cli = _make_store(self.root)
        writer.begin('implement')
        cli.update(data={'hold': True})
        cli.update(calls_used=3)
        cli.pause()
        writer.finish('implement', {'delivered': True})
        state = writer.read()
        self.assertEqual(state['steps'][0]['status'], 'done')
        self.assertEqual(state['data'], {'hold': True, 'delivered': True})
        self.assertEqual(state['calls_used'], 3)
        self.assertTrue(state['paused'])

    def test_fail_marks_blocked(self):
        store = _make_store(self.root)
        store.initialize({}, ['implement'])
        store.begin('implement')
        store.fail('implement', 'boom')
        state = store.read()
        self.assertEqual(state['steps'][0]['status'], 'failed')
        self.assertEqual(state['phase'], 'blocked')
        self.assertEqual(state['error'], 'boom')
        self.assertIsNone(state['current_step'])

    def test_pause_resume_roundtrip(self):
        store = _make_store(self.root)
        store.initialize({}, ['implement'])
        store.pause()
        self.assertTrue(store.read()['paused'])
        store.resume()
        self.assertFalse(store.read()['paused'])

    def test_resume_does_not_clear_failure(self):
        store = _make_store(self.root)
        store.initialize({}, ['implement'])
        store.begin('implement')
        store.fail('implement', 'boom')
        with self.assertRaises(ValueError):
            store.resume()
        state = store.read()
        self.assertEqual(state['phase'], 'blocked')
        self.assertEqual(state['steps'][0]['status'], 'failed')
        self.assertFalse(state['paused'])
        self.assertIsNone(state['current_step'])
        self.assertEqual(state['error'], 'boom')

    def test_resume_refuses_residual_running(self):
        store = _make_store(self.root)
        store.initialize({}, ['implement'])
        store.begin('implement')
        with self.assertRaises(ValueError):
            store.resume()
        state = store.read()
        self.assertEqual(state['phase'], 'running')
        self.assertEqual(state['steps'][0]['status'], 'running')
        self.assertFalse(state['paused'])

    def test_pause_conflict_propagates_and_persists(self):
        store = _make_store(self.root)
        store.initialize({}, ['implement'])
        event0 = self.root / '.runtime' / 'outbox' / '000000.json'
        self.assertTrue(event0.exists(), event0)
        event0.write_text('{"revision": 0, "tampered": true}',
                          encoding='utf-8')
        with self.assertRaises(RuntimeError):
            store.pause()
        self.assertTrue(store.read()['paused'])

    def test_pause_lock_busy_defers_but_persists(self):
        from agent_coop.store import file_lock
        store = _make_store(self.root)
        store.initialize({}, ['implement'])
        with file_lock(store.publish_lock_path):
            store.pause()
        self.assertTrue(store.read()['paused'])
        store.publish()
        projected = json.loads(
            (self.root / 'state.json').read_text(encoding='utf-8'))
        self.assertTrue(projected['paused'])

    def test_publish_writes_two_projections_at_same_revision(self):
        store = _make_store(self.root)
        store.initialize({'policy': 'isolated-sample'}, ['implement'])
        store.update(data={'hold': False})
        store.publish()
        state_path = self.root / 'state.json'
        status_path = self.root / 'STATUS'
        self.assertTrue(state_path.exists(), state_path)
        self.assertTrue(status_path.exists(), status_path)
        projected = json.loads(state_path.read_text(encoding='utf-8'))
        self.assertEqual(projected['revision'], store.read()['revision'])
        self.assertEqual(projected['phase'], store.read()['phase'])
        self.assertIn(str(store.read()['revision']),
                      status_path.read_text(encoding='utf-8'))

    def test_publish_republish_does_not_regress_revision(self):
        store = _make_store(self.root)
        store.initialize({}, ['implement'])
        store.publish()
        first = store.read()['revision']
        store.publish()
        self.assertEqual(store.read()['revision'], first)
        state_path = self.root / 'state.json'
        self.assertEqual(json.loads(state_path.read_text(encoding='utf-8'))['revision'],
                         first)
        store.update(data={'x': 1})
        second = store.read()['revision']
        self.assertGreater(second, first)
        store.publish()
        self.assertEqual(json.loads(state_path.read_text(encoding='utf-8'))['revision'],
                         second)

    def test_public_mutations_return_plain_dict(self):
        store = _make_store(self.root)
        store.initialize({}, ['implement', 'verify'])
        results = (
            store.update(calls_used=1),
            store.pause(),
            store.resume(),
            store.begin('implement'),
            store.finish('implement', {'delivered': True}),
            store.begin('verify'),
            store.fail('verify', 'boom'),
        )
        for result in results:
            self.assertIs(type(result), dict)

    def test_read_missing_after_exists_does_not_create_db(self):
        store = _make_store(self.root)
        original_exists = Path.exists
        seen = False

        # 仅第一次对目标 DB 的 exists 观察返回过时 True，其余回到真实 FS。
        def stale_once(path):
            nonlocal seen
            if path == store.db_path and not seen:
                seen = True
                return True
            return original_exists(path)

        with mock.patch.object(Path, 'exists', stale_once):
            with self.assertRaisesRegex(RuntimeError,
                                        '^store not initialized$'):
                store.read()
        # patch 外以真实 FS 断言目标 DB 未生成。
        self.assertFalse(store.db_path.exists())

    def test_read_missing_without_parent_is_no_create(self):
        root = self.root.parent / 'no-parent'
        store = _make_store(root)
        with self.assertRaisesRegex(RuntimeError,
                                    '^store not initialized$'):
            store.read()
        self.assertFalse(store.db_path.exists())
        self.assertFalse(store.runtime_dir.exists())
        self.assertFalse(root.exists())

    def test_read_existing_snapshot_preserves_bytes(self):
        store = _make_store(self.root)
        config = {'policy': 'isolated-sample', 'retention_seconds': 0}
        store.initialize(config, ['implement', 'verify'])
        before = _snapshot_files(self.root)
        state = store.read()
        self.assertEqual(state['config'], config)
        self.assertEqual(state['phase'], 'ready')
        self.assertEqual(state['calls_used'], 0)
        self.assertEqual(store.read(), state)
        self.assertEqual(_snapshot_files(self.root), before)
        store.update(calls_used=3)
        self.assertEqual(store.read()['calls_used'], 3)

    def test_read_existing_escaped_root(self):
        root = self.root.parent / 'sample 空格 #% 中文'
        store = _make_store(root)
        config = {'policy': 'escaped-root'}
        store.initialize(config, ['implement'])
        self.assertTrue(store.db_path.exists())
        state = store.read()
        self.assertEqual(state['config'], config)
        self.assertEqual(state['phase'], 'ready')

    def test_read_existing_relative_root(self):
        store = _make_store(self.root)
        config = {'policy': 'relative-root'}
        store.initialize(config, ['implement'])
        expected = store.read()
        original_cwd = os.getcwd()
        try:
            os.chdir(self.root.parent)
            relative = _make_store('sample')
            self.assertEqual(relative.read(), expected)
        finally:
            os.chdir(original_cwd)

    def test_read_corrupt_database_preserves_error_and_bytes(self):
        store = _make_store(self.root)
        corrupt = b'NOCREATE corrupt fixture (not SQLite)\n' + bytes(range(128))
        store.db_path.write_bytes(corrupt)
        with self.assertRaises(sqlite3.DatabaseError):
            store.read()
        self.assertEqual(store.db_path.read_bytes(), corrupt)

    def test_read_open_error_for_existing_db_is_preserved(self):
        from agent_coop import store as store_module
        store = _make_store(self.root)
        store.initialize({'policy': 'open-error'}, ['implement'])
        db_before = store.db_path.read_bytes()
        injected = sqlite3.OperationalError('injected open failure')

        # 在实际 connect lookup 注入同一异常对象；仅错误传播，不实证 OS 权限/锁。
        def raise_injected(*args, **kwargs):
            raise injected

        with mock.patch.object(store_module.sqlite3, 'connect', raise_injected):
            with self.assertRaises(sqlite3.OperationalError) as ctx:
                store.read()
        self.assertIs(ctx.exception, injected)
        self.assertEqual(store.db_path.read_bytes(), db_before)


    def _existing_only_supported(self, store):
        prepare = 'existing_only' in inspect.signature(
            store.prepare_release).parameters
        accept = 'existing_only' in inspect.signature(
            store.append_acceptance_evidence).parameters
        return prepare and accept

    def _legal_managed_requests(self):
        from tests.global_config_reference_fixtures import acceptance_evidence
        from tests.profile_launch_bundle_fixtures import global_config_document
        prepare = {
            'schema': 'release-prepare-request/1',
            'idempotency_key': 'prepare-existing-only',
            'object_kind': 'global-config-revision',
            'document': global_config_document(),
        }
        accept = {
            'schema': 'acceptance-evidence-request/1',
            'idempotency_key': 'accept-existing-only',
            'document': acceptance_evidence(),
        }
        return prepare, accept

    def test_existing_only_writer_never_recreates_or_changes_replacement(self):
        store = _make_store(self.root)
        store.initialize({'policy': 'existing-only'}, ['main'])
        if not self._existing_only_supported(store):
            self.skipTest('existing_only unavailable on public writers')
        prepare, accept = self._legal_managed_requests()
        revision = store.read()['revision']
        writers = (
            (store.prepare_release, prepare),
            (store.append_acceptance_evidence, accept),
        )

        # 窗口 1：真实 initialize 后移走 DB，缺库不得重建或 DDL。
        os.replace(store.db_path, store.db_path.with_name('state.moved.sqlite'))
        self.assertFalse(store.db_path.exists())
        before = _snapshot_files(self.root)
        for writer, request in writers:
            with self.subTest(writer=writer.__name__, window='missing'):
                with self.assertRaises(ConfigError) as caught:
                    writer(request, expected_revision=revision,
                            existing_only=True)
                self.assertEqual('store_missing', caught.exception.code)
                self.assertFalse(store.db_path.exists())
                self.assertEqual(before, _snapshot_files(self.root))
        # Codex 辅助修正：保留移走的真实 Store，原路径新建纯异库。

        # 窗口 2：替换为无 state 表的异库，existing_only 跳过 _ensure_schema，
        # 不得补 DDL 或改写异库字节。
        foreign = sqlite3.connect(str(store.db_path))
        foreign.execute('CREATE TABLE foreign_table (id INTEGER)')
        foreign.commit()
        foreign.close()
        foreign_bytes = store.db_path.read_bytes()
        for writer, request in writers:
            with self.subTest(writer=writer.__name__, window='replaced'):
                with self.assertRaises(ConfigError) as caught:
                    writer(request, expected_revision=revision,
                            existing_only=True)
                self.assertEqual('store_uninitialized', caught.exception.code)
                self.assertEqual(foreign_bytes, store.db_path.read_bytes())


if __name__ == '__main__':
    unittest.main()
