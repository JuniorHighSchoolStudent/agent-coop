"""branch 退出闭集读者保护；只核 branch 具名 FileRef 的 path containment。

不扫描任意字符串/无限递归 JSON，不复制旧 _review_readers/_managed_readers
正文；旧 worktree 读者逻辑仍由 resource_retirement 负责。
"""
import json
from itertools import chain
from pathlib import Path

from .paths import canonical_absolute
from .resource_exit import ALLOCATION
from .resource_policy import read_ref
from .resource_review import BOOTSTRAP_REFS


def guard(state, row):
    """阻止其它 worktree 删除仍被活 branch 直接读取的具名 FileRef。"""
    root = Path(row['identity']['path'])
    row_refs = chain.from_iterable(_readers(current) for current in _branch_rows(state))
    for ref in chain(_policy_authorities(state), row_refs):
        if Path(canonical_absolute(ref['path'])).is_relative_to(root):
            raise ValueError('resource known immutable reader still requires original path')


def _document(ref):
    return json.loads(read_ref(ref))


def _branch_rows(state):
    for current in state['data']['resource_reclaims']['rows'].values():
        if current.get('kind') == 'branch':
            yield current


def _readers(row):
    from .resource_retirement import _review_readers
    yield from _review_readers(row.get('reviews', {}))
    if 'first_acceptance' not in row:
        yield from _initial_readers(row)
    yield from _terminal_readers(row)
    yield from _adoption_readers(row)
    yield from _manifest_readers(row)
    yield from _receipt_reader(row)
    yield from _release_readers(row)


def _policy_authorities(state):
    from .resource_policy import policy
    value = state['data']['resource_reclaims']
    policies = [policy(state)]
    policies.extend(entry['document']['policy'] for entry in value.get('policy_revisions', {}).values()
                    if entry.get('ever_accepted'))
    for item in policies:
        branch = item.get('branch_exit')
        if branch:
            yield branch['authority_ref']


def _initial_readers(row):
    allocation = row.get(ALLOCATION)
    if allocation is not None:
        yield allocation
        yield _document(allocation)['basis_ref']
    basis = row.get('retirement_basis')
    if basis is not None:
        yield basis


def _terminal_readers(row):
    recorded = row.get('branch_terminal')
    if not isinstance(recorded, dict):
        return
    ref = recorded['ref']
    yield ref
    terminal = _document(ref)
    if 'first_acceptance' not in row:
        yield terminal['authority_ref']
        yield _document(terminal['authority_ref'])['original_ref']
        if terminal['successor_ref'] is not None:
            yield terminal['successor_ref']
    scope_ref = terminal['consumer_scope_ref']
    yield scope_ref
    scope = _document(scope_ref)
    yield from scope['evidence_refs']
    for entry in scope['consumers']:
        yield entry['receipt_ref']


def _adoption_readers(row):
    adoption = row.get('archive_adoption')
    if not isinstance(adoption, dict):
        return
    ref = adoption['ref']
    yield ref
    document = _document(ref)
    yield document['original_ref']
    for cold_ref in document['cold_refs']:
        yield cold_ref
        cold = _document(cold_ref)
        yield cold['original_ref']
        yield cold['execution_ref']
        execution = _document(cold['execution_ref'])
        yield from (execution[key] for key in BOOTSTRAP_REFS)


def _manifest_readers(row):
    archive = row.get('archive')
    if not isinstance(archive, dict):
        return
    manifest_ref = archive.get('manifest')
    if manifest_ref is None:
        return
    yield manifest_ref
    manifest = _document(manifest_ref)
    yield manifest['bundle']
    for entry in manifest['files']:
        yield {'path': entry['target'], 'sha256': entry['sha256']}


def _receipt_reader(row):
    result = row.get('result')
    if not isinstance(result, dict):
        return
    branch = result.get('branch')
    if isinstance(branch, dict) and isinstance(branch.get('receipt_ref'), dict):
        yield branch['receipt_ref']


def _release_readers(row):
    if row['state'] in ('ready', 'archived') or (row['state'] == 'held' and 'cleanup_id' not in row):
        release = row.get('release')
        if release is not None:
            yield release
            yield _document(release)['terminal_ref']
