"""同一次 publish 的文件清单与读者选择。

范围：五个已发布文件的名字、manifest 核对、扣留后继 prompt、按 view 返回正文。
维护：纯函数；字节只由 Store.publish 写入。
状态：候选，未执行，未接收。来源：design §7.6 发布检查点与 publication_pending。
"""
import json
from pathlib import Path

from .dispatch_block import blocker_count
from .work_fact import projection_sha256

FILE_NAMES = {
    'snapshot': 'state.json',
    'current': 'state.current.json',
    'history': 'state.history.json',
    'recovery': 'state.recovery.json',
    'status': 'STATUS',
    'manifest': 'state.publication.json',
}
PUBLISHED_NAMES = frozenset((
    'state.json', 'state.current.json', 'state.history.json',
    'state.recovery.json', 'STATUS',
))


def withhold_prompt(current):
    blocks = list(current.get('dispatch_blocks') or [])
    if 'publication_pending' not in blocks:
        blocks.append('publication_pending')
    items = current.get('current_items') or []
    withheld = dict(current)
    withheld['publication'] = 'publication_pending'
    withheld['successor_prompt'] = None
    withheld['dispatch_blocks'] = blocks
    withheld['current_blocker_count'] = blocker_count(items, blocks)
    withheld['prompt_withheld'] = 'publication_pending'
    return withheld


def _manifest(text):
    if text is None:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    if not isinstance(value, dict):
        return None
    return value


def assess_texts(revision, manifest_text, file_texts):
    manifest = _manifest(manifest_text)
    if manifest is None or manifest.get('revision') != revision:
        return 'publication_pending'
    files = manifest.get('files')
    if not isinstance(files, dict):
        return 'publication_pending'
    listed = {}
    for entry in files.values():
        if not isinstance(entry, dict):
            return 'publication_pending'
        name = entry.get('path')
        if name not in PUBLISHED_NAMES:
            return 'publication_pending'
        listed[name] = entry.get('sha256')
    if set(listed) != set(PUBLISHED_NAMES):
        return 'publication_pending'
    for name, digest in listed.items():
        if name not in file_texts:
            return 'publication_pending'
        if projection_sha256(file_texts[name]) != digest:
            return 'publication_pending'
    return 'ok'


def read_published(root, revision):
    """同批原始 UTF-8 字节供摘要核对和正文解析，不归一换行。"""
    root = Path(root)
    try:
        manifest = (root / FILE_NAMES['manifest']).read_bytes().decode('utf-8')
        texts = {
            name: (root / name).read_bytes().decode('utf-8')
            for name in PUBLISHED_NAMES
        }
    except (OSError, UnicodeDecodeError):
        return 'publication_pending', {}
    return assess_texts(revision, manifest, texts), texts


def publication_of(root, revision):
    return read_published(root, revision)[0]


def response_for(state, view, publication, built, published):
    if view == 'snapshot':
        return state
    if publication != 'ok':
        if view in ('history', 'recovery'):
            return {
                'schema': 'agent-coop-publication-withheld/1',
                'revision': state['revision'],
                'publication': 'publication_pending',
                'items': [],
            }
        return withhold_prompt(built['current'])
    if view not in published:
        raise ValueError('unsupported view')
    return published[view]
