"""owned_empty_dir 生命周期与精确空叶物理效果（B2）。

范围：release 门（须已 qualified_physical_release）、双 PRE 审核后 archive、
prepare_remove、先持久 committed removing intent 再真实 rmdir 的 apply、写独占
durable effect FileRef，以及只凭此前 intent+原件（不以 absence 或客户端自报
JSON 推断）的 typed reconcile。不重开已 reclaimed 身份，不产生第二删除路径，
不触碰旧 stage_store record/claims，不新增台账。
维护：本模块是 owned_empty_dir release→ready→archive→prepare_remove→apply→
reconcile 的唯一 owner；注册/策略仍在 resource_empty_dir。
状态：候选实现；仅经 Store.apply_resource_intent→resource_reclaim.apply 调用。
来源：冻结计划 5840 B2、43f97 定点补充、Root f9ac 必要分解准入。
"""
import hashlib
import json
import os
import stat

from pathlib import Path

from . import resource_empty_dir_archive as archive
from . import resource_review as review
from .paths import canonical_absolute
from .resource_control import commit as _commit
from .resource_policy import for_item, read_ref, released, renewal_window
from .resource_process import accept_failure, qualified_physical_release
from .store import canonical_digest

KIND = 'owned_empty_dir'
EFFECT_SCHEMA = 'resource-owned-empty-dir-effect/1'
INTENT_SCHEMA = 'resource-owned-empty-dir-removing-intent/1'
LIFECYCLE = frozenset((
    'release', 'archive', 'prepare_remove', 'apply', 'reconcile', 'hold', 'accept', 'release_failed'))
_RELEASE_KEYS = frozenset(('schema', 'object_digest', 'work_ref', 'hold', 'terminal_ref'))
_EFFECT_KEYS = frozenset((
    'schema', 'action', 'cleanup_id', 'epoch', 'object_digest', 'policy_digest',
    'request_digest', 'path', 'pre_identity', 'parent_identity', 'root_identity',
    'rmdir_exit', 'post_present'))
_RESULT_KEYS = frozenset(('schema', 'cleanup_id', 'object_digest', 'effect', 'effect_ref'))
_RECONCILE_RESULT_KEYS = _RESULT_KEYS | {'reconciliation'}


def apply_row(store, state, row, request, callback, proof):
    """按 kind 分发生命周期动作；reclaimed 物理身份不可重开（accept 除外）。"""
    action, payload = request['action'], request['payload']
    if row.get('kind') != KIND:
        raise ValueError('resource owned empty dir row required')
    if row.get('state') == 'reclaimed' and action != 'accept':
        raise ValueError('resource owned empty dir physical identity cannot reopen')
    if action == 'release_failed':
        return accept_failure(state, row, request, proof)
    if action == 'release':
        return _release(state, row, payload, proof)
    if action == 'archive':
        return _archive(store, state, row, payload)
    if action == 'prepare_remove':
        return _prepare(state, row, payload, callback, proof)
    if action == 'apply':
        return _apply(store, state, row, request)
    if action == 'reconcile':
        return _reconcile(state, row, payload)
    if action == 'hold':
        return _hold(row, payload)
    if action == 'accept':
        return _accept(state, row, proof)
    raise ValueError('resource owned empty dir action invalid')


def _release(state, row, payload, proof):
    if set(payload) != {'evidence'}:
        raise ValueError('resource owned empty dir release evidence required')
    document = json.loads(read_ref(payload['evidence']))
    if (not isinstance(document, dict) or set(document) != _RELEASE_KEYS
            or document['schema'] != 'resource-release/1'
            or document['object_digest'] != row['object_digest']
            or document['work_ref'] != row['work_ref'] or document['hold'] is not False):
        raise ValueError('resource owned empty dir release identity/hold invalid')
    read_ref(document['terminal_ref'])
    _hold_policy(state, row)
    row['release'] = payload['evidence']
    terminal = row.get('work_terminal')
    if (terminal and document['terminal_ref'] == terminal['ref']
            and released(row, proof) and qualified_physical_release(row)):
        _idle(state)
        row.pop('hold_reason', None)
        row.update(state='ready', reason='qualified physical release; independent pre-review required')
    else:
        row.update(state='held', reason='exclusive/process release unproven; leaf remains held')
    return row


def _archive(store, state, row, payload):
    from .resource_runtime_budget import guard_native_effect

    if set(payload) != set():
        raise ValueError('resource owned empty dir archive takes no payload')
    if row.get('state') not in ('ready', 'archived') or 'release' not in row:
        raise ValueError('resource owned empty dir release/pre gate required before archive')
    if not qualified_physical_release(row):
        raise ValueError('resource owned empty dir physical process release required')
    _idle(state)
    _hold_policy(state, row)
    review.gate(state, row, 'pre')
    renewal_window(state, row)
    guard_native_effect(store, state)
    row['archive'] = archive.create(for_item(state, row), row)
    row.update(state='archived', reason='empty leaf identity archived; no content bytes to copy')
    return row


def _prepare(state, row, payload, callback, proof):
    if set(payload) != {'cleanup_id', 'archive_adoption_ref'}:
        raise ValueError('resource owned empty dir prepare requires exact archive adoption')
    cleanup = payload['cleanup_id']
    if not isinstance(cleanup, str) or not cleanup or len(cleanup) > 128:
        raise ValueError('resource owned empty dir cleanup identity invalid')
    if row.get('state') != 'archived' or 'archive' not in row:
        raise ValueError('resource owned empty dir archive required before prepare_remove')
    if not qualified_physical_release(row):
        raise ValueError('resource owned empty dir physical process release required')
    _idle(state)
    _hold_policy(state, row)
    review.gate(state, row, 'pre')
    renewal_window(state, row)
    ref = payload['archive_adoption_ref']
    digest = review.archive_adoption(for_item(state, row), row, ref, proof,
                                     state=state, controller=callback)
    row['archive_adoption'] = {'ref': ref, 'digest': digest}
    row['cleanup_id'] = cleanup
    row.update(reason='exact empty leaf prepared; physical rmdir still pending')
    return row


def _apply(store, state, row, request):
    if set(request['payload']) != set():
        raise ValueError('resource owned empty dir apply takes no payload')
    if row.get('state') != 'archived' or 'cleanup_id' not in row:
        raise ValueError('resource owned empty dir exact prepared cleanup required')
    if not qualified_physical_release(row):
        raise ValueError('resource owned empty dir physical process release required')
    _idle(state)
    review.gate(state, row, 'pre')
    _hold_policy(state, row)
    renewal_window(state, row)
    review.verify_stored_adoption(for_item(state, row), row, state)
    intent = _intent(store, row, request)
    effect_path = Path(canonical_absolute(intent['effect_path']))
    effect_path.parent.mkdir(parents=True, exist_ok=True)
    with effect_path.open('xb') as stream:
        identity = os.fstat(stream.fileno())
        intent['effect_identity'] = {'device': identity.st_dev, 'inode': identity.st_ino}
        row['removing_intent'] = intent
        row.update(state='removing', reason='removing intent committed; rmdir pending exact effect')
        _commit(store, request, row, final=False)
        receipt, ref = _execute_effect(store, row, intent, stream)
    intent['effect_digest'] = canonical_digest(receipt)
    intent['effect_ref'] = ref
    row['removing_intent'] = intent
    row['result'] = {'schema': 'resource-result/1', 'cleanup_id': row['cleanup_id'],
                     'object_digest': row['object_digest'], 'effect': receipt, 'effect_ref': ref}
    row['result_digest'] = canonical_digest(row['result'])
    row.update(state='reclaimed', reason='physical empty leaf removed; post review required')
    return row


def _intent(store, row, request):
    path = canonical_absolute(row['identity']['path'])
    parent = Path(path).parent
    name = canonical_digest([row['resource_id'], row['cleanup_id'], row['epoch']])
    effect_path = Path(store.root) / '.runtime' / 'resource-owned-empty-dir' / (name + '.json')
    if not row.get('root_identity') or not row.get('parent_chain'):
        raise ValueError('resource owned empty dir registered root/ancestor identities missing')
    return {'schema': INTENT_SCHEMA, 'cleanup_id': row['cleanup_id'], 'epoch': row['epoch'],
            'resource_id': row['resource_id'], 'object_digest': row['object_digest'],
            'policy_digest': row['policy_digest'], 'request_digest': canonical_digest(request),
            'path': path, 'leaf_identity': {key: row['identity'][key] for key in ('path', 'device', 'inode')},
            'parent_identity': _fi(parent),
            'root_identity': row['root_identity'],
            'parent_chain': row.get('parent_chain'),
            'effect_path': str(effect_path), 'effect_digest': None, 'effect_ref': None}


def _live_chain(root, path):
    root_path = canonical_absolute(root)
    chain = []
    current = Path(path).parent
    while True:
        info = _fi(current)
        chain.append(info)
        if info['path'] == root_path:
            break
        parent = current.parent
        if parent == current:
            raise ValueError('resource owned empty dir parent chain broken')
        current = parent
    chain.reverse()
    return chain


def _execute_effect(store, row, intent, stream):
    """最后重核 FI/空闭集/父链后真实 rmdir，再以 'x' 独占写 durable effect 原件。"""
    from .resource_retirement import check_readers
    from .resource_runtime_budget import guard_native_effect

    state = store.read()
    _hold_policy(state, row)
    check_readers(state, row)
    if not qualified_physical_release(row):
        raise ValueError('resource owned empty dir original process release drift')
    guard_native_effect(store, state)
    renewal_window(state, row)
    review.verify_stored_adoption(for_item(state, row), row, state)
    path = intent['path']
    if _fi(path) != intent['leaf_identity']:
        raise ValueError('resource owned empty dir live identity replaced before rmdir')
    if any(Path(path).iterdir()):
        raise ValueError('resource owned empty dir no longer an exact empty leaf')
    if _fi(Path(path).parent) != intent['parent_identity'] or _fi(intent['root_identity']['path']) != intent['root_identity']:
        raise ValueError('resource owned empty dir parent/root identity drift before rmdir')
    chain = intent.get('parent_chain')
    if chain is not None and _live_chain(intent['root_identity']['path'], path) != chain:
        raise ValueError('resource owned empty dir full parent chain drift before rmdir')
    os.rmdir(os.fspath(path))
    if Path(path).exists():
        raise ValueError('resource owned empty dir rmdir did not remove exact leaf')
    receipt = {'schema': EFFECT_SCHEMA, 'action': 'rmdir', 'cleanup_id': intent['cleanup_id'],
               'epoch': intent['epoch'], 'object_digest': intent['object_digest'],
               'policy_digest': intent['policy_digest'], 'request_digest': intent['request_digest'],
               'path': path, 'pre_identity': intent['leaf_identity'],
               'parent_identity': intent['parent_identity'], 'root_identity': intent['root_identity'],
               'rmdir_exit': 0, 'post_present': False}
    data = json.dumps(receipt, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    stream.write(data)
    stream.flush()
    os.fsync(stream.fileno())
    ref = {'path': str(Path(intent['effect_path']).resolve()),
           'sha256': hashlib.sha256(data).hexdigest()}
    return receipt, ref


def _reconcile(state, row, payload):
    """只消费此前 committed removing intent 与其 exact durable effect 原件。"""
    if 'evidence' not in payload:
        raise ValueError('resource owned empty dir absent/reclaimed is not effect proof')
    cleanup = row.get('cleanup_id')
    intent = row.get('removing_intent')
    if not isinstance(intent, dict) or cleanup is None or intent.get('cleanup_id') != cleanup:
        raise ValueError('resource owned empty dir exact committed removing intent required')
    if (intent.get('object_digest') != row['object_digest']
            or intent.get('epoch') != row['epoch'] or intent.get('policy_digest') != row['policy_digest']):
        raise ValueError('resource owned empty dir removing intent generation drift')
    if Path(intent['path']).exists():
        raise ValueError('resource owned empty dir path occupied; old outcome remains held')
    evidence = payload['evidence']
    receipt = _read_effect(intent, evidence)
    if receipt is None:
        raise ValueError('resource owned empty dir original effect missing or changed')
    row['result'] = {'schema': 'resource-result/1', 'cleanup_id': cleanup,
                     'object_digest': row['object_digest'], 'effect': receipt,
                     'effect_ref': evidence, 'reconciliation': evidence}
    row['result_digest'] = canonical_digest(row['result'])
    row.update(state='reclaimed', reason='physical empty leaf reconciled from original effect')
    return row


def _read_effect(intent, evidence):
    try:
        if canonical_absolute(evidence['path']) != canonical_absolute(intent['effect_path']):
            return None
        path = Path(intent['effect_path'])
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or intent.get('effect_identity')
                != {'device': info.st_dev, 'inode': info.st_ino}):
            return None
        raw = read_ref(evidence)
        receipt = json.loads(raw)
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if not isinstance(receipt, dict) or set(receipt) != _EFFECT_KEYS:
        return None
    digest = canonical_digest(receipt)
    if intent.get('effect_digest') is not None and intent['effect_digest'] != digest:
        return None
    reference = intent.get('effect_ref') or {}
    if reference and (reference.get('sha256') != hashlib.sha256(raw).hexdigest()):
        return None
    for key in ('cleanup_id', 'epoch', 'object_digest', 'policy_digest', 'request_digest',
                'path', 'pre_identity', 'parent_identity', 'root_identity'):
        expected = intent.get('leaf_identity') if key == 'pre_identity' else intent.get(key)
        if receipt.get(key) != expected:
            return None
    if receipt.get('schema') != EFFECT_SCHEMA or receipt.get('action') != 'rmdir' \
            or receipt.get('rmdir_exit') != 0 or receipt.get('post_present') is not False:
        return None
    return receipt


def necessary_result(old, new, request):
    """owned 已提交必要效果单一谓词，供预算在读取旧 Git 原件前按 kind 分派。

    只认旧已提交 removing intent 与其独占 durable effect 原件：复用 _read_effect
    核 FileRef 路径/FI/SHA/原 effect；old/new 同身份、cleanup、epoch（严格 int）与
    原 policy pin 关联。apply 以本次 request 摘要绑原 intent/effect；reconcile 以新
    key 但精准原具名 effectRef 同时匹配 payload 与 result，原 intent 仍固定原 apply
    摘要。canonical effect 与 result 一致且严格 int exit 0。绝不复执行 rmdir、绝不
    凭 absence 推断；缺/漂移原件返回 False，不冒充必要例外。
    """
    action = request.get('action')
    if action not in ('apply', 'reconcile'):
        return False
    cleanup, intent, result = old.get('cleanup_id'), old.get('removing_intent'), new.get('result')
    if (old.get('kind') != KIND or new.get('kind') != KIND
            or not isinstance(intent, dict) or not isinstance(result, dict)
            or cleanup is None or intent.get('cleanup_id') != cleanup
            or new.get('state') != 'reclaimed'):
        return False
    rid = request.get('resource_id')
    if not isinstance(rid, str) or any(item.get('resource_id') != rid for item in (old, new, intent)):
        return False
    if (new.get('cleanup_id') != cleanup
            or type(old.get('epoch')) is not int or type(new.get('epoch')) is not int
            or type(intent.get('epoch')) is not int or intent['epoch'] < 1
            or old.get('epoch') != new.get('epoch') or intent['epoch'] != old.get('epoch')
            or old.get('object_digest') != new.get('object_digest')
            or intent.get('object_digest') != old.get('object_digest')
            or old.get('policy_digest') != new.get('policy_digest')
            or intent.get('policy_digest') != old.get('policy_digest')):
        return False
    if (set(result) != (_RECONCILE_RESULT_KEYS if action == 'reconcile' else _RESULT_KEYS)
            or new.get('result_digest') != canonical_digest(result)):
        return False
    if (result.get('schema') != 'resource-result/1' or result.get('cleanup_id') != cleanup
            or result.get('object_digest') != old.get('object_digest')):
        return False
    evidence = result.get('effect_ref')
    if not isinstance(evidence, dict):
        return False
    if action == 'reconcile':
        if (evidence != (request.get('payload') or {}).get('evidence')
                or result.get('reconciliation') != evidence):
            return False
    elif intent.get('request_digest') != canonical_digest(request):
        return False
    receipt = _read_effect(intent, evidence)
    if receipt is None or result.get('effect') != receipt \
            or canonical_digest(receipt) != canonical_digest(result['effect']):
        return False
    return (type(receipt.get('rmdir_exit')) is int and receipt.get('rmdir_exit') == 0
            and receipt.get('post_present') is False)


def _hold(row, payload):
    reason = payload.get('reason')
    if not isinstance(reason, str) or not reason or len(reason) > 256:
        raise ValueError('resource owned empty dir bounded hold reason required')
    if row.get('state') == 'reclaimed':
        raise ValueError('resource owned empty dir physical identity cannot reopen')
    row.update(state='held', reason=reason, hold_reason=reason)
    return row


def _accept(state, row, proof):
    if row.get('state') != 'reclaimed' or not row.get('result_digest'):
        raise ValueError('resource owned empty dir nonauthor acceptance requires physical result')
    policy = for_item(state, row)
    if proof.get('actor_id') == policy['author_id']:
        raise ValueError('resource owned empty dir nonauthor acceptance required')
    review.gate(state, row, 'post')
    receipt = {'actor_id': proof['actor_id'], 'store_revision': state['revision'] + 1,
               'result_digest': row['result_digest']}
    row['latest_acceptance'] = receipt
    row.update(accepted=True, accepted_by=proof['actor_id'], reason='independently accepted')
    return row


def _fi(path):
    info = Path(path).lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError('resource owned empty dir target not a directory')
    return {'path': canonical_absolute(path), 'device': info.st_dev, 'inode': info.st_ino}


def _hold_policy(state, row):
    policy = for_item(state, row)['owned_empty_dirs']
    if policy['hold']['hold'] != 'clear':
        raise ValueError('resource owned empty dir hold policy blocks release')


def _idle(state):
    from .resource_reclaim import _idle as idle_guard
    idle_guard(state)
