"""准确项目Git事实及合作排他租约；无force/clean/prune，非全OS锁。"""
import hashlib
import json
import os
import re
import subprocess
from contextlib import contextmanager
from pathlib import Path

from .paths import canonical_absolute, write_json
from .resource_policy import policy
from .store import canonical_digest, file_lock


def run(argv, *, stdin=None):
    proc = subprocess.run(argv, input=None if stdin is None else stdin.encode('utf-8'),
                          capture_output=True, timeout=120)
    result = {'argv': list(argv), 'exit_code': proc.returncode,
              'stdout': proc.stdout.decode('utf-8'), 'stderr': proc.stderr.decode('utf-8')}
    if stdin is not None:
        result['stdin'] = stdin
    if proc.returncode:
        raise ValueError('resource git failed: ' + str(result))
    return result


def git(p, *args, stdin=None):
    return run(['git', '--git-dir', p['common_git_dir'], *args], stdin=stdin)


def validate_resource_id(value):
    """统一小写单组件域；不与大小写敏感的幂等键混用。"""
    if (not isinstance(value, str) or not re.fullmatch(r'[a-z0-9_-][a-z0-9._-]{0,127}', value)
            or '..' in value or value.endswith(('.', '.lock'))
            or value.split('.')[0] in {'con', 'prn', 'aux', 'nul',
                *(f'com{i}' for i in range(1, 10)), *(f'lpt{i}' for i in range(1, 10))}):
        raise ValueError('resource_id must be a safe lowercase path/ref component')
    run(['git', 'check-ref-format', f'refs/agent-coop/retained/{value}/head'])


def creation_path(p, row):
    validate_resource_id(row['resource_id'])
    if not re.fullmatch('[0-9a-f]{64}', row['creation_id']):
        raise ValueError('resource creation identity invalid')
    root = Path(canonical_absolute(p['archive_root']))
    path = Path(canonical_absolute(root / '.executions' / 'create' /
                                  row['resource_id'] / (row['creation_id'] + '.json')))
    if not path.is_relative_to(root):
        raise ValueError('resource creation evidence escapes archive root')
    return path


def create(p, row):
    """调用方持lease且已提交pending；只捕获真实Git结果/当初对象，不自签接受。"""
    path = creation_path(p, row)
    if path.exists():
        raise ValueError('resource creation original exists; reconcile instead of re-add')
    result = git(p, 'worktree', 'add', '--detach', row['identity']['path'], row['identity']['head'])
    identity = inspect(p, row['identity']['path'])
    receipt = {'schema': 'resource-create-execution/1', 'creation_id': row['creation_id'],
               'resource_id': row['resource_id'], 'request_digest': row['creation_request_digest'],
               'config_digest': row['creation_config_digest'], 'intent_revision': row['creation_revision'],
               'policy_digest': canonical_digest(p), 'authority_ref': p['authority_ref'],
               'native': result, 'identity': identity}
    write_json(path, receipt)
    return receipt, {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def creation_proof(p, row, ref):
    from .resource_policy import read_ref
    capture = row.get('creation_capture')
    if not isinstance(capture, dict) or ref != capture.get('execution_ref'):
        raise ValueError('resource creation committed capture required; outcome remains unknown')
    raw = read_ref(ref)
    path = creation_path(p, row)
    if canonical_absolute(ref['path']) != canonical_absolute(path):
        raise ValueError('resource creation original location mismatch')
    receipt = json.loads(raw)
    expected = {'schema': 'resource-create-execution/1', 'creation_id': row['creation_id'],
                'resource_id': row['resource_id'], 'request_digest': row['creation_request_digest'],
                'config_digest': row['creation_config_digest'], 'intent_revision': row['creation_revision'],
                'policy_digest': canonical_digest(p), 'authority_ref': p['authority_ref']}
    if not isinstance(receipt, dict) or set(receipt) != set(expected) | {'native', 'identity'}:
        raise ValueError('resource creation original fields invalid')
    if any(receipt[key] != value for key, value in expected.items()):
        raise ValueError('resource creation original subject mismatch')
    if canonical_digest(receipt['identity']) != capture.get('identity_digest'):
        raise ValueError('resource creation captured identity mismatch')
    native = receipt['native']
    argv = ['git', '--git-dir', p['common_git_dir'], 'worktree', 'add', '--detach',
            row['identity']['path'], row['identity']['head']]
    if (not isinstance(native, dict) or native.get('argv') != argv or native.get('exit_code') != 0
            or type(native.get('exit_code')) is not int):
        raise ValueError('resource creation original successful execution required')
    identity = inspect(p, row['identity']['path'])
    if (canonical_digest(identity) != canonical_digest(receipt['identity'])
            or identity['head'] != row['identity']['head'] or identity['branch'] != 'HEAD'
            or identity['status'] or identity['locked']):
        raise ValueError('resource created object replaced/drifted; do not adopt')
    return receipt


def inventory(p):
    text = git(p, 'worktree', 'list', '--porcelain', '-z')['stdout']
    rows, row = [], {}
    for token in text.split('\0'):
        if not token:
            if row:
                rows.append(row)
                row = {}
            continue
        key, _, value = token.partition(' ')
        row[key] = value
    if row:
        rows.append(row)
    if not rows or any('worktree' not in row for row in rows):
        raise ValueError('resource inventory unknown')
    return {'total': len(rows), 'rows': rows,
            'digest': canonical_digest(rows), 'page_size': 16}


def allowed(p, path):
    target = Path(canonical_absolute(path))
    parents = [Path(canonical_absolute(item)) for item in p.get('allowed_parents', [p['allowed_parent']])]
    if not any(target != parent and target.is_relative_to(parent) for parent in parents):
        raise ValueError('resource outside authorized parent')
    if any(target == Path(canonical_absolute(item)) or target.is_relative_to(Path(canonical_absolute(item)))
           or Path(canonical_absolute(item)).is_relative_to(target)
           for item in p['protected_paths']):
        raise ValueError('resource protected path')
    for item in inventory(p)['rows']:
        other = Path(canonical_absolute(item['worktree']))
        if other == target or not (other.is_relative_to(target) or target.is_relative_to(other)):
            continue
        exact = {canonical_absolute(path) for path in p.get('nested_primary_paths', [])}
        if canonical_absolute(target) in exact and target.is_relative_to(other) and _primary(p, other):
            continue
        raise ValueError('resource nested worktree scope unsupported')
    return target


def _primary(p, path):
    directory = run(['git', '-C', str(path), 'rev-parse', '--absolute-git-dir'])['stdout'].strip()
    return canonical_absolute(directory) == canonical_absolute(p['common_git_dir'])


def _tracked(target):
    flags = run(['git', '-C', str(target), 'ls-files', '-v', '-z'])['stdout']
    if any(item and item[0] != 'H' for item in flags.split('\0')):
        raise ValueError('resource index hidden flags unsupported')
    output = run(['git', '-C', str(target), 'ls-files', '--stage', '-z'])['stdout']
    files = []
    for entry in output.split('\0'):
        if not entry:
            continue
        meta, name = entry.split('\t', 1)
        mode, oid, stage = meta.split()
        path = Path(canonical_absolute(target / name))
        if mode not in ('100644', '100755') or stage != '0' or not path.is_relative_to(target):
            raise ValueError('resource unsupported tracked object')
        data = path.read_bytes()
        files.append({'path': name, 'sha256': hashlib.sha256(data).hexdigest(),
                      'size': len(data), 'mode': mode, 'git_oid': oid})
    return sorted(files, key=lambda item: item['path'])


def inspect(p, path):
    target = allowed(p, path)
    stat = target.stat(follow_symlinks=False)
    if not stat.st_ino:
        raise ValueError('resource directory identity unknown')
    common = run(['git', '-C', str(target), 'rev-parse', '--git-common-dir'])['stdout'].strip()
    common = canonical_absolute(target / common)
    if common != canonical_absolute(p['common_git_dir']):
        raise ValueError('resource repository mismatch')
    git_dir = run(['git', '-C', str(target), 'rev-parse', '--absolute-git-dir'])['stdout'].strip()
    if canonical_absolute(git_dir) == common:
        raise ValueError('resource primary tree protected')
    head = run(['git', '-C', str(target), 'rev-parse', 'HEAD'])['stdout'].strip()
    branch = run(['git', '-C', str(target), 'rev-parse', '--symbolic-full-name', 'HEAD'])['stdout'].strip()
    status = run(['git', '-C', str(target), 'status', '--porcelain=v1', '-z',
                  '--untracked-files=all', '--ignored'])['stdout']
    registration = next((item for item in inventory(p)['rows']
                         if canonical_absolute(item['worktree']) == str(target.as_posix())), None)
    if registration is None:
        raise ValueError('resource registration missing')
    identity = {'path': canonical_absolute(target), 'device': stat.st_dev, 'inode': stat.st_ino,
                'git_dir': canonical_absolute(git_dir), 'head': head, 'branch': branch,
                'status': status, 'locked': 'locked' in registration, 'files': _tracked(target)}
    from .resource_retirement import ignored
    preserved = ignored(p, target)
    if preserved is not None:
        identity['ignored_files'] = preserved
        from .resource_content_identity import complete, enabled
        if enabled(p):
            run(['git', '-C', str(target), 'diff', '--cached', '--quiet', '--exit-code', 'HEAD', '--'])
        complete(p, target, identity)
        limits = p['retirement']
        files = identity['files'] + preserved + identity.get('untracked_files', [])
        if len(files) > limits['max_files'] or sum(item['size'] for item in files) > limits['max_bytes']:
            raise ValueError('resource complete content capacity exceeded')
    return identity


@contextmanager
def lease(store, resource_id='project', expected_epoch=None, *, allow_foreign=False):
    p = policy(store.read())
    if p is None:
        raise ValueError('explicit resource policy required')
    lock = Path(p['common_git_dir']) / 'agent-coop-resource.lock'
    with file_lock(lock, blocking=False):
        locator = Path(p['common_git_dir']) / 'agent-coop-resource-owner.json'
        expected = owner_identity(store, p)
        if locator.exists():
            if json.loads(locator.read_bytes()) != expected and not allow_foreign:
                raise ValueError('resource authority belongs to another Store/root')
        row = store.read().get('data', {}).get('resource_reclaims', {}).get('rows', {}).get(resource_id)
        if expected_epoch is not None and (row is None or row['epoch'] != expected_epoch):
            raise ValueError('resource fencing epoch drift')
        yield


def owner_identity(store, p):
    identity = store.root.stat()
    return {'schema': 'resource-owner-locator/1', 'root': canonical_absolute(store.root),
            'controller_id': p['controller_id'], 'device': identity.st_dev, 'inode': identity.st_ino}


def bind_owner(store, previous=None, *, dry_run=False):
    """调用者已在同lease内提交受信typed绑定；locator只定位权威，不存资源账。"""
    from .store import Store
    state = store.read()
    p = policy(state)
    locator = Path(p['common_git_dir']) / 'agent-coop-resource-owner.json'
    expected = owner_identity(store, p)
    if locator.exists():
        old = json.loads(locator.read_bytes())
        if old == expected:
            return
        if old != previous:
            raise ValueError('resource exact previous locator required for handover')
        prior = Store(old['root'])
        if owner_identity(prior, policy(prior.read())) != old:
            raise ValueError('resource prior authority identity drift')
        value = prior.read()
        from .resource_reclaim import _idle
        _idle(value)
        registry = value.get('data', {}).get('resource_reclaims', {})
        if (value['phase'] != 'complete' or registry.get('authority', {}).get('state') != 'retired'
                or any(not row['accepted'] for row in registry.get('rows', {}).values())
                or any(step['status'] != 'done' for step in value['steps'])):
            raise ValueError('resource prior authority not independently closed/retired')
    if not dry_run:
        write_json(locator, expected)


def cooperative_operation(store, resource_id, epoch, operation):
    with lease(store, resource_id, epoch):
        return operation()


def capacity(p, extra=0):
    view = inventory(p)
    if view['total'] + extra > p['max_worktrees']:
        raise ValueError('worktree_capacity; owner=' + p['controller_id'] + '; reclaim/recheck')
    return view


def same(p, row, *, registration_only=False):
    current = inspect(p, row['identity']['path'])
    from .resource_retirement import options, basis
    opted = options(p)
    if current['locked']:
        raise ValueError('resource identity/status drift')
    if canonical_digest(current) != row['object_digest']:
        from .resource_content_settlement import enabled, _partial, _plan
        if (not enabled(p) or not row.get('content_settlement')
                or row.get('content_settlement_started') is not True):
            raise ValueError('resource identity/status drift')
        _partial(p, row, _plan(row))
    clean = ''
    if opted:
        clean = run(['git', '-C', current['path'], 'status', '--porcelain=v1', '-z',
                     '--untracked-files=all'])['stdout']
        if clean:
            from .resource_content_settlement import enabled
            if not enabled(p):
                raise ValueError('resource tracked/untracked changes remain held')
            basis(p, row)
        if current['ignored_files']:
            basis(p, row)
    elif current['status']:
        raise ValueError('resource identity/status drift')
    result = subprocess.run(['git', '--git-dir', p['common_git_dir'], 'merge-base',
                             '--is-ancestor', current['head'], p['accepted_head']], capture_output=True)
    if result.returncode == 1 and opted and opted['allow_qualified_nonancestor']:
        # 正式行尚未入账，不能inline qualify；只延后完全clean的已知rc1。
        fully_clean = not clean and not current.get('ignored_files') and not current['status']
        if not (registration_only and fully_clean):
            basis(p, row)
    elif result.returncode != 0:
        raise ValueError('resource nonancestor or Git ancestry unknown; exact opt-in basis required')
    return current


def retain(p, resource_id, oid, suffix='head'):
    validate_resource_id(resource_id)
    ref = f'refs/agent-coop/retained/{resource_id}/{suffix}'
    check = subprocess.run(['git', '--git-dir', p['common_git_dir'], 'rev-parse', '--verify', ref],
                           capture_output=True, text=True)
    if check.returncode == 0:
        if check.stdout.strip() != oid:
            raise ValueError('resource retained ref conflict')
    else:
        git(p, 'update-ref', ref, oid, '0' * len(oid))
    return ref


def _receipt_path(row, suffix):
    parent = Path(canonical_absolute(Path(row['archive']['manifest']['path']).parent))
    return parent / (hashlib.sha256(row['cleanup_id'].encode('utf-8')).hexdigest() + suffix)


def execution_evidence(row):
    return _receipt_path(row, '.execution.json')


def receipt_paths_ready(row):
    paths = [execution_evidence(row)]
    if (row.get('kind') != 'branch' and row['delete_branch']
            and row['identity']['branch'] != 'HEAD'):
        paths.append(_receipt_path(row, '.branch-execution.json'))
    for path in paths:
        # Fixed Python mkstemp adds .<8 random>.tmp (13); reserve16 plus terminating NUL.
        if os.name == 'nt' and len(str(path).encode('utf-16-le')) // 2 + 17 > 260:
            raise ValueError('resource receipt atomic path unsupported; use an approved shorter archive root')
        canonical_absolute(path)


def remove(p, row):
    receipt_paths_ready(row)
    from .resource_content_settlement import execute, launch
    completion = execute(p, row)
    if completion is not None:
        row['content_settlement_result'] = completion
    launch(row)
    if not row.get('content_settlement'):
        same(p, row)
    result = git(p, 'worktree', 'remove', '--', row['identity']['path'])
    evidence = execution_evidence(row)
    if evidence.exists() and json.loads(evidence.read_bytes()) != result:
        raise ValueError('resource execution evidence conflict')
    write_json(evidence, result)
    if any(canonical_absolute(item['worktree']) == row['identity']['path']
           for item in inventory(p)['rows']):
        raise ValueError('resource removal registration remains')
    return result


def branch_ready(p, row):
    branch, head = row['identity']['branch'], row['identity']['head']
    if branch == 'HEAD':
        return
    if (branch in p['protected_refs'] or not branch.startswith('refs/heads/')
            or any(char in branch for char in '\n\r')):
        raise ValueError('resource protected branch')
    if any(item.get('branch') == branch
           and canonical_absolute(item['worktree']) != row['identity']['path']
           for item in inventory(p)['rows']):
        raise ValueError('resource branch has another consumer')
    if git(p, 'rev-parse', '--verify', branch)['stdout'].strip() != head:
        raise ValueError('resource branch ref drift')


def delete_branch(p, row):
    receipt_paths_ready(dict(row, delete_branch=True))
    branch_ready(p, row)
    branch, head = row['identity']['branch'], row['identity']['head']
    if branch == 'HEAD':
        return
    if any(item.get('branch') == branch for item in inventory(p)['rows']):
        raise ValueError('resource branch still checked out')
    ref = row['archive']['retained_ref']
    result = git(p, 'update-ref', '--stdin', stdin=(f'start\nverify {ref} {head}\n'
        f'delete {branch} {head}\nprepare\ncommit\n'))
    path = branch_evidence(row)
    if path.exists() and json.loads(path.read_bytes()) != result:
        raise ValueError('resource branch execution conflict')
    write_json(path, result)
    return result


def branch_evidence(row):
    return Path(canonical_absolute(_receipt_path(row, '.branch-execution.json')))


def finish_branch(p, row, *, existing_only=False):
    """仅续准确旧branch，不重复worktree remove；无原件的absent仍unknown。"""
    if not row['delete_branch'] or row['identity']['branch'] == 'HEAD':
        return {'status': 'not_requested'}
    evidence = branch_evidence(row)
    if evidence.exists():
        result = json.loads(evidence.read_bytes())
        branch, head = row['identity']['branch'], row['identity']['head']
        expected = (f'start\nverify {row["archive"]["retained_ref"]} {head}\n'
                    f'delete {branch} {head}\nprepare\ncommit\n')
        if (result.get('argv') != ['git', '--git-dir', p['common_git_dir'], 'update-ref', '--stdin']
                or result.get('stdin') != expected or result.get('exit_code') != 0):
            raise ValueError('resource branch original result mismatch')
        check = subprocess.run(['git', '--git-dir', p['common_git_dir'], 'show-ref', '--verify', '--quiet', branch],
                               capture_output=True)
        if check.returncode != 1:
            raise ValueError('resource branch replaced/unknown after previous cleanup')
        return result
    if existing_only:
        raise ValueError('resource original branch result missing; no new branch effect permitted')
    return delete_branch(p, row)


# 原生调用兼容入口；属性/转换准入的唯一维护入口在专用适配模块。
from .resource_content_attributes import (require_raw_checkout, settlement_attributes,
    replacement_sizes)
