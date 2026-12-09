"""分层发布：一次 Store.publish 产出同 revision 的六文件组。

范围：锁内一致快照、outbox 重放、五层正文、manifest 与整组不回退。
维护：唯一写入入口仍是 Store.publish；本模块只被其薄转调。
状态：候选实现，等待独立审核与宿主验证。来源：C 合同与冻结测试。
"""
import json
import os
from contextlib import closing

from .current_view import build_projection
from .publication import FILE_NAMES
from .work_fact import dumps, projection_sha256

_PUBLISHED = ('snapshot', 'current', 'history', 'recovery', 'status')
_WRITE_ORDER = _PUBLISHED + ('manifest',)


def _json_revision(path):
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict):
        return None
    revision = value.get('revision')
    return revision if type(revision) is int else None


def _status_revision(path):
    try:
        line = path.read_text(encoding='utf-8').splitlines()[0]
    except (OSError, IndexError):
        return None
    prefix = 'revision: '
    if not line.startswith(prefix):
        return None
    try:
        return int(line[len(prefix):])
    except ValueError:
        return None


def _existing_revision(root):
    """磁盘现有六文件组的最大 revision；缺文件或损坏不影响判定。"""
    revisions = []
    for key in ('manifest', 'snapshot', 'current', 'history', 'recovery'):
        revision = _json_revision(root / FILE_NAMES[key])
        if revision is not None:
            revisions.append(revision)
    status = _status_revision(root / FILE_NAMES['status'])
    if status is not None:
        revisions.append(status)
    return max(revisions) if revisions else None


def _group_texts(state):
    built = build_projection(state)
    return {
        FILE_NAMES['snapshot']: dumps(state),
        FILE_NAMES['current']: dumps(built['current']),
        FILE_NAMES['history']: dumps(built['history']),
        FILE_NAMES['recovery']: dumps(built['recovery']),
        FILE_NAMES['status']: built['status_text'],
    }


def _manifest(revision, texts):
    files = {
        key: {
            'path': FILE_NAMES[key],
            'sha256': projection_sha256(texts[FILE_NAMES[key]]),
        }
        for key in _PUBLISHED
    }
    return {'revision': revision, 'files': files}


def _write_bytes(path, text):
    """按 UTF-8 原字节写投影，避免文本换行转换使摘要与字节不符。"""
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_bytes(text.encode('utf-8'))
    os.replace(tmp, path)


def _read_snapshot(store):
    """原publish锁内核全部raw/outbox；只对新suffix解码。"""
    from .verified_history import read
    return read(store, publication=True)


def publish_layered(store):
    """重放 outbox 后写六文件组；磁盘组更新时整组保持不回退。"""
    state = _read_snapshot(store)
    if state is None:
        return None
    root = store.root
    existing = _existing_revision(root)
    if existing is not None and existing > state['revision']:
        return state
    texts = _group_texts(state)
    texts[FILE_NAMES['manifest']] = dumps(
        _manifest(state['revision'], texts))
    for key in _WRITE_ORDER:
        _write_bytes(root / FILE_NAMES[key], texts[FILE_NAMES[key]])
    return state
