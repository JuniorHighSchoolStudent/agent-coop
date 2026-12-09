"""Store：SQLite 单写权威、不可变 revision 事件与发布投影。"""
import hashlib
import json
import os
import sqlite3
import threading
from pathlib import Path

from agent_coop.store_transactions import (
    _build_managed_snapshot,
    guard_managed_payload,
    issue_attempt_pin_transaction,
    mutate_managed_transaction,
    validate_attempt_pin_issue_request,
)

# update 不得改写的权威内部字段；phase/calls_used/paused/data/error 仍可由可信 handler 更新。
_PROTECTED_UPDATE_FIELDS = frozenset({
    'revision', 'schema', 'config_digest', 'config', 'steps', 'current_step',
    'work_facts', 'history_index', 'lifecycle_receipts',
})


def canonical_digest(value):
    """唯一规范摘要：sorted/compact/ensure_ascii=False UTF-8 的 SHA256。"""
    text = json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


class PausedError(RuntimeError):
    """状态已暂停，begin 拒绝派发新步骤；runner 据此返回最新状态而不记 failed。"""


class PublicationPendingError(RuntimeError):
    """begin 的输入 revision 未完整发布，拒绝本次派发而不修改状态。"""


_held = set()
_held_lock = threading.Lock()


class file_lock:
    """跨平台文件锁；非阻塞模式下若已持有则立即抛 BlockingIOError。"""

    def __init__(self, path, blocking=True):
        self.path = str(Path(path).resolve())
        self.blocking = blocking
        self._file = None
        self._acquired = False

    def __enter__(self):
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with _held_lock:
            if not self.blocking and self.path in _held:
                raise BlockingIOError(13, 'lock already held', self.path)
        self._file = open(self.path, 'a+b')
        if os.name == 'nt':
            import msvcrt
            self._file.seek(0, 2)
            if self._file.tell() == 0:
                self._file.write(b'\0')
                self._file.flush()
            self._file.seek(0)
            mode = msvcrt.LK_LOCK if self.blocking else msvcrt.LK_NBLCK
            try:
                msvcrt.locking(self._file.fileno(), mode, 1)
            except OSError as exc:
                self._file.close()
                self._file = None
                if not self.blocking:
                    raise BlockingIOError(
                        exc.errno, 'lock busy', self.path) from exc
                raise
        else:
            import fcntl
            op = fcntl.LOCK_EX
            if not self.blocking:
                op |= fcntl.LOCK_NB
            try:
                fcntl.flock(self._file.fileno(), op)
            except OSError:
                self._file.close()
                self._file = None
                raise
        with _held_lock:
            _held.add(self.path)
        self._acquired = True
        return self

    def __exit__(self, *exc):
        if self._file is not None:
            if os.name == 'nt':
                import msvcrt
                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
            self._file.close()
            self._file = None
        if self._acquired:
            with _held_lock:
                _held.discard(self.path)
            self._acquired = False
        return False


class Store:
    """单个 SQLite 权威：一行 JSON 状态 + 同事务不可变 revision 事件表。"""

    def __init__(self, root):
        self.root = Path(root)
        self.runtime_dir = self.root / '.runtime'
        self.db_path = self.runtime_dir / 'state.sqlite'
        self.outbox_dir = self.runtime_dir / 'outbox'
        self.publish_lock_path = self.runtime_dir / 'publish.lock'

    def _connect(self, *, create=True):
        target = str(self.db_path) if create else (
            self.db_path.absolute().as_uri() + '?mode=rw')
        conn = sqlite3.connect(target, timeout=30, uri=not create)
        conn.isolation_level = None
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self, conn):
        conn.execute(
            'CREATE TABLE IF NOT EXISTS state ('
            'id INTEGER PRIMARY KEY CHECK (id = 1), '
            'revision INTEGER NOT NULL, '
            'snapshot TEXT NOT NULL)'
        )
        conn.execute(
            'CREATE TABLE IF NOT EXISTS events ('
            'revision INTEGER PRIMARY KEY, '
            'snapshot TEXT NOT NULL)'
        )

    def _initial_state(self, config, steps):
        digest_config = config
        if 'runtime_policy' in config or 'resource_reclaim_policy' in config:
            digest_config = json.loads(self._snapshot_text(config))
        return {
            'schema': 1,
            'revision': 0,
            'config': config,
            'config_digest': canonical_digest(digest_config),
            'phase': 'ready',
            'paused': False,
            'current_step': None,
            'steps': [{'name': name, 'status': 'pending'} for name in steps],
            'data': {},
            'error': None,
            'calls_used': 0,
        }

    def _snapshot_text(self, state):
        return json.dumps(state, sort_keys=True, separators=(',', ':'),
                          ensure_ascii=False)

    def _record(self, conn, state):
        from .work_fact import reconcile_facts
        from .event_codec import encode_event
        from .stage_policy import validate_policy, record_capacity
        from .resource_reclaim import project
        from .resource_control import guard_retired_transition
        row = conn.execute('SELECT snapshot FROM state WHERE id=1').fetchone()
        before = None if row is None else json.loads(row['snapshot'])
        guard_retired_transition(before, state)
        project(state)
        reconcile_facts(state)
        revision = state['revision']
        snapshot = self._snapshot_text(state)
        policy = validate_policy(state['config'], [item['name'] for item in state['steps']])
        # patch依据实际持久化JSON语义；保留原Python返回值和legacy原字节。
        event = snapshot if policy is None else encode_event(before, json.loads(snapshot))
        record_capacity(conn, before, state, policy, len(event.encode('utf-8')))
        conn.execute(
            'INSERT OR REPLACE INTO state (id, revision, snapshot) '
            'VALUES (1, ?, ?)', (revision, snapshot),
        )
        conn.execute(
            'INSERT INTO events (revision, snapshot) VALUES (?, ?)',
            (revision, event),
        )

    def _load_state(self, conn):
        row = conn.execute('SELECT snapshot FROM state WHERE id = 1').fetchone()
        if row is None:
            raise RuntimeError('store not initialized')
        return _build_managed_snapshot(json.loads(row['snapshot']))

    def _find_step(self, state, name):
        for step in state['steps']:
            if step['name'] == name:
                return step
        raise KeyError(f'unknown step {name}')

    def _rollback(self, conn):
        try:
            conn.execute('ROLLBACK')
        except sqlite3.Error:
            pass

    def _mutate(self, apply, publish=True):
        from .resource_control import mutate
        return mutate(self, apply, publish)

    def _mutate_unlocked(self, apply, publish=True):
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            conn.execute('BEGIN IMMEDIATE')
            state = self._load_state(conn)
            apply(state)
            state['revision'] += 1
            self._record(conn, state)
            conn.execute('COMMIT')
        except BaseException:
            self._rollback(conn)
            raise
        finally:
            conn.close()
        if publish:
            try:
                self.publish()
            except BlockingIOError:
                pass  # 发布锁忙：仅受控延后，事件已落 events outbox，后续 publish 重放
        return dict(state)

    def _mutate_managed(self, apply, publish=True, *, existing_only=False):
        return mutate_managed_transaction(
            self, apply, publish=publish, existing_only=existing_only)

    def append_declared_capability_evidence(self, request, *, expected_revision):
        from agent_coop import store_probe as probe_store
        return probe_store.append_declared_capability_evidence(
            self, request, expected_revision=expected_revision)

    def append_verified_capability_evidence(self, request, *, expected_revision):
        from agent_coop import store_probe as probe_store
        return probe_store.append_verified_capability_evidence(
            self, request, expected_revision=expected_revision)

    def append_probe_observation(self, request, *, expected_revision):
        from agent_coop import store_probe as probe_store
        return probe_store.append_probe_observation(
            self, request, expected_revision=expected_revision)

    @staticmethod
    def _validate_steps(steps):
        if not isinstance(steps, (list, tuple)) or not steps:
            raise ValueError('steps must be a non-empty sequence')
        names = []
        for name in steps:
            if not isinstance(name, str) or not name:
                raise ValueError('step names must be non-empty strings')
            names.append(name)
        if len(set(names)) != len(names):
            raise ValueError('step names must be unique')
        return names

    def initialize(self, config, steps):
        if not isinstance(config, dict):
            raise TypeError('config must be a dict')
        names = self._validate_steps(steps)
        from .stage_policy import validate_policy
        validate_policy(config, names)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT id FROM state WHERE id = 1').fetchone()
            if row is not None:
                raise RuntimeError('store already initialized; refusing to reset')
            state = self._initial_state(config, names)
            self._record(conn, state)
            conn.execute('COMMIT')
        except BaseException:
            self._rollback(conn)
            raise
        finally:
            conn.close()
        try:
            self.publish()
        except BlockingIOError:
            pass
        return state

    def read(self):
        if not self.db_path.exists():
            raise RuntimeError('store not initialized')
        try:
            conn = self._connect(create=False)
        except sqlite3.OperationalError:
            if not self.db_path.exists():
                raise RuntimeError('store not initialized')
            raise
        try:
            try:
                row = conn.execute(
                    'SELECT snapshot FROM state WHERE id = 1').fetchone()
            except sqlite3.OperationalError:
                raise RuntimeError('store not initialized')
            if row is None:
                raise RuntimeError('store not initialized')
            return json.loads(row['snapshot'])
        finally:
            conn.close()

    def update(self, **changes):
        for key in _PROTECTED_UPDATE_FIELDS:
            if key in changes:
                raise ValueError(f'field {key} is internally managed')
        if 'data' in changes:
            guard_managed_payload(changes['data'])

        def apply(state):
            for key, value in changes.items():
                if key == 'data':
                    merged = dict(state.get('data') or {})
                    merged.update(value or {})
                    state['data'] = merged
                else:
                    state[key] = value
        return self._mutate(apply)

    def begin(self, step, goal_context=None):
        from .store_begin import begin
        return begin(self, step, goal_context=goal_context)

    def apply_resource_intent(self, request, controller_check, *, expected_revision, budget_recovery_ref=None):
        from .resource_reclaim import apply
        return apply(self, request, controller_check, expected_revision=expected_revision,
                     budget_recovery_ref=budget_recovery_ref)

    def finish(self, step, updates=None):
        guard_managed_payload(updates)

        def apply(state):
            from .stage_state import transition
            transition(state, step, 'finish', updates)
        return self._mutate(apply)

    def issue_attempt_pin(self, request, *, expected_revision):
        validate_attempt_pin_issue_request(request)
        return issue_attempt_pin_transaction(
            self, request, expected_revision=expected_revision)

    def commit_initial_claim(self, request, *, expected_revision):
        from agent_coop import store_claim
        return store_claim.commit_initial_claim_transaction(
            self, request, expected_revision=expected_revision)

    def issue_start_permit(self, request, *, expected_revision, controller_check=None):
        from agent_coop import store_claim
        return store_claim.issue_start_permit(
            self, request, expected_revision=expected_revision, controller_check=controller_check)

    def append_acceptance_evidence(self, request, *, expected_revision,
                                   existing_only=False):
        from agent_coop import store_documents
        return store_documents.append_acceptance_evidence_transaction(
            self, request, expected_revision=expected_revision,
            existing_only=existing_only)

    def prepare_release(self, request, *, expected_revision,
                        existing_only=False):
        from agent_coop import store_documents as documents
        return self._mutate_managed(
            lambda state, next_revision: documents.apply_prepare_release(
                state, next_revision, request,
                expected_revision=expected_revision),
            existing_only=existing_only)

    def fail(self, step, message):
        def apply(state):
            from .stage_state import transition
            transition(state, step, 'fail', message)
        return self._mutate(apply)

    def pause(self):
        def apply(state):
            state['paused'] = True
        # 短事务先持久化暂停；发布锁忙仅延后投影，其它发布异常向上传递。
        return self._mutate(apply)

    def resume(self):
        def apply(state):
            from .stage_state import all_terminal
            if state['phase'] in ('blocked', 'reconciliation_required'):
                raise ValueError(
                    f'cannot resume from phase {state["phase"]}')
            if any(s['status'] == 'failed' for s in state['steps']):
                raise ValueError('cannot resume with failed steps')
            if any(s['status'] == 'running' for s in state['steps']):
                raise ValueError('cannot resume with running steps')
            state['paused'] = False
            if state['phase'] == 'paused':
                state['phase'] = (
                    'complete' if all_terminal(state['steps'])
                    else 'ready')
        return self._mutate(apply)

    def publish(self):
        """锁内薄转调唯一分层发布入口：六文件同 revision 写入。"""
        from .store_publication import publish_layered
        with file_lock(self.publish_lock_path, blocking=False):
            return publish_layered(self)

    def _write_outbox_event(self, revision, snapshot):
        path = self.outbox_dir / f'{revision:06d}.json'
        if path.exists():
            existing = path.read_text(encoding='utf-8')
            if existing != snapshot:
                raise RuntimeError(f'outbox event {revision} conflict')
            return
        self._atomic_write(path, snapshot)

    def _atomic_write(self, path, text):
        tmp = path.with_name(path.name + '.tmp')
        tmp.write_text(text, encoding='utf-8')
        os.replace(tmp, path)

    def append_manual_dispatch_record(self, request, *, expected_revision):
        from agent_coop import store_dispatch_facts
        return store_dispatch_facts.append_manual_dispatch_record_transaction(
            self, request, expected_revision=expected_revision)

    def append_lifecycle_receipt(self, request, *, expected_revision, controller_check=None):
        from agent_coop import store_lifecycle
        return store_lifecycle.append_lifecycle_receipt_transaction(
            self, request, expected_revision=expected_revision, controller_check=controller_check)

    def record_resource_process(self, request, proc, *, expected_revision,
                                controller_check):
        from . import resource_process
        return resource_process.record_original(
            self, request, proc, expected_revision=expected_revision,
            controller_check=controller_check)

    def append_typed_terminal(self, request, *, expected_revision):
        from agent_coop import store_terminal
        return store_terminal.append_typed_terminal_transaction(
            self, request, expected_revision=expected_revision)

    def append_typed_opinion(self, request, *, expected_revision):
        from agent_coop import store_opinion
        return store_opinion.bind_opinion_from_stored_terminal(
            self, request, expected_revision=expected_revision)


    def record_spawn(self, request, proc):
        from .reconciliation import record_original
        return record_original(self, request, proc, 'spawn')

    def record_writer_stop(self, request, proc):
        from .reconciliation import record_original
        return record_original(self, request, proc, 'stop')

    def commit_successor_claim(self, request, *, expected_revision):
        from .store_claim import commit_successor_claim_transaction
        return commit_successor_claim_transaction(
            self, request, expected_revision=expected_revision)

    def register_project_binding(self, request, *, expected_revision,
                                 controller_check):
        from agent_coop import store_project_binding
        return store_project_binding.register_project_binding(
            self, request, expected_revision=expected_revision,
            controller_check=controller_check)

    def read_admitted_binding_bundle(self, *, project_id, binding_digest,
                                     view='current'):
        from agent_coop import store_project_binding
        return store_project_binding.read_admitted_binding_bundle(
            self, project_id=project_id, binding_digest=binding_digest,
            view=view)
