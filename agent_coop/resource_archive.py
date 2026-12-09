"""工作树原字节/控制材料/bundle归档；原scratch归档权限不扩。"""
import hashlib
import json
import os
import stat
import re
import tempfile
from pathlib import Path

from .archive import _copy_verified
from .paths import canonical_absolute, write_json
from .resource_policy import read_ref
from .store import canonical_digest
from . import resource_git as native


def _entry(source, target):
    canonical_absolute(source)
    data = source.read_bytes()
    return {'source': canonical_absolute(source), 'target': str(target),
            'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


def _controls(p, row, root):
    identity = row['identity']
    git_dir = Path(identity['git_dir'])
    files = [(Path(identity['path']) / '.git', root / 'control' / 'dotgit')]
    for path in git_dir.rglob('*'):
        canonical_absolute(path)
        if path.name.endswith('.lock'):
            raise ValueError('resource Git control lock active')
        if path.is_file():
            files.append((path, root / 'control' / 'worktree' / path.relative_to(git_dir)))
    if identity['branch'].startswith('refs/heads/'):
        path = Path(p['common_git_dir']) / 'logs' / identity['branch']
        if path.exists():
            files.append((path, root / 'control' / 'branch-reflog'))
    return files


def _roots(row, entries):
    roots = {row['identity']['head']}
    for source, _ in entries:
        if 'logs' not in source.parts and source.name != 'branch-reflog':
            continue
        for line in source.read_text(encoding='utf-8').splitlines():
            for oid in line.split(' ')[:2]:
                if re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', oid) and set(oid) != {'0'}:
                    roots.add(oid)
    return roots


def _history(p, row, entries):
    roots = _roots(row, entries)
    refs = []
    for index, oid in enumerate(sorted(roots)):
        native.git(p, 'cat-file', '-e', oid + '^{commit}')
        refs.append(native.retain(p, row['resource_id'], oid, f'history-{index}'))
    return roots, refs


def _readback_signature(path):
    value = path.stat(follow_symlinks=False)
    return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns


def verify(p, archive):
    manifest = json.loads(read_ref(archive['manifest']))
    if manifest.get('schema') == 'resource-archive-branch/1':
        from .resource_branch_archive import verify_branch_archive
        return verify_branch_archive(p, archive)
    if manifest.get('schema') in ('resource-archive/2', 'resource-archive/3'):
        if canonical_digest(manifest.get('identity')) != manifest.get('object_digest'):
            raise ValueError('resource archived complete identity digest mismatch')
    seen = {}
    for entry in manifest['files']:
        name = canonical_absolute(entry['target'])
        target = Path(name)
        signature = _readback_signature(target)
        if name not in seen:
            data = target.read_bytes()
            if _readback_signature(target) != signature:
                raise ValueError('resource archive readback generation drift')
            seen[name] = len(data), hashlib.sha256(data).hexdigest(), signature
        size, digest, original = seen[name]
        if signature != original or size != entry['size'] or digest != entry['sha256']:
            raise ValueError('resource archive readback drift')
    read_ref(manifest['bundle'])
    for ref, oid in manifest['retained_refs'].items():
        if native.git(p, 'rev-parse', '--verify', ref)['stdout'].strip() != oid:
            raise ValueError('resource retained ref drift')
    return manifest


def _budget(p, additions, *, growth=None):
    root = Path(canonical_absolute(p['archive_root']))
    size = 0
    for path in root.rglob('*'):
        canonical_absolute(path)
        if path.is_file():
            size += path.stat().st_size
    for path in additions:
        canonical_absolute(path)
    size += sum(size for path, size in additions.items() if not Path(path).exists())
    for name, projected in (growth or {}).items():
        path = Path(canonical_absolute(name))
        size += max(0, projected - (path.stat().st_size if path.exists() else 0))
    if size > p['max_archive_bytes']:
        raise ValueError('resource project archive byte budget')


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True) + '\n').encode('utf-8')


def _budget_json(p, documents, *, growth=None):
    additions = {str(path): max(len(_json_bytes(value)) for value in variants)
                 for path, variants in documents.items()}
    _budget(p, additions, growth=growth)


def _bundle(p, roots, retained, refs, *, cache_refset=None):
    if cache_refset is None:
        key = canonical_digest(sorted(roots))
    else:
        if not isinstance(cache_refset, dict) or not cache_refset:
            raise ValueError('resource bundle refset cache key invalid')
        key = canonical_digest({'roots': sorted(roots),
                                'refset': [[name, cache_refset[name]]
                                           for name in sorted(cache_refset)]})
    target = Path(canonical_absolute(Path(p['archive_root']) / 'bundles' / (key + '.bundle')))
    if not target.exists():
        with tempfile.TemporaryDirectory(prefix='agent-coop-bundle-') as directory:
            generated = Path(directory) / 'history.bundle'
            # These are revisions, not caller-relative paths (including a long Windows cwd).
            native.git(p, 'bundle', 'create', str(generated), retained, *refs, '--')
            data = generated.read_bytes()
            _budget(p, {str(target): len(data)})
            _copy_verified(generated, target, len(data), hashlib.sha256(data).hexdigest(),
                           validation_mode='target_readback')
    return target


def _entries(p, row, root):
    target = Path(row['identity']['path'])
    pairs = [(target / item['path'], root / 'tree' / item['path'])
             for item in row['identity']['files'] + row['identity'].get('ignored_files', []) + row['identity'].get('untracked_files', [])]
    controls = _controls(p, row, root)
    entries = [_entry(source, destination) for source, destination in pairs + controls]
    for entry in entries:
        entry['target'] = canonical_absolute(Path(p['archive_root']) / 'content' / entry['sha256'])
    return controls, sorted(entries, key=lambda entry: entry['source'])


def _existing(p, row, manifest_path, controls, entries):
    archive = {'manifest': {'path': str(manifest_path),
               'sha256': hashlib.sha256(manifest_path.read_bytes()).hexdigest()},
               'retained_ref': f'refs/agent-coop/retained/{row["resource_id"]}/head'}
    manifest = verify(p, archive)
    roots = _roots(row, controls)
    refs = {archive['retained_ref']: row['identity']['head']}
    refs.update({f'refs/agent-coop/retained/{row["resource_id"]}/history-{index}': oid
                 for index, oid in enumerate(sorted(roots))})
    expected_bundle = canonical_absolute(Path(p['archive_root']) / 'bundles' /
                                         (canonical_digest(sorted(roots)) + '.bundle'))
    schema = ('resource-archive/3' if 'untracked_files' in row['identity'] else
              'resource-archive/2' if 'ignored_files' in row['identity'] else 'resource-archive/1')
    if (manifest.get('schema') != schema or manifest.get('scope') != 'local_only'
            or manifest.get('resource_id') != row['resource_id']
            or manifest.get('object_digest') != row['object_digest'] or manifest['files'] != entries
            or manifest.get('requirements') != p['archive_requirements']
            or manifest.get('authority_ref') != p['authority_ref']
            or manifest.get('restore_mapping') != {entry['source']: entry['target'] for entry in entries}
            or manifest['retained_refs'] != refs
            or canonical_absolute(manifest['bundle']['path']) != expected_bundle):
        raise ValueError('resource existing archive exact coverage/identity mismatch')
    _verify_bundle(p, manifest_path.parent, Path(expected_bundle), roots)
    return archive


def create(p, row):
    native.validate_resource_id(row['resource_id'])
    native.same(p, row)
    target = Path(row['identity']['path'])
    archive_root = Path(canonical_absolute(p['archive_root']))
    root = Path(canonical_absolute(archive_root / row['object_digest']))
    if (root == archive_root or not root.is_relative_to(archive_root)
            or root == target or root.is_relative_to(target)):
        raise ValueError('resource archive inside removed tree')
    root.mkdir(parents=True, exist_ok=True)
    manifest_path = Path(canonical_absolute(root / 'manifest.json'))
    controls, entries = _entries(p, row, root)
    if manifest_path.exists():
        return _existing(p, row, manifest_path, controls, entries)
    if sum(item['size'] for item in entries) > p['max_archive_bytes']:
        raise ValueError('resource archive byte budget')
    retained = native.retain(p, row['resource_id'], row['identity']['head'])
    roots, refs = _history(p, row, controls)
    bundle = _bundle(p, roots, retained, refs)
    if sum(item['size'] for item in entries) + bundle.stat().st_size > p['max_archive_bytes']:
        raise ValueError('resource archive byte budget')
    _budget(p, {entry['target']: entry['size'] for entry in entries})
    for entry in entries:
        source, destination = Path(entry['source']), Path(entry['target'])
        if destination.exists():
            if destination.read_bytes() != source.read_bytes():
                raise ValueError('resource partial archive conflict')
        else:
            _copy_verified(source, destination, entry['size'], entry['sha256'],
                           validation_mode='target_readback')
    _verify_bundle(p, root, bundle, roots)
    manifest = {'schema': 'resource-archive/1', 'resource_id': row['resource_id'],
                'object_digest': row['object_digest'], 'scope': 'local_only',
                'requirements': p['archive_requirements'], 'authority_ref': p['authority_ref'],
                'files': entries, 'bundle': {'path': str(bundle),
                    'sha256': hashlib.sha256(bundle.read_bytes()).hexdigest()},
                'retained_refs': {ref: native.git(p, 'rev-parse', ref)['stdout'].strip()
                                  for ref in [retained, *refs]},
                'restore_mapping': {entry['source']: entry['target'] for entry in entries}}
    manifest['storage'] = {'logical_files': len(entries),
                           'logical_bytes': sum(entry['size'] for entry in entries),
                           'content_addressed': True, 'bundle_roots': sorted(roots)}
    if 'ignored_files' in row['identity']:
        schema = 'resource-archive/3' if 'untracked_files' in row['identity'] else 'resource-archive/2'
        manifest.update(schema=schema, identity=row['identity'])
    _budget(p, {str(manifest_path): len(json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf-8')) + 1})
    write_json(manifest_path, manifest)
    archive = {'manifest': {'path': str(manifest_path),
               'sha256': hashlib.sha256(manifest_path.read_bytes()).hexdigest()},
               'retained_ref': retained}
    verify(p, archive)
    return archive


def _restore_identity(root, temporary):
    name = temporary.name
    if os.name == 'nt':
        prefix = '\\\\?\\'
        if not name.startswith(prefix):
            raise ValueError('resource internal restore name unknown')
        name = name[len(prefix):]
    restore = Path(canonical_absolute(name))
    if restore.parent != root or not restore.is_relative_to(root):
        raise ValueError('resource restore directory escaped')
    identity = restore.stat(follow_symlinks=False)
    if (not identity.st_ino or not stat.S_ISDIR(identity.st_mode)
            or getattr(identity, 'st_file_attributes', 0) & 0x400):
        raise ValueError('resource restore identity unknown')
    return restore, identity.st_dev, identity.st_ino


def _fetch_bundle(p, bundle, roots, restore, *, expected_refs=None):
    """真实完整 fetch 与根 commit 验证；可选精确广告 ref/OID 全映射读回。"""
    native.run(['git', '-c', 'core.longpaths=true', '--git-dir', str(restore), 'fetch', str(bundle),
                'refs/agent-coop/retained/*:refs/restored/*'])
    for oid in roots:
        native.run(['git', '-c', 'core.longpaths=true', '--git-dir', str(restore),
                    'cat-file', '-e', oid + '^{commit}'])
    if expected_refs is None:
        return {'roots': list(roots)}
    restored = {}
    for name, oid in sorted(expected_refs.items()):
        prefix = 'refs/agent-coop/retained/'
        if not name.startswith(prefix):
            raise ValueError('resource retained ref name unsupported')
        target = 'refs/restored/' + name[len(prefix):]
        actual = native.run(['git', '-c', 'core.longpaths=true', '--git-dir', str(restore),
                             'rev-parse', '--verify', target])['stdout'].strip()
        if actual != oid:
            raise ValueError('resource restored ref/OID mismatch')
        restored[name] = {'ref': target, 'oid': actual}
    advertised = {}
    for line in native.run(['git', '-c', 'core.longpaths=true', '--git-dir', str(restore),
                            'for-each-ref', '--format=%(refname) %(objectname)',
                            'refs/restored'])['stdout'].splitlines():
        name, _, oid = line.partition(' ')
        if name:
            advertised[name] = oid
    if advertised != {item['ref']: item['oid'] for item in restored.values()}:
        raise ValueError('resource restored ref set mismatch')
    return {'roots': list(roots), 'restored_refs': restored}


def _verify_bundle(p, root, bundle, roots):
    root = Path(canonical_absolute(root))
    archive_root = Path(canonical_absolute(p['archive_root']))
    if root == archive_root or not root.is_relative_to(archive_root):
        raise ValueError('resource restore root outside archive root')
    native.git(p, 'bundle', 'verify', str(bundle))
    parent = '\\\\?\\' + str(root) if os.name == 'nt' else str(root)
    temporary = tempfile.TemporaryDirectory(prefix='restore-', dir=parent, delete=False)
    original = None
    try:
        original = _restore_identity(root, temporary)
        restore = original[0]
        native.run(['git', '-c', 'core.longpaths=true', 'init', '--bare', str(restore)])
        _fetch_bundle(p, bundle, roots, restore)
    finally:
        try:
            current = _restore_identity(root, temporary)
        except (OSError, ValueError) as error:
            raise ValueError(f'resource restore cleanup unknown; retained {temporary.name}') from error
        if original is None or current != original:
            raise ValueError(f'resource restore cleanup unknown; retained {temporary.name}')
        temporary.cleanup()  # delete=False also prevents finalizer deleting an unknown replacement.
