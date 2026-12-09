"""对账记录形状校验、目标定位与释放配对判据；纯读取，不改入参。"""
from pathlib import Path

from .store import canonical_digest
from .store_claim import _digest, _text, stage_observation_key

_TOP_KEYS = frozenset(('schema claim_id epoch work_ref pid pid_creation_time '
                       'creation_time_status identity_error spawn stop occupancy '
                       'store_revision record_digest').split())
_NESTED_KEYS = frozenset(('schema idempotency_key request_digest store_revision '
                          'record_digest producer observation').split())
_OBS_KEYS = frozenset(('schema pid pid_creation_time creation_time_status '
                       'identity_error win32_error exit_code source_kind').split())
_PRODUCER_KEYS = frozenset(('source_path source_sha256 python_implementation '
                            'python_version handle_source').split())
_ERRORS = frozenset(('platform_unsupported runtime_unsupported process_invalid '
                     'handle_missing api_failed access_denied creation_mismatch').split())


def _uint(value, maximum=None):
    return type(value) is int and value >= 0 and (maximum is None or value <= maximum)


def _signed(value):
    try:
        return (_digest(value.get('record_digest')) and value['record_digest'] ==
                canonical_digest({k: v for k, v in value.items() if k != 'record_digest'}))
    except (TypeError, ValueError, OverflowError, RecursionError):
        return False  # 损坏的非 JSON 内容不能把纯读取消费者变成异常路径。


def _seal(value):
    value['record_digest'] = canonical_digest(
        {k: v for k, v in value.items() if k != 'record_digest'})
    return value


def _valid_observation(value):
    if not isinstance(value, dict) or set(value) != _OBS_KEYS:
        return False
    if (value['schema'] != 'owned-process-observation/1'
            or value['source_kind'] != 'original_popen_handle'):
        return False
    pid, time = value['pid'], value['pid_creation_time']
    if not (pid == 'unknown' or (_uint(pid) and pid > 0)):
        return False
    if not (time == 'unknown' or (isinstance(time, str) and time.isascii()
                                  and time.isdecimal() and bool(time.strip('0')))):
        return False
    if not (value['win32_error'] is None or _uint(value['win32_error'])):
        return False
    if not (value['exit_code'] == 'unknown' or _uint(value['exit_code'], 2**32 - 1)):
        return False
    if value['creation_time_status'] == 'observed':
        return (pid != 'unknown' and time != 'unknown'
                and value['identity_error'] is None and value['win32_error'] is None
                and _uint(value['exit_code'], 2**32 - 1))
    return (value['creation_time_status'] in ('unknown', 'observation_failed')
            and value['identity_error'] in tuple(_ERRORS)
            and time == 'unknown' and value['exit_code'] == 'unknown')


def _valid_producer(value):
    return (isinstance(value, dict) and set(value) == _PRODUCER_KEYS
            and isinstance(value['source_path'], str)
            and Path(value['source_path']).is_absolute()
            and _digest(value['source_sha256'])
            and value['python_implementation'] == 'CPython'
            and value['python_version'] == '3.12.14'
            and value['handle_source'] == 'original_popen_handle')


def _valid_nested(value, kind):
    keys = _NESTED_KEYS | ({'stop_status', 'exit_code'} if kind == 'stop' else set())
    if not isinstance(value, dict) or set(value) != keys:
        return False
    if not (value['schema'] == 'reconciliation-' + kind + '/1'
            and _text(value['idempotency_key']) and _digest(value['request_digest'])
            and _uint(value['store_revision']) and _valid_producer(value['producer'])
            and _valid_observation(value['observation']) and _signed(value)):
        return False
    if kind == 'spawn':
        return True
    return (value['stop_status'] == 'writer_stopped'
            and _uint(value['exit_code'], 2**32 - 1) and value['exit_code'] != 259
            and value['observation']['creation_time_status'] == 'observed'
            and value['exit_code'] == value['observation']['exit_code'])


def _valid_top(row, held, revision, *, state=None, checked_lifecycle_rows=None):
    if not isinstance(row, dict) or set(row) != _TOP_KEYS or not _signed(row):
        return False
    if row['schema'] != 'reconciliation-observation/1':
        return False
    if any(row[key] != held[key] for key in ('claim_id', 'epoch', 'work_ref', 'occupancy')):
        return False
    if not (_uint(row['epoch']) and row['epoch'] >= 1
            and _uint(row['store_revision']) and row['store_revision'] <= revision
            and _valid_nested(row['spawn'], 'spawn')):
        return False
    spawn = row['spawn']
    if 'start_permit' in held and not _valid_stage_pair(row, held):
        return False
    if type(row['pid']) is not type(spawn['observation']['pid']):
        return False
    if spawn['store_revision'] > row['store_revision']:
        return False
    if any(row[key] != spawn['observation'][key] for key in
           ('pid', 'pid_creation_time', 'creation_time_status', 'identity_error')):
        return False
    if row['occupancy'] == 'held':
        if row['stop'] is None:
            return row['store_revision'] == spawn['store_revision']
        return _valid_held_stop(row, spawn)
    stop = row['stop']
    return (row['occupancy'] == 'released' and held['start_intent'] == 'not_started'
            and _valid_nested(stop, 'stop')
            and _release_revision(state, row, held,
                                  checked_lifecycle_rows=checked_lifecycle_rows)
            and spawn['producer'] == stop['producer']
            and spawn['observation']['creation_time_status'] == 'observed'
            and all(spawn['observation'][key] == stop['observation'][key]
                    for key in ('pid', 'pid_creation_time')))


def _release_revision(state, row, claim, *, checked_lifecycle_rows=None):
    if claim['store_revision'] == row['store_revision'] == row['stop']['store_revision']:
        return True
    if state is None or claim['store_revision'] != row['store_revision']:
        return False
    return _later_release_witness(
        state, row, claim, checked_lifecycle_rows=checked_lifecycle_rows)


def _later_release_witness(state, native, claim, *, checked_lifecycle_rows=None):
    """跨 CAS 释放只消费准确原 LC 见证；不重观测、不递归 registry、不改旧 stop。"""
    from agent_coop import project_execution as execution, store_lifecycle
    from agent_coop import project_execution_read as read, execution_capture, resource_policy
    try:
        rows = store_lifecycle._lifecycle_rows(state, checked_lifecycle_rows)
        releases = [r for r in rows if read.document(r)['axis'] == 'project_execution'
                    and read.document(r)['observation'].get('operation') == 'release'
                    and read.document(r)['observation'].get('claim_id') == claim['claim_id']
                    and read.document(r)['observation'].get('epoch') == claim['epoch']]
        if len(releases) != 1:
            return False
        release = releases[0]
        request = {'schema': execution.REQUEST_SCHEMA,
                   'idempotency_key': release['idempotency_key'], **read.document(release)}
        obs = request['observation']
        stop = read.signed_envelope(read.by_digest(state, obs['execution_receipt_digest']))
        stopped = read.document(stop)['observation']
        if (not native['stop']['store_revision'] <= stop['store_revision']
                < release['store_revision'] == native['store_revision'] <= state['revision']
                or read.document(stop)['axis'] != 'project_execution'
                or stopped.get('operation') not in read.STOP_OPERATIONS
                or stopped.get('stop_observation_digest') != native['stop']['record_digest']
                or any(stopped.get(k) != obs.get(k) for k in
                       ('permit_record_digest', 'claim_id', 'epoch', 'attempt_id'))
                or read.document(stop)['work_ref'] != claim['work_ref']
                or request['work_ref'] != claim['work_ref']
                or obs['reason'] != 'original_process_stopped'):
            return False
        execution._require_release_history(state, request, obs, stopped)
        starts = [r for r in read.project_rows(state, 'start') if read.document(r)[
            'observation']['permit_record_digest'] == obs['permit_record_digest']]
        if len(starts) != 1 or starts[0]['record_digest'] != stopped['start_record_digest']:
            return False
        if not execution_capture.release_complete(stopped['capture'], native['stop']['observation']):
            return False
        snapshot = stopped['execution_snapshot']
        for ref in snapshot['source_refs'] + snapshot['artifact_refs']:
            resource_policy.read_ref(ref)
        return True
    except Exception:
        return False


def _valid_held_stop(row, spawn):
    """正式 stop 已存但 capture 不足的 HOLD：保留事实，占用仍 held。"""
    stop = row['stop']
    if not _valid_nested(stop, 'stop'):
        return False
    return (row['store_revision'] == stop['store_revision']
            and spawn['producer'] == stop['producer']
            and spawn['observation']['creation_time_status'] == 'observed'
            and all(spawn['observation'][key] == stop['observation'][key]
                    for key in ('pid', 'pid_creation_time')))


def _valid_stage_pair(row, claim):
    spawn, stop = row['spawn'], row['stop']
    return (spawn['idempotency_key'] == stage_observation_key(claim, 'spawn')
            and spawn['store_revision'] > claim['start_permit']['issued_revision']
            and (stop is None or isinstance(stop, dict)
                 and stop.get('idempotency_key') == stage_observation_key(claim, 'stop')))


def _c4_reserve(claim):
    """True 精确 C4 reserve 域；False 域内坏后缀；None 非该域。"""
    key = claim.get('idempotency_key')
    if not isinstance(key, str) or not key.startswith('project-execution:reserve:'):
        return None
    return key == 'project-execution:reserve:' + claim['request_digest']


def _target_candidate(claim, kind, request_key):
    """仅真实 C4 已签 reserve 或原 legacy start_pending+permit 可作 formal 目标。"""
    reserve = _c4_reserve(claim)
    if reserve is True:
        return stage_observation_key(claim, kind) == request_key
    if reserve is False:
        return False
    if 'start_permit' in claim or claim['start_intent'] == 'start_pending':
        return ('start_permit' in claim
                and stage_observation_key(claim, kind) == request_key)
    return False


def _target(loaded, request, kind):
    """先定位历史 nested key，不能先把后继 held 当作旧请求目标。"""
    claims, rows = loaded
    for row in rows:
        if row[kind] is not None and row[kind]['idempotency_key'] == request['idempotency_key']:
            held = next(c for c in claims if c['claim_id'] == row['claim_id'])
            return held, row, row[kind]
    held = [c for c in claims if c['occupancy'] == 'held']
    if any(_c4_reserve(claim) is False for claim in held):
        return None
    candidates = [c for c in held
                  if _target_candidate(c, kind, request['idempotency_key'])]
    if candidates:
        if len(candidates) != 1:
            return None
        claim = candidates[0]
    elif (len(held) == 1 and held[0]['start_intent'] == 'not_started'
          and _c4_reserve(held[0]) is None):
        claim = held[0]
    else:
        return None
    row = next((r for r in rows if r['claim_id'] == claim['claim_id']), None)
    if (kind == 'spawn' and row is not None) or (kind == 'stop' and row is None):
        return None
    return claim, row, None


def _identity_matches(observed, row, kind):
    return (observed['creation_time_status'] == 'observed'
            and all(observed[key] == row[key] for key in ('pid', 'pid_creation_time'))
            and (kind != 'stop' or (observed['exit_code'] != 259
                 and (row['stop'] is None or observed['exit_code'] == row['stop']['exit_code']))))


def _qualified_release_pair(loaded, claim):
    """仅本模块及已持有本次 _registry 结果的受信调用方复用；不代替 public 边界加载。"""
    return (loaded is not None and isinstance(claim, dict)
            and claim.get('occupancy') == 'released'
            and claim.get('start_intent') == 'not_started'
            and any(item == claim for item in loaded[0]))


def qualified_release_pair(state, claim):
    """三个消费者共用的纯配对判据；未知/坏输入只返回 False。"""
    from . import reconciliation
    loaded = reconciliation._registry(state)
    return reconciliation._qualified_release_pair(loaded, claim)
