"""branch-only reflog 原字节/全 commit 根 bundle 归档与独立 cold 恢复验证。"""
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from .archive import _copy_verified
from .paths import canonical_absolute, write_json
from .resource_archive import _budget, _bundle, _fetch_bundle, _restore_identity
from .resource_policy import read_ref
from .store import canonical_digest
from . import resource_git as native
from . import resource_branch_native as branch_native

_HEX = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})')
_COLD_KEYS = frozenset(('schema subject_digest manifest_ref files_digest bundle '
                        'retained_refs bundle_roots reflog_sha256 restore_mapping_digest').split())
_COLD_RESULT_SCHEMA = 'resource-branch-cold-result/1'


def _signature(path):
    value = path.stat(follow_symlinks=False)
    return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns


def _reflog_source(identity):
    ref = identity.get('branch_reflog') if isinstance(identity, dict) else None
    if not isinstance(ref, dict):
        raise ValueError('branch reflog reference required')
    return Path(canonical_absolute(ref['path']))


def _branch_roots(identity, data):
    """从归档 reflog 原字节取 head 与每行 prev/new 非零 OID，严格排重排序。"""
    if not isinstance(identity, dict) or identity.get('kind') != 'branch':
        raise ValueError('branch identity required')
    head = identity.get('head')
    if not isinstance(head, str) or not _HEX.fullmatch(head):
        raise ValueError('branch identity head invalid')
    entries = branch_native.reflog_entries(data)
    roots = {head}
    for previous, current in entries:
        if set(previous) != {'0'}:
            roots.add(previous)
        if set(current) != {'0'}:
            roots.add(current)
    return sorted(roots)


def _verified_roots(p, identity, data):
    roots = _branch_roots(identity, data)
    for oid in roots:
        result = native.run(['git', '--git-dir', p['common_git_dir'], 'cat-file', '-t', oid])
        if type(result.get('exit_code')) is not int or result['exit_code'] != 0 or result.get('stdout', '').strip() != 'commit':
            raise ValueError('branch archive root is not a direct commit')
    return roots


def _head_ref(resource_id):
    return f'refs/agent-coop/retained/{resource_id}/head'


def _retained(p, resource_id, roots, head):
    head_ref = native.retain(p, resource_id, head)
    mapping = {head_ref: head}
    for index, oid in enumerate(roots):
        if oid == head:
            continue
        mapping[native.retain(p, resource_id, oid, f'history-{index}')] = oid
    return head_ref, mapping


def _bundle_readback(p, bundle, mapping):
    text = native.git(p, 'bundle', 'list-heads', str(bundle))['stdout']
    actual = {}
    for line in text.splitlines():
        oid, _, name = line.partition(' ')
        if name:
            actual[name.strip()] = oid.strip()
    if actual != mapping:
        raise ValueError('branch bundle advertised ref/OID mismatch')


def _copy_reflog(p, identity, archive_root):
    source = _reflog_source(identity)
    data = read_ref(identity['branch_reflog'])
    sha = hashlib.sha256(data).hexdigest()
    target = Path(canonical_absolute(archive_root / 'content' / sha))
    _budget(p, {str(target): len(data)})
    if target.exists():
        if target.read_bytes() != data:
            raise ValueError('branch reflog archive conflict')
    else:
        _copy_verified(source, target, len(data), sha, validation_mode='target_readback')
    return {'source': canonical_absolute(source), 'target': str(target),
            'size': len(data), 'sha256': sha}


def _archived_files(manifest):
    """逐 archived target 读真实原 bytes 并核 captured size/sha，按 canonical source 索引。"""
    seen = {}
    archived = {}
    for entry in manifest['files']:
        name = canonical_absolute(entry['target'])
        target = Path(name)
        if name not in seen:
            signature = _signature(target)
            data = target.read_bytes()
            if _signature(target) != signature:
                raise ValueError('branch archive readback generation drift')
            seen[name] = (signature, len(data), hashlib.sha256(data).hexdigest(), data)
        signature, size, digest, data = seen[name]
        if (_signature(target) != signature or size != entry['size']
                or digest != entry['sha256']):
            raise ValueError('branch archive readback drift')
        archived[canonical_absolute(entry['source'])] = (entry, data)
    return archived


def _archived_reflog(manifest, archived):
    """只从 archived target 原 bytes 取 reflog，不读已删除的 live 源。"""
    identity = manifest['identity']
    ref = identity.get('branch_reflog') if isinstance(identity, dict) else None
    source = canonical_absolute(_reflog_source(identity))
    found = archived.get(source)
    if found is None:
        raise ValueError('branch reflog archive entry missing')
    entry, data = found
    mapping = {canonical_absolute(key): value
               for key, value in manifest['restore_mapping'].items()}
    if (entry['sha256'] != ref.get('sha256') or mapping.get(source) != entry['target']):
        raise ValueError('branch reflog archive mapping/digest mismatch')
    return source, entry, data


def _existing(p, row, identity, manifest_path, roots):
    head_ref = _head_ref(row['resource_id'])
    archive = {'manifest': {'path': str(manifest_path),
                            'sha256': hashlib.sha256(manifest_path.read_bytes()).hexdigest()},
               'retained_ref': head_ref}
    manifest = verify_branch_archive(p, archive)
    if (manifest.get('object_digest') != row.get('object_digest')
            or canonical_digest(manifest.get('identity')) != canonical_digest(identity)
            or manifest.get('requirements') != p['archive_requirements']
            or manifest.get('authority_ref') != p['authority_ref']
            or manifest['retained_refs'].get(head_ref) != identity['head']
            or sorted(set(manifest['retained_refs'].values())) != roots):
        raise ValueError('existing branch archive subject mismatch')
    return archive


def branch_archive(p, row):
    native.validate_resource_id(row['resource_id'])
    identity = branch_native.branch_ready(p, row)
    if canonical_digest(identity) != row.get('object_digest'):
        raise ValueError('branch row object digest mismatch')
    roots = _verified_roots(p, identity, read_ref(identity['branch_reflog']))
    archive_root = Path(canonical_absolute(p['archive_root']))
    root = Path(canonical_absolute(archive_root / row['object_digest']))
    if root == archive_root or not root.is_relative_to(archive_root):
        raise ValueError('branch archive root escapes archive root')
    root.mkdir(parents=True, exist_ok=True)
    manifest_path = Path(canonical_absolute(root / 'manifest.json'))
    if manifest_path.exists():
        return _existing(p, row, identity, manifest_path, roots)
    entry = _copy_reflog(p, identity, archive_root)
    head_ref, mapping = _retained(p, row['resource_id'], roots, identity['head'])
    others = [name for name in sorted(mapping) if name != head_ref]
    bundle = _bundle(p, roots, head_ref, others, cache_refset=mapping)
    _bundle_readback(p, bundle, mapping)
    manifest = {'schema': 'resource-archive-branch/1', 'resource_id': row['resource_id'],
                'object_digest': row['object_digest'], 'identity': identity,
                'scope': 'local_only', 'requirements': p['archive_requirements'],
                'authority_ref': p['authority_ref'], 'files': [entry],
                'bundle': {'path': str(bundle),
                           'sha256': hashlib.sha256(bundle.read_bytes()).hexdigest()},
                'retained_refs': mapping,
                'restore_mapping': {entry['source']: entry['target']},
                'storage': {'logical_files': 1, 'logical_bytes': entry['size'],
                            'content_addressed': True, 'bundle_roots': roots}}
    size = len(json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf-8')) + 1
    _budget(p, {str(manifest_path): size})
    write_json(manifest_path, manifest)
    archive = {'manifest': {'path': str(manifest_path),
                            'sha256': hashlib.sha256(manifest_path.read_bytes()).hexdigest()},
               'retained_ref': head_ref}
    verify_branch_archive(p, archive)
    return archive


def verify_branch_archive(p, archive):
    """只读 archived target 原 bytes 与 retained/bundle 核对，源 branch/reflog 删除后仍成立。"""
    manifest = json.loads(read_ref(archive['manifest']))
    if (not isinstance(manifest, dict)
            or manifest.get('schema') != 'resource-archive-branch/1'
            or manifest.get('scope') != 'local_only'):
        raise ValueError('branch archive schema/scope unsupported')
    if canonical_digest(manifest.get('identity')) != manifest.get('object_digest'):
        raise ValueError('branch archive identity digest mismatch')
    archived = _archived_files(manifest)
    _source, _entry, data = _archived_reflog(manifest, archived)
    read_ref(manifest['bundle'])
    for name, oid in manifest['retained_refs'].items():
        if native.git(p, 'rev-parse', '--verify', name)['stdout'].strip() != oid:
            raise ValueError('branch retained ref drift')
    roots = _verified_roots(p, manifest['identity'], data)
    if (sorted(manifest['retained_refs'].values()) != roots
            or manifest['storage']['bundle_roots'] != roots):
        raise ValueError('branch retained/bundle roots incomplete')
    if manifest['retained_refs'].get(archive.get('retained_ref')) != manifest['identity']['head']:
        raise ValueError('branch retained head mapping mismatch')
    _bundle_readback(p, Path(manifest['bundle']['path']), manifest['retained_refs'])
    return manifest


def _cold_expected(archive, expected, manifest, archived):
    if (not isinstance(expected, dict) or set(expected) != _COLD_KEYS
            or expected.get('schema') != 'resource-branch-cold-expected/1'):
        raise ValueError('branch cold expected fields invalid')
    if (not isinstance(expected['subject_digest'], str)
            or not _HEX.fullmatch(expected['subject_digest'])):
        raise ValueError('branch cold expected subject digest invalid')
    _source, entry, data = _archived_reflog(manifest, archived)
    checks = (
        ('manifest_ref', expected['manifest_ref'] == archive['manifest']),
        ('files_digest', expected['files_digest'] == canonical_digest(manifest['files'])),
        ('bundle', expected['bundle'] == manifest['bundle']),
        ('retained_refs', expected['retained_refs'] == manifest['retained_refs']),
        ('bundle_roots', expected['bundle_roots'] == manifest['storage']['bundle_roots']),
        ('reflog_sha256', expected['reflog_sha256'] == entry['sha256']
                          == hashlib.sha256(data).hexdigest()),
        ('restore_mapping_digest', expected['restore_mapping_digest']
                                   == canonical_digest(manifest['restore_mapping'])),
    )
    for name, valid in checks:
        if valid is not True:
            raise ValueError('branch cold expected ' + name + ' mismatch')


def _cold_result(expected, fsck, roots, facts, owned, restore):
    """短 actual 原样带回已真实验证的 expected 字段与真实 native 事实；无任意 extra。"""
    return {'schema': _COLD_RESULT_SCHEMA, 'result': 'verified',
            'subject_digest': expected['subject_digest'],
            'manifest_ref': expected['manifest_ref'],
            'files_digest': expected['files_digest'],
            'bundle': expected['bundle'],
            'retained_refs': expected['retained_refs'],
            'bundle_roots': expected['bundle_roots'],
            'reflog_sha256': expected['reflog_sha256'],
            'restore_mapping_digest': expected['restore_mapping_digest'],
            'fsck_exit_code': fsck.returncode,
            'verified_roots': sorted(roots),
            'restored_refs': facts['restored_refs'],
            'owned_tmp': str(owned), 'restore': str(restore)}


def cold_verify(p, archive, expected, owned_tmp):
    """真实 fresh bare 全 ref fetch、全根 commit 与 strict fsck；只清自有 fixture。"""
    manifest = verify_branch_archive(p, archive)
    archived = _archived_files(manifest)
    _cold_expected(archive, expected, manifest, archived)
    _source, _entry, data = _archived_reflog(manifest, archived)
    roots = _verified_roots(p, manifest['identity'], data)
    owned = Path(canonical_absolute(owned_tmp))
    if not owned.is_dir() or owned.is_symlink():
        raise ValueError('branch cold owned directory required')
    parent = '\\\\?\\' + str(owned) if os.name == 'nt' else str(owned)
    temporary = tempfile.TemporaryDirectory(prefix='cold-', dir=parent, delete=False)
    original = None
    try:
        original = _restore_identity(owned, temporary)
        restore = original[0]
        native.run(['git', '-c', 'core.longpaths=true', 'init', '--bare', str(restore)])
        facts = _fetch_bundle(p, Path(manifest['bundle']['path']), roots, restore,
                              expected_refs=manifest['retained_refs'])
        fsck = subprocess.run(['git', '-c', 'core.longpaths=true', '--git-dir', str(restore),
                               'fsck', '--strict'], capture_output=True, timeout=120)
        if fsck.returncode != 0:
            raise ValueError('branch cold strict fsck failed: '
                             + fsck.stderr.decode('utf-8', 'replace'))
        return _cold_result(expected, fsck, roots, facts, owned, restore)
    finally:
        try:
            current = _restore_identity(owned, temporary)
        except (OSError, ValueError) as error:
            raise ValueError(
                f'branch cold fixture cleanup unknown; retained {temporary.name}') from error
        if original is None or current != original:
            raise ValueError(f'branch cold fixture cleanup unknown; retained {temporary.name}')
        temporary.cleanup()
