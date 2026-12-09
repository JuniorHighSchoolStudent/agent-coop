"""同Store原链的可丢弃验证缓存；events/state仍是唯一权威。"""
import copy
import hashlib
import json
import threading

from .work_fact import dumps


def _cache(store):
    if not hasattr(store, '_history_cache'):
        store._history_cache = {'lock': threading.RLock(), 'prefix': [],
                                'state': None, 'keys': {}, 'identity': None}
    return store._history_cache


def _requests(state, keys):
    if 'resource_reclaim_policy' not in state.get('config', {}):
        return
    value = state.get('data', {}).get('resource_reclaims', {})
    for item in value.get('requests', {}).values():
        previous = keys.get(item['key'])
        if previous is not None:
            if previous != item:
                raise ValueError('resource historical idempotency conflict')
            # 仅原字符串合同省拷；未知扩展保留旧覆盖与隔离语义。
            if set(item) == {'key', 'digest'} and all(type(value) is str for value in item.values()):
                continue
        keys[item['key']] = copy.deepcopy(item)


def read(store, *, publication=False, key=None):
    """只读lookup不创建文件；只有publisher原锁内允许outbox补发。"""
    from .event_codec import decode_event
    cache = _cache(store)
    with cache['lock']:
        conn = store._connect() if publication else store._connect(create=False)
        try:
            conn.execute('BEGIN')
            row = conn.execute('SELECT snapshot FROM state WHERE id=1').fetchone()
            if row is None:
                return None
            state = json.loads(row['snapshot'])
            stat = store.db_path.stat()
            identity = (str(store.db_path.resolve()), stat.st_dev, stat.st_ino)
            raw = [(event['revision'], hashlib.sha256(event['snapshot'].encode('utf-8')).digest())
                   for event in conn.execute('SELECT revision,snapshot FROM events ORDER BY revision')]
            prefix = cache['prefix']
            reuse = (cache['identity'] == identity and len(raw) >= len(prefix)
                     and raw[:len(prefix)] == prefix)
            replayed = cache['state'] if reuse else None
            keys = dict(cache['keys']) if reuse else {}
            start = len(prefix) if reuse else 0
            events = conn.execute('SELECT revision,snapshot FROM events ORDER BY revision')
            for index, event in enumerate(events):
                if event['revision'] != index:
                    raise ValueError('event revision gap')
                if index >= start:
                    replayed = decode_event(event['revision'], event['snapshot'], replayed)
                    _requests(replayed, keys)
                _outbox(store, event, publication)
            if dumps(replayed) != dumps(state):
                raise ValueError('event chain tail does not match authoritative state')
            conn.execute('COMMIT')
            cache.update(identity=identity, prefix=raw, state=replayed, keys=keys)
            return copy.deepcopy(keys.get(key)) if key is not None else copy.deepcopy(state)
        except BaseException:
            cache.update(prefix=[], state=None, keys={}, identity=None)
            store._rollback(conn)
            raise
        finally:
            conn.close()


def _outbox(store, event, publication):
    path = store.outbox_dir / f'{event["revision"]:06d}.json'
    if path.exists() and path.read_bytes() != event['snapshot'].encode('utf-8'):
        raise RuntimeError(f'outbox event {event["revision"]} conflict')
    if publication:
        store.outbox_dir.mkdir(parents=True, exist_ok=True)
        store._write_outbox_event(event['revision'], event['snapshot'])
