"""stage claim owner：行校验、初始/唯一后继 claim 与事务内停止释放。

范围：claim/1、epoch 1 新 UUID、held/not_started；独立公共释放与许可仍拒绝。
不写 pin、attempt/session/pid 或业务接受；停止配对事实归 reconciliation。
维护：本模块唯一维护 claim 结构及状态更新，Store 只保留薄转发。
状态：C2 SOURCE 候选；模拟执行不代表接收、真实 OS 验证或生产授权。
来源：既有 C4 claim owner 及准确 stage 计划 950de59a §3–§5。
"""
import copy
import uuid
from contextlib import contextmanager

from agent_coop.authority_guard import ConfigError
from agent_coop.store import canonical_digest
from agent_coop.store_transactions import (
    WRITE_RESULT_SCHEMA, classify_managed_write, mutate_managed_transaction)

REQUEST_SCHEMA = 'claim-commit-request/1'
CLAIM_SCHEMA = 'claim/1'
START_REQUEST = 'resource-exit-start-permit-request/1'
COLLECTION = 'claims'
IDEMPOTENCY_KEY = 'claim:fixture-occupancy'
REQUEST_KEYS = frozenset({'schema', 'work_ref'})
ROW_KEYS = frozenset({
    'schema', 'claim_id', 'idempotency_key', 'request_digest', 'work_ref',
    'epoch', 'start_intent', 'occupancy', 'store_revision', 'record_digest'})
_MAX_TEXT = 512
_HEX = frozenset('0123456789abcdef')


def _text(value):
    if not (isinstance(value, str) and value and len(value) <= _MAX_TEXT
            and '\n' not in value and '\r' not in value):
        return False
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        return False
    return True


def _digest(value):
    return (isinstance(value, str) and len(value) == 64
            and all(char in _HEX for char in value))


def _result(decision, code, item_digest, request_digest, revision):
    return {
        'schema': WRITE_RESULT_SCHEMA, 'decision': decision, 'code': code,
        'collection': COLLECTION, 'item_digest': item_digest,
        'request_digest': request_digest, 'store_revision': revision}


def _no_write(store, decision, code, request_digest=None):
    return _result(decision, code, None, request_digest,
                   store.read()['revision'])


def _validate_request(request):
    if not isinstance(request, dict):
        return 'type_invalid'
    if set(request) - REQUEST_KEYS:
        return 'unknown_field'
    if REQUEST_KEYS - set(request):
        return 'missing_field'
    if request.get('schema') != REQUEST_SCHEMA:
        return 'schema_unknown'
    if not _text(request.get('work_ref')):
        return 'type_invalid'
    return None


def _valid_row(row):
    """结构/类型/摘要完整校验；任一不符即为不可验证行。"""
    if not isinstance(row, dict) or set(row) not in (ROW_KEYS, ROW_KEYS | {'start_permit'}):
        return False
    if row['schema'] != CLAIM_SCHEMA:
        return False
    texts = ('claim_id', 'idempotency_key', 'work_ref',
             'start_intent', 'occupancy')
    if not all(_text(row[key]) for key in texts):
        return False
    for key in ('epoch', 'store_revision'):
        value = row[key]
        if isinstance(value, bool) or type(value) is not int:
            return False
    if row['epoch'] < 1 or row['store_revision'] < 0:
        return False
    if (row['occupancy'] not in ('held', 'released')
            or row['start_intent'] not in ('not_started', 'start_pending')):
        return False
    if not (_digest(row['request_digest']) and _digest(row['record_digest'])):
        return False
    if 'start_permit' in row and not _valid_start_permit(row):
        return False
    body = {key: value for key, value in row.items()
            if key != 'record_digest'}
    try:
        return row['record_digest'] == canonical_digest(body)
    except (TypeError, ValueError, OverflowError):
        return False  # 编码/序列化失败是坏记录，不是读取异常或有效空闲。


def _valid_start_permit(row):
    permit = row['start_permit']
    keys = {'dispatch_ref', 'stage_digest', 'argv_digest', 'attempt_id', 'issued_revision'}
    if not isinstance(permit, dict) or set(permit) != keys:
        return False
    ref = permit['dispatch_ref']
    return (isinstance(ref, dict) and set(ref) == {'path', 'sha256'}
            and _text(ref['path']) and _digest(ref['sha256'])
            and _digest(permit['stage_digest']) and _digest(permit['argv_digest'])
            and _text(permit['attempt_id']) and type(permit['issued_revision']) is int
            and 0 < permit['issued_revision'] <= row['store_revision']
            and (row['occupancy'] == 'held') == (row['start_intent'] == 'start_pending'))


def _claim_rows(state):
    """返回已校验的 (data, rows)；任一行不可验证、claim_id 或幂等键重复时返回 None。"""
    data = state.get('data')
    if not isinstance(data, dict):
        return None
    rows = data.get(COLLECTION, [])
    if not isinstance(rows, list):
        return None
    seen_ids, seen_keys = set(), set()
    for row in rows:
        if (not _valid_row(row) or row['claim_id'] in seen_ids
                or row['idempotency_key'] in seen_keys):
            return None
        seen_ids.add(row['claim_id'])
        seen_keys.add(row['idempotency_key'])
    return data, rows


def pin_claim_slot(claims, idempotency_key, work_ref):
    """新 pin-only epoch 或冲突码；占用/幂等/maxepoch 归本 claim owner 唯一判定。"""
    if any(row['occupancy'] == 'held' for row in claims):
        return 'claim_occupancy_conflict'
    if any(row['idempotency_key'] == idempotency_key for row in claims):
        return 'identity_conflict'
    return max((row['epoch'] for row in claims
                if row['work_ref'] == work_ref), default=0) + 1


def held_group_conflict(state, work_refs):
    """只读并发 held 判据：委托 lifecycle_axes 由登记 review_children 派生。"""
    from agent_coop import lifecycle_axes
    return lifecycle_axes.held_group_conflict(state, work_refs)


def held_pin_claim(claims, claim_id):
    """pin-only held/not_started/无 start_permit/pc-pin 前缀的唯一判定。"""
    claim = next((row for row in claims if row['claim_id'] == claim_id), None)
    if claim is None:
        return None
    if (claim['occupancy'] != 'held'
            or claim['start_intent'] != 'not_started'
            or 'start_permit' in claim
            or not claim['idempotency_key'].startswith('pc-pin:')):
        return None
    return claim


def _authority_reject(state, request_digest):
    config = state.get('config')
    if isinstance(config, dict) and config.get('authority_scope') == 'stage_store':
        return None
    return _result('rejected', 'production_authority_unproven', None,
                   request_digest, state['revision'])


def _classify_claim(rows, request_digest, expected_revision, loaded_revision):
    idem = next((row for row in rows
                 if row['idempotency_key'] == IDEMPOTENCY_KEY), None)
    held = [row for row in rows if row['occupancy'] == 'held']
    identity = held[0] if held else None
    kind = classify_managed_write(
        idempotency_match=idem, identity_match=identity,
        request_digest=request_digest, proposed_record_digest=None,
        expected_revision=expected_revision, loaded_revision=loaded_revision)
    outcome = kind['outcome']
    if outcome == 'proceed':
        return outcome, None
    if outcome == 'replay':
        return outcome, _result(
            'idempotent', kind['code'], idem['record_digest'],
            idem['request_digest'], idem['store_revision'])
    if outcome in ('digest_conflict', 'identity_conflict'):
        stored = idem if outcome == 'digest_conflict' else identity
        return outcome, _result('conflict', kind['code'],
                                stored['record_digest'], request_digest,
                                loaded_revision)
    return outcome, _result('conflict', kind['code'], None,
                            request_digest, loaded_revision)


def _new_claim_row(request_digest, work_ref, revision):
    row = {
        'schema': CLAIM_SCHEMA, 'claim_id': 'claim:' + uuid.uuid4().hex,
        'idempotency_key': IDEMPOTENCY_KEY, 'request_digest': request_digest,
        'work_ref': work_ref, 'epoch': 1, 'start_intent': 'not_started',
        'occupancy': 'held', 'store_revision': revision}
    row['record_digest'] = canonical_digest(row)
    return row


def new_pin_claim_row(request_digest, work_ref, revision, epoch,
                      idempotency_key):
    """pin-only claim 构造：复用原 shape/签名，仅显式 epoch 与 pc-pin key。"""
    if (not _digest(request_digest) or not _text(work_ref)
            or not _text(idempotency_key) or isinstance(epoch, bool)
            or type(epoch) is not int or epoch < 1
            or isinstance(revision, bool) or type(revision) is not int
            or revision < 0):
        raise ConfigError('type_invalid')
    row = _new_claim_row(request_digest, work_ref, revision)
    row['epoch'] = epoch
    row['idempotency_key'] = idempotency_key
    _sign_claim(row)
    return row


def claim_still_holds(store):
    """完整校验 claim 后保占；仅无 held 时检查配对才能判空闲。"""
    from . import reconciliation
    state = store.read()
    claims = _claim_rows(state)
    if claims is None:
        raise ConfigError('claim_record_unverifiable')
    if any(row['occupancy'] == 'held' for row in claims[1]):
        return True  # 保留占用，不以未知观察授予 released/free。
    loaded = reconciliation._registry(state)
    if loaded is None:
        raise ConfigError('claim_record_unverifiable')
    for row in loaded[0]:
        if not reconciliation._qualified_release_pair(loaded, row):
            raise ConfigError('occupancy_release_unproven')
    return False


def commit_initial_claim_transaction(store, request, *, expected_revision):
    if isinstance(expected_revision, bool) or type(expected_revision) is not int:
        raise ConfigError('type_invalid')
    code = _validate_request(request)
    if code is not None:
        request_digest = (canonical_digest(request)
                          if isinstance(request, dict) else None)
        return copy.deepcopy(_no_write(store, 'rejected', code,
                                       request_digest))
    request_digest = canonical_digest(request)

    def apply(state, next_revision):
        rejected = _authority_reject(state, request_digest)
        if rejected is not None:
            return False, rejected
        loaded = _claim_rows(state)
        if loaded is None:
            return False, _result(
                'rejected', 'claim_record_unverifiable', None,
                request_digest, state['revision'])
        data, rows = loaded
        outcome, result = _classify_claim(
            rows, request_digest, expected_revision, state['revision'])
        if outcome != 'proceed':
            return False, result
        row = _new_claim_row(request_digest, request['work_ref'],
                             next_revision)
        rows.append(row)
        data[COLLECTION] = rows
        return True, _result('appended', 'appended', row['record_digest'],
                             request_digest, next_revision)

    return copy.deepcopy(mutate_managed_transaction(store, apply))


def release_claim_occupancy(store, claim_id, *, expected_revision):
    """独立公共释放仍只读拒绝；不代表原对象对账事务未实现。"""
    if isinstance(expected_revision, bool) or type(expected_revision) is not int:
        raise ConfigError('type_invalid')
    if not _text(claim_id):
        return _no_write(store, 'rejected', 'type_invalid')
    if store.read()['revision'] != expected_revision:
        return _no_write(store, 'conflict', 'revision_conflict')
    loaded = _claim_rows(store.read())
    if loaded is None:
        return _no_write(store, 'rejected', 'claim_record_unverifiable')
    if not any(row['claim_id'] == claim_id and row['occupancy'] == 'held'
               for row in loaded[1]):
        return _no_write(store, 'rejected', 'claim_unproven')
    observations = store.read().get('data', {}).get(
        'reconciliation_observations')
    if not isinstance(observations, list):
        return _no_write(store, 'rejected', 'occupancy_release_unproven')
    matched = False
    for item in observations:
        if not isinstance(item, dict):
            return _no_write(store, 'rejected',
                             'occupancy_release_unproven')
        matched = matched or item.get('claim_id') == claim_id
    if not matched:
        return _no_write(store, 'rejected', 'occupancy_release_unproven')
    return _no_write(store, 'rejected', 'release_not_implemented')


def stage_observation_key(claim, kind):
    return f'resource-exit:{kind}:{claim["claim_id"]}:{claim["request_digest"]}'


def _start_permit_apply(store, state, revision, request, expected_revision, controller):
    from . import adapters
    from .process_observation import _supported_runtime
    from .publication import publication_of
    from .resource_exit import authorize_dispatch
    from .runtime import _budget_gate, _build_env, _resolve_log_dir, _verify_cwd, _verify_hashes
    from .stage_policy import PolicyBlocked, preflight
    digest = canonical_digest(request)
    rejected = _authority_reject(state, digest)
    if rejected is not None:
        return False, rejected
    loaded = _claim_rows(state)
    if loaded is None:
        return False, _result('rejected', 'claim_record_unverifiable', None, digest, state['revision'])
    data, rows = loaded
    existing = next((row for row in rows if row['idempotency_key'] == 'stage-start:' + digest), None)
    if existing is not None:
        return False, _result('idempotent', 'start_permit_consumption_reserved', existing['record_digest'],
                              digest, existing['start_permit']['issued_revision'])
    if expected_revision != state['revision']:
        return False, _result('conflict', 'revision_conflict', None, digest, state['revision'])
    if publication_of(store.root, state['revision']) != 'ok':
        return False, _result('rejected', 'publication_pending', None, digest, state['revision'])
    ticket, profile, prompt = authorize_dispatch(state, request['dispatch_ref'], controller)
    stage_policy = preflight(state)
    if stage_policy is None:
        return False, _result('rejected', 'stage_start_budget_unconfigured', None, digest, state['revision'])
    # 已发布链有 revision + 1 条事件，预留准确许可、spawn 和 stop 三条。
    if state['revision'] + 4 > stage_policy['limits']['event_count']:
        raise PolicyBlocked('event_count', stage_policy)
    if not _supported_runtime():
        return False, _result('rejected', 'start_permit_runtime_unsupported', None, digest, state['revision'])
    _verify_cwd(profile, store.root)
    _verify_hashes(profile)
    _budget_gate(profile)
    _build_env(profile['permissions']['environment'])
    log_dir = store.runtime_dir / 'resource-exit' / ticket['attempt_id']
    if _resolve_log_dir(store.root, log_dir).exists():
        return False, _result('rejected', 'stage_attempt_original_exists', None, digest, state['revision'])
    target = ('resource_id', 'work_ref', 'object_digest', 'policy_digest', 'epoch', 'stage', 'role',
              'source_digest', 'subject_digest')
    exact_stage = canonical_digest({key: ticket[key] for key in target})
    if any(row.get('start_permit', {}).get('stage_digest') == exact_stage
           or row.get('start_permit', {}).get('attempt_id') == ticket['attempt_id'] for row in rows):
        return False, _result('conflict', 'stage_dispatch_already_reserved', None, digest, state['revision'])
    argv = adapters.command(profile, prompt, ticket['session_id'])
    row = _new_claim_row(digest, ticket['work_ref'], revision)
    row.update(start_intent='start_pending', idempotency_key='stage-start:' + digest, start_permit={
        'dispatch_ref': request['dispatch_ref'], 'stage_digest': exact_stage, 'argv_digest': canonical_digest(argv),
        'attempt_id': ticket['attempt_id'], 'issued_revision': revision})
    _sign_claim(row)
    rows.append(row)
    data[COLLECTION] = rows
    return True, _result('appended', 'start_permit_reserved', row['record_digest'], digest, revision)


def issue_start_permit(store, request, *, expected_revision, controller_check=None):
    """仅获准的受管闭环阶段原子占用，普通启动接口保留原拒绝。"""
    if not isinstance(request, dict) or request.get('schema') != START_REQUEST:
        return _no_write(store, 'rejected', 'start_permit_unavailable')
    if (set(request) != {'schema', 'dispatch_ref'} or type(expected_revision) is not int
            or expected_revision < 0 or not callable(controller_check)):
        return _no_write(store, 'rejected', 'stage_start_authority_unproven')
    request = copy.deepcopy(request)
    def apply(state, revision):
        return _start_permit_apply(store, state, revision, request, expected_revision, controller_check)
    return copy.deepcopy(mutate_managed_transaction(store, apply))


class StageCustody:
    """一次已发布许可与同一原进程的对账边界。"""

    def __init__(self, store, claim):
        self.store = store
        self.claim = claim
        self.started = False

    @contextmanager
    def start(self, argv):
        from .publication import publication_of
        from .resource_git import lease
        permit = self.claim['start_permit']
        revision = permit['issued_revision']
        with lease(self.store):
            state = self.store.read()
            checked = _claim_rows(state)
            if (self.started or checked is None or not any(row == self.claim for row in checked[1])
                    or state['revision'] != revision or state['paused'] or state['phase'] != 'closing'
                    or canonical_digest(argv) != permit['argv_digest']
                    or publication_of(self.store.root, revision) != 'ok'):
                raise ValueError('resource stage original launch permit not current and published')
            self.started = True
            yield

    def observe(self, kind, proc):
        from .reconciliation import record_original
        request = {'schema': f'reconciliation-{kind}-request/1',
                   'idempotency_key': stage_observation_key(self.claim, kind),
                   'expected_revision': self.store.read()['revision']}
        result = record_original(self.store, request, proc, kind)
        if result['decision'] != 'appended':
            raise ValueError(f'resource stage original {kind} not verified: {result["code"]}')


def _release_in_reconciliation(claim, revision):
    """仅原对象停止对账的写事务调用；不提供独立释放授权。"""
    expected = 'start_pending' if 'start_permit' in claim else 'not_started'
    if claim['occupancy'] != 'held' or claim['start_intent'] != expected:
        raise ConfigError('occupancy_release_unproven')
    claim.update(occupancy='released', start_intent='not_started', store_revision=revision)
    _sign_claim(claim)


def release_after_qualified_stop(state, claim_id, epoch):
    """正式 release LC 已核 capture/stop/epoch 后，在同 state 精确释放该 claim。

    只按 claim_id+epoch 定点，不沿“全根唯一 held”猜目标，也不放开独立公共释放。
    """
    if not _text(claim_id) or isinstance(epoch, bool) or type(epoch) is not int:
        raise ConfigError('type_invalid')
    loaded = _claim_rows(state)
    if loaded is None:
        raise ConfigError('claim_record_unverifiable')
    matches = [row for row in loaded[1] if row['claim_id'] == claim_id]
    if len(matches) != 1:
        raise ConfigError('claim_release_unproven')
    claim = matches[0]
    if claim['occupancy'] != 'held' or claim['epoch'] != epoch:
        raise ConfigError('claim_release_unproven')
    revision = state['revision'] + 1
    claim.update(occupancy='released', start_intent='not_started',
                 store_revision=revision)
    _sign_claim(claim)
    from . import reconciliation
    rows = (state.get('data') or {}).get(reconciliation.COLLECTION)
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict) and row.get('claim_id') == claim_id:
                row['occupancy'] = 'released'
                row['store_revision'] = revision
                reconciliation._seal(row)


def _sign_claim(claim):
    claim['record_digest'] = canonical_digest(
        {key: value for key, value in claim.items() if key != 'record_digest'})


def _successor_apply(state, revision, request, expected_revision):
    from . import reconciliation
    digest = canonical_digest(request)
    rejected = _result('rejected', 'claim_unproven', None, digest, state['revision'])
    if _authority_reject(state, digest) is not None:
        return False, _authority_reject(state, digest)
    loaded = reconciliation._registry(state)
    if loaded is None:
        return False, rejected
    claims, _ = loaded
    parent = next((row for row in claims
                   if row['claim_id'] == request['previous_claim_id']), None)
    if parent is None or not reconciliation.qualified_release_pair(state, parent):
        return False, rejected
    key = 'claim:successor:' + digest
    existing = next((row for row in claims if row['idempotency_key'] == key), None)
    if existing is not None:
        if existing['request_digest'] != digest or existing['work_ref'] != parent['work_ref']:
            return False, rejected
        return False, _result('idempotent', 'idempotent', existing['record_digest'],
                               existing['request_digest'], existing['store_revision'])
    if state['revision'] != expected_revision or any(c['occupancy'] == 'held' for c in claims):
        return False, _result('conflict', 'revision_or_occupancy_conflict', None,
                               digest, state['revision'])
    row = _new_claim_row(digest, parent['work_ref'], revision)
    row['idempotency_key'] = key
    row['record_digest'] = canonical_digest(
        {name: value for name, value in row.items() if name != 'record_digest'})
    claims.append(row)
    state['data'][COLLECTION] = claims
    return True, _result('appended', 'appended', row['record_digest'], digest, revision)


def commit_successor_claim_transaction(store, request, *, expected_revision):
    if (not isinstance(request, dict)
            or set(request) != {'schema', 'previous_claim_id'}
            or request['schema'] != 'claim-successor-request/1'
            or not _text(request['previous_claim_id'])
            or type(expected_revision) is not int or expected_revision < 0):
        return _no_write(store, 'rejected', 'type_invalid')
    def apply(state, revision):
        return _successor_apply(state, revision, request, expected_revision)
    return copy.deepcopy(mutate_managed_transaction(store, apply))
