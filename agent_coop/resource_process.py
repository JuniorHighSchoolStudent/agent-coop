"""受管资源的原 Popen 进程事实记录（B3）。

范围：Store.record_resource_process 的唯一实现。只接收调用者仍持有的原
subprocess.Popen；按 spawn/stop/finish 记录真实 observe_original 观察。不接受
自报 observation/raw/EOF/exit/failure，不重开 PID、不替换句柄、不启动进程。
controller 走 resource_policy.authorize 的准确 file/code 绑定，拒绝换 callback。
维护：本模块是 resource-process-record-request/1、row['process'] 与
qualified_physical_release 的唯一 owner；Store 仅保留薄门（由 A 写）。
状态：候选实现；真实 RED b3-process-first-red（Store 入口缺失）与 b3-capture-red。
来源：父 intake eb1、冻结 43f97、Root f9ac 分解准入。
"""
import copy
import re
import subprocess
from contextlib import contextmanager

from pathlib import Path

from .process_observation import observe_original, producer_identity
from .reconciliation import _valid_observation
from .resource_policy import authorize, for_item, read_ref
from .store import canonical_digest
from .store_transactions import _mutate_managed_unlocked

SCHEMA = 'resource-process-record-request/1'
PROCESS_SCHEMA = 'resource-process-observation/1'
CAPTURE_SCHEMA = 'resource-process-capture/1'
FAILURE_SCHEMA = 'resource-process-failure-acceptance/1'
PHASES = ('spawn', 'stop', 'finish')
_KEYS = frozenset((
    'schema', 'phase', 'resource_id', 'work_ref', 'owner', 'policy_digest',
    'attempt_id', 'epoch', 'argv_digest', 'source_binding', 'idempotency_key'))
_PRODUCER = frozenset((
    'source_path', 'source_sha256', 'python_implementation', 'python_version',
    'handle_source', 'runtime_ref'))
_FAILURE_KEYS = frozenset((
    'schema', 'idempotency_key', 'capture_digest', 'failure', 'actor_id',
    'author_id', 'scope_complete'))


def record_original(store, request, proc, *, expected_revision, controller_check):
    from .resource_control import action_scope

    with action_scope(store):
        return _record_original(store, request, proc, expected_revision, controller_check)


def _record_original(store, request, proc, expected_revision, controller_check):
    """在 Store 事务前/内各重载真实 pin/revision/owned 行与原始输入。"""
    _request(request)
    if not callable(controller_check):
        raise ValueError('resource process trusted controller required')
    if not isinstance(proc, subprocess.Popen):
        raise ValueError('resource original Popen required')
    state = store.read()
    if type(expected_revision) is not int or expected_revision != state['revision']:
        raise ValueError('resource process revision conflict')
    digest = canonical_digest(request)
    previous = _prior(state, request['idempotency_key'])
    if previous is not None:
        if previous['digest'] != digest:
            raise ValueError('resource process idempotency conflict')
        try:
            store.publish()
        except BlockingIOError:
            pass  # 发布锁忙：事件已在 outbox，后继 publish 重放；不重复追加
        return _stored_row(state, request)
    row = _bound_row(state, request)
    _source(state, request, row)
    observed = _observed(request, proc, row)
    context = _context(request, row)
    _authorize(state, controller_check, context, row)
    _charge(store, state, request, row)

    def apply(current, revision):
        if current.get('revision') != expected_revision:
            raise ValueError('resource process revision conflict')
        if _prior(current, request['idempotency_key']) is not None:
            raise ValueError('resource process idempotency conflict')
        stored = _bound_row(current, request)
        _source(current, request, stored)
        _authorize(current, controller_check, _context(request, stored), stored)
        now = _observed(request, proc, stored)
        process = _merge(copy.deepcopy(stored.get('process') or {}), request, now)
        target = copy.deepcopy(stored)
        target['process'] = process
        if process['occupancy'] == 'released' and not qualified_physical_release(target):
            process['occupancy'] = 'held'
        target['reason'] = process.get('reason', target.get('reason'))
        target['recheck_condition'] = 'same original handle/attempt/epoch/argv and typed capture'
        if target == stored:
            return False, _receipt('idempotent', request, revision, None)
        reclaims = current['data']['resource_reclaims']
        reclaims['rows'][request['resource_id']] = target
        reclaims.setdefault('requests', {})['process:' + request['idempotency_key']] = {
            'key': request['idempotency_key'], 'digest': digest}
        return True, _receipt('appended', request, revision, canonical_digest(target))

    return copy.deepcopy(_mutate_managed_unlocked(store, apply))


def qualified_physical_release(row):
    """release/apply/reconcile 共用的原进程物理释放最后重核；未知一律 False。"""
    process = row.get('process') if isinstance(row, dict) else None
    if not isinstance(process, dict):
        return False
    occupancy = process.get('occupancy')
    if occupancy not in ('released', 'released_failed'):
        return False
    spawn, stop, finish = process.get('spawn'), process.get('stop'), process.get('finish')
    for observed in (spawn, stop, finish):
        if (not isinstance(observed, dict) or not _valid_observation(observed)
                or observed.get('creation_time_status') != 'observed'):
            return False
    if spawn.get('exit_code') != 259:
        return False
    if stop.get('exit_code') == 259 or stop.get('exit_code') != finish.get('exit_code'):
        return False
    for left, right in ((spawn, stop), (stop, finish)):
        if (left.get('pid'), left.get('pid_creation_time')) != (right.get('pid'), right.get('pid_creation_time')):
            return False
    capture = process.get('capture')
    if not _capture(capture) or capture.get('outcome') != occupancy:
        return False
    eof = capture.get('reader_eof') or {}
    if eof.get('stdout') is not True or eof.get('stderr') is not True:
        return False
    if occupancy == 'released_failed' and not _failure_accepted(process, capture):
        return False
    return True


def _failure_accepted(process, capture):
    """released_failed 只认精确 typed 新 key 的非作者 failure 承接。"""
    accepted = process.get('failure_acceptance')
    if not isinstance(accepted, dict) or set(accepted) != _FAILURE_KEYS:
        return False
    return (accepted['schema'] == FAILURE_SCHEMA
            and isinstance(accepted['idempotency_key'], str) and accepted['idempotency_key']
            and accepted['capture_digest'] == canonical_digest(capture)
            and accepted['failure'] == capture.get('failure')
            and accepted['scope_complete'] is True
            and isinstance(accepted['actor_id'], str) and accepted['actor_id']
            and isinstance(accepted['author_id'], str) and accepted['author_id']
            and accepted['actor_id'] != accepted['author_id'])


def _record_capture(store, request, proc, actual, controller_check):
    from .resource_control import action_scope

    with action_scope(store):
        return _record_capture_locked(store, request, proc, actual, controller_check)


def _record_capture_locked(store, request, proc, actual, controller_check):
    from .runtime_capture import is_original_delivery

    if not is_original_delivery(proc, actual):
        raise ValueError('resource process capture lacks original runtime delivery')
    capture = _capture_document(actual)
    if not _capture(capture, require_raw=False):
        raise ValueError('resource process typed capture invalid')
    state = store.read()
    _charge(store, state, request, _bound_row(state, request))

    def apply(current, revision):
        stored = _bound_row(current, request)
        _source(current, request, stored)
        _authorize(current, controller_check, _context(request, stored), stored)
        _observed(request, proc, stored)
        target = copy.deepcopy(stored)
        process = target['process']
        if process.get('capture') is not None:
            if process['capture'] != capture:
                raise ValueError('resource process capture already recorded')
            return False, {'decision': 'unchanged'}
        process['capture'] = capture
        target['reason'] = 'original runtime capture persisted; finish still pending'
        current['data']['resource_reclaims']['rows'][request['resource_id']] = target
        return True, {'decision': 'captured'}

    return _mutate_managed_unlocked(store, apply)


class ResourceCustody:
    """真实资源域 custody：runtime 实际捕获 -> typed capture -> spawn/stop/finish。"""

    def __init__(self, store, request, *, controller_check):
        _request(request)
        self.store = store
        self.request = copy.deepcopy(request)
        self.controller_check = controller_check
        self.proc = None

    @contextmanager
    def start(self, argv):
        from .resource_control import action_scope
        from .resource_runtime_budget import guard_native_effect

        request = _phase_request(self.request, 'spawn')
        if canonical_digest(list(argv)) != request['argv_digest']:
            raise ValueError('resource process argv digest drift')
        with action_scope(self.store):
            state = self.store.read()
            row = _bound_row(state, request)
            _source(state, request, row)
            _authorize(state, self.controller_check, _context(request, row), row)
            if (row.get('process') or {}).get('spawn') is not None:
                raise ValueError('resource process spawn already recorded')
            _charge(self.store, state, request, row)
            guard_native_effect(self.store, state)
            yield

    def observe(self, kind, proc):
        if kind != 'spawn':
            return
        request = _phase_request(self.request, 'spawn')
        self._record(request, proc)
        self.proc = proc

    def finish(self, proc, actual_capture):
        from .runtime_capture import is_original_delivery

        if self.proc is not proc or not is_original_delivery(proc, actual_capture):
            raise ValueError('resource custody original Popen and capture required')
        self._record(_phase_request(self.request, 'stop'), proc)
        finish = _phase_request(self.request, 'finish')
        _record_capture(self.store, finish, proc, actual_capture, self.controller_check)
        self._record(finish, proc)

    def _record(self, request, proc):
        record_original(self.store, request, proc,
                        expected_revision=self.store.read()['revision'],
                        controller_check=self.controller_check)


def _capture_document(actual):
    eof = dict(getattr(actual, 'reader_eof', {}) or {})
    drained = bool(getattr(actual, 'drained', False))
    utf8_valid = bool(getattr(actual, 'utf8_valid', False))
    failure = getattr(actual, 'failure', None)
    complete = drained and utf8_valid and eof.get('stdout') is True and eof.get('stderr') is True
    refs = {}
    for stream in ('stdout', 'stderr'):
        ref = getattr(actual, stream + '_ref', None)
        digest = getattr(actual, stream + '_sha256', None)
        refs[stream + '_ref'] = ref if ref and ref['sha256'] == digest else None
    if not all(refs.values()):
        complete = False
        failure = failure or 'original runtime log write or readback failed'
    outcome = 'released' if complete and failure is None else 'released_failed'
    document = {
        'schema': CAPTURE_SCHEMA, 'drained': drained,
        'reader_eof': {'stdout': eof.get('stdout') is True, 'stderr': eof.get('stderr') is True},
        'utf8_valid': utf8_valid, 'outcome': outcome, **refs}
    if outcome == 'released_failed':
        document['failure'] = failure or 'incomplete actual capture'
    return document


def _phase_request(request, phase):
    cloned = copy.deepcopy(request)
    cloned['phase'] = phase
    key = request['idempotency_key']
    suffix = ':' + phase
    cloned['idempotency_key'] = key if key.endswith(suffix) else key + suffix
    return cloned


def _charge(store, state, request, row):
    from .resource_runtime_budget import authorized

    event = {'action': 'record_resource_process', 'resource_id': row['resource_id'],
             'payload': request}
    authorized(store, event, for_item(state, row), state=state)


def accept_failure(state, row, request, proof):
    import json

    payload = request['payload']
    if set(payload) != {'evidence'}:
        raise ValueError('resource failed process acceptance evidence required')
    accepted = json.loads(read_ref(payload['evidence']))
    if not isinstance(accepted, dict) or set(accepted) != _FAILURE_KEYS:
        raise ValueError('resource failed process acceptance fields invalid')
    policy = for_item(state, row)
    if (proof.get('scope_complete') is not True or accepted['actor_id'] != proof['actor_id']
            or accepted['author_id'] != policy['author_id']
            or accepted['idempotency_key'] != request['idempotency_key']):
        raise ValueError('resource failed process acceptance actor or original request mismatch')
    process = row.get('process')
    if not isinstance(process, dict) or process.get('occupancy') != 'held':
        raise ValueError('resource failed process not pending acceptance')
    process['failure_acceptance'] = accepted
    process['occupancy'] = 'released_failed'
    if not qualified_physical_release(row):
        raise ValueError('resource failed process original release proof incomplete')
    row['reason'] = 'independent failure acceptance recorded; business status unchanged'
    return row


def _receipt(decision, request, revision, record_digest):
    return {'schema': 'resource-process-record-receipt/1', 'decision': decision,
            'phase': request['phase'], 'resource_id': request['resource_id'],
            'store_revision': revision, 'record_digest': record_digest}


def _prior(state, key):
    requests = state.get('data', {}).get('resource_reclaims', {}).get('requests', {})
    for item in requests.values():
        if item.get('key') == key:
            return item
    return None


def _stored_row(state, request):
    row = state.get('data', {}).get('resource_reclaims', {}).get('rows', {}).get(request['resource_id'])
    if not isinstance(row, dict):
        raise ValueError('resource process owned row required')
    return copy.deepcopy(row)


def _request(request):
    if (not isinstance(request, dict) or set(request) != _KEYS
            or request.get('schema') != SCHEMA):
        raise ValueError('resource process request fields invalid')
    if request['phase'] not in PHASES:
        raise ValueError('resource process phase invalid')
    for key in ('resource_id', 'work_ref', 'owner', 'attempt_id'):
        if not isinstance(request[key], str) or not request[key] or len(request[key]) > 128:
            raise ValueError('resource process identity invalid')
    if type(request['epoch']) is not int or request['epoch'] < 1:
        raise ValueError('resource process epoch invalid')
    if (not isinstance(request['policy_digest'], str)
            or not re.fullmatch('[0-9a-f]{64}', request['policy_digest'])
            or not isinstance(request['argv_digest'], str)
            or not re.fullmatch('[0-9a-f]{64}', request['argv_digest'])
            or not isinstance(request['idempotency_key'], str)
            or not re.fullmatch(r'[A-Za-z0-9:._-]{1,128}', request['idempotency_key'])):
        raise ValueError('resource process request digest/key invalid')


def _bound_row(state, request):
    rows = state.get('data', {}).get('resource_reclaims', {}).get('rows', {})
    row = rows.get(request['resource_id'])
    if not isinstance(row, dict) or row.get('kind') != 'owned_empty_dir':
        raise ValueError('resource process owned row required')
    if row.get('state') == 'reclaimed':
        raise ValueError('resource process physical identity cannot reopen')
    for key in ('work_ref', 'owner', 'policy_digest', 'epoch'):
        if row.get(key) != request[key]:
            raise ValueError('resource process row binding drift')
    return row


def _source(state, request, row):
    policy = for_item(state, row)
    if policy is None:
        raise ValueError('resource process explicit accepted policy required')
    _binding(request['source_binding'], policy)


def _binding(binding, policy):
    if not isinstance(binding, dict) or set(binding) != _PRODUCER:
        raise ValueError('resource process source binding fields invalid')
    producer = producer_identity()
    if any(binding.get(key) != producer[key] for key in producer):
        raise ValueError('resource process producer identity drift')
    runtime_ref = binding['runtime_ref']
    read_ref(runtime_ref)
    required = ((Path(producer['source_path']).resolve(), producer['source_sha256']),
                (Path(runtime_ref['path']).resolve(), runtime_ref['sha256']))
    sources = {(Path(ref['path']).resolve(), ref['sha256']) for ref in policy['source_refs']}
    if not set(required) <= sources:
        raise ValueError('resource process source references not approved by policy')
    from . import runtime as runtime_module
    if Path(binding['runtime_ref']['path']).resolve() != Path(runtime_module.__file__).resolve():
        raise ValueError('resource process runtime source binding drift')


def _observed(request, proc, row):
    if canonical_digest(list(getattr(proc, 'args', ()))) != request['argv_digest']:
        raise ValueError('resource process argv digest drift')
    observed = observe_original(proc).payload()
    if not _valid_observation(observed) or observed['creation_time_status'] != 'observed':
        raise ValueError('resource process original observation unproven')
    if request['phase'] == 'spawn':
        if observed['exit_code'] != 259:
            raise ValueError('resource process spawn requires live original child')
    elif observed['exit_code'] == 259:
        raise ValueError('resource process stop requires real terminal exit')
    if request['phase'] in ('stop', 'finish'):
        spawn = (row.get('process') or {}).get('spawn')
        if not isinstance(spawn, dict):
            raise ValueError('resource process stop requires original spawn')
        if any(observed[key] != spawn[key] for key in ('pid', 'pid_creation_time')):
            raise ValueError('resource process original handle/PID drift')
        if request['phase'] == 'finish' and (row.get('process') or {}).get('stop') is None:
            raise ValueError('resource process finish requires original stop')
    return observed


def _context(request, row):
    return {'input_digest': canonical_digest(request), 'request': request,
            'phase': request['phase'],
            'row': {key: row.get(key) for key in
                    ('resource_id', 'work_ref', 'owner', 'policy_digest', 'epoch',
                     'participants', 'object_digest')}}


def _authorize(state, callback, context, row):
    policy = for_item(state, row)
    if policy is None:
        raise ValueError('resource process explicit accepted policy required')
    proof = authorize(state, callback, 'record_resource_process', context, selected=policy)
    if proof.get('input_digest') != context['input_digest']:
        raise ValueError('resource process approved input digest missing')
    if any(proof.get(key) != value for key, value in context['request'].items()):
        raise ValueError('resource process approved input differs from exact request')
    return proof


def _merge(process, request, observed):
    key = request['idempotency_key']
    if request['phase'] == 'spawn':
        if process.get('spawn') is not None:
            if process.get('idempotency_key') == key:
                return process
            raise ValueError('resource process spawn already recorded')
        process.update({'schema': PROCESS_SCHEMA, 'spawn': observed, 'stop': None,
                        'finish': None, 'occupancy': 'held',
                        'attempt_id': request['attempt_id'],
                        'argv_digest': request['argv_digest'],
                        'source_binding_digest': canonical_digest(request['source_binding']),
                        'idempotency_key': key,
                        'reason': 'original spawn observed while child still running'})
        return process
    if process.get('spawn') is None:
        raise ValueError('resource process stop/finish requires original spawn')
    if (process.get('attempt_id') != request['attempt_id']
            or process.get('argv_digest') != request['argv_digest']
            or process.get('source_binding_digest') != canonical_digest(request['source_binding'])):
        raise ValueError('resource process original attempt binding drift')
    if request['phase'] == 'stop':
        if process.get('stop') not in (None, observed):
            raise ValueError('resource process original stop drift')
        process['stop'] = observed
        process['reason'] = ('original stop observed; EOF/raw capture remains unknown'
                             if process.get('occupancy') not in ('released', 'released_failed')
                             else 'original stop observed')
        return process
    capture = process.get('capture')
    if not _capture(capture, require_raw=False):
        raise ValueError('resource process finish requires typed runtime capture')
    process['finish'] = observed
    process['occupancy'] = 'released' if capture['outcome'] == 'released' else 'held'
    process['reason'] = 'terminal with typed actual capture; business acceptance separate'
    return process


def _capture(value, *, require_raw=True):
    if not isinstance(value, dict) or value.get('schema') != CAPTURE_SCHEMA:
        return False
    if value.get('outcome') not in ('released', 'released_failed'):
        return False
    if value.get('drained') is not True and value.get('outcome') != 'released_failed':
        return False
    if value.get('outcome') == 'released' and value.get('utf8_valid') is not True:
        return False
    if value.get('outcome') == 'released_failed' and not isinstance(value.get('failure'), str):
        return False
    for key in ('stdout_ref', 'stderr_ref'):
        ref = value.get(key)
        if ref is None and not require_raw and value['outcome'] == 'released_failed':
            continue
        if not isinstance(ref, dict) or set(ref) != {'path', 'sha256'}:
            return False
        try:
            read_ref(ref)
        except (OSError, ValueError):
            return False
    return True
