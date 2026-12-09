"""branch-only 原生 direct-ref 身份、完整 reflog 保全与单事务删除 CAS。"""
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from . import resource_git as native
from .paths import canonical_absolute
from .store import canonical_digest

_HEX = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})')
_REFLOG = re.compile(
    r'([0-9a-f]{40}|[0-9a-f]{64}) ([0-9a-f]{40}|[0-9a-f]{64}) '
    r'.+ <[^<>\n]*> [0-9]+ [+-][0-9]{4}(?:\t.*)?')
_PREFIX = 'refs/heads/'


def _call(p, *args):
    return subprocess.run(['git', '--git-dir', p['common_git_dir'], *args],
                          capture_output=True, timeout=120)


def _common(p):
    value = p.get('common_git_dir')
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError('branch common Git directory required')
    canonical = canonical_absolute(value)
    check = subprocess.run(['git', '--git-dir', value, 'rev-parse', '--absolute-git-dir'],
                           capture_output=True, timeout=120)
    if check.returncode != 0:
        raise ValueError('branch common Git repository unknown')
    actual = check.stdout.decode('utf-8', 'replace').strip()
    if not actual or canonical_absolute(actual) != canonical:
        raise ValueError('branch common Git directory mismatch')
    return value


def _format(ref):
    check = subprocess.run(['git', 'check-ref-format', ref], capture_output=True, timeout=120)
    if check.returncode != 0:
        raise ValueError('branch ref format invalid')


def _direct(p, ref):
    check = _call(p, 'symbolic-ref', '-q', ref)
    if check.returncode == 0:
        raise ValueError('branch symbolic ref unsupported')
    if check.returncode != 1:
        raise ValueError('branch symbolic ref state unknown')


def _head(p, ref):
    check = _call(p, 'rev-parse', '--verify', ref)
    oid = check.stdout.decode('utf-8', 'replace').strip()
    if check.returncode != 0 or not _HEX.fullmatch(oid):
        raise ValueError('branch direct ref unknown')
    kind = _call(p, 'cat-file', '-t', oid)
    kind_text = kind.stdout.decode('utf-8', 'replace').strip()
    if kind.returncode != 0 or kind_text != 'commit':
        raise ValueError('branch head is not a commit')
    return oid


def _checked_out(p, ref):
    for item in native.inventory(p)['rows']:
        if item.get('branch') == ref:
            raise ValueError('branch has checked out consumer')


def reflog_entries(data):
    """严格解析完整 reflog 原字节；任何缺失/不可解析字节都阻断。"""
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError('branch reflog bytes required')
    try:
        text = bytes(data).decode('utf-8')
    except UnicodeDecodeError as error:
        raise ValueError('branch reflog encoding invalid') from error
    lines = text.splitlines()
    if not lines:
        raise ValueError('branch reflog empty')
    entries = []
    for line in lines:
        matched = _REFLOG.fullmatch(line)
        if matched is None:
            raise ValueError('branch reflog line invalid')
        entries.append((matched.group(1), matched.group(2)))
    return entries


def _reflog(p, ref, head):
    path = Path(p['common_git_dir']) / 'logs' / ref
    try:
        data = path.read_bytes()
    except OSError as error:
        raise ValueError('branch reflog unreadable') from error
    entries = reflog_entries(data)
    if entries[-1][1] != head:
        raise ValueError('branch reflog tip drift')
    return {'path': str(path.resolve()), 'sha256': hashlib.sha256(data).hexdigest()}


def branch_identity(p, ref):
    common = _common(p)
    if (not isinstance(ref, str) or not ref.startswith(_PREFIX)
            or any(char in ref for char in '\n\r\0')):
        raise ValueError('branch exact refs/heads name required')
    if ref in p.get('protected_refs', []):
        raise ValueError('branch ref protected')
    _format(ref)
    _direct(p, ref)
    head = _head(p, ref)
    _checked_out(p, ref)
    identity = {'kind': 'branch', 'common_git_dir': common, 'branch': ref, 'head': head,
                'branch_reflog': _reflog(p, ref, head)}
    return identity


def branch_ready(p, row):
    identity = row.get('identity') if isinstance(row, dict) else None
    if not isinstance(identity, dict) or identity.get('kind') != 'branch':
        raise ValueError('branch row identity required')
    fresh = branch_identity(p, identity['branch'])
    if canonical_digest(fresh) != canonical_digest(identity):
        raise ValueError('branch identity/reflog drift')
    return fresh


def _retained_values(p, manifest):
    if not isinstance(manifest, dict) or manifest.get('schema') != 'resource-archive-branch/1':
        raise ValueError('branch archive manifest required')
    refs = manifest.get('retained_refs')
    if not isinstance(refs, dict) or not refs:
        raise ValueError('branch retained refs required')
    values = {}
    for name, oid in refs.items():
        if (not isinstance(name, str) or not name.startswith('refs/agent-coop/retained/')
                or not isinstance(oid, str) or not _HEX.fullmatch(oid)):
            raise ValueError('branch retained ref invalid')
        check = _call(p, 'rev-parse', '--verify', name)
        if check.returncode != 0:
            raise ValueError('branch retained ref/OID drift')
        actual = check.stdout.decode('utf-8', 'replace').strip()
        if actual != oid:
            raise ValueError('branch retained ref/OID drift')
        values[name] = oid
    return values


def _transaction(row, manifest):
    identity = row['identity']
    lines = ['start']
    lines.extend(f'verify {name} {manifest["retained_refs"][name]}'
                 for name in sorted(manifest['retained_refs']))
    lines.append(f'delete {identity["branch"]} {identity["head"]}')
    lines.extend(('prepare', 'commit'))
    return '\n'.join(lines) + '\n'


def _exclusive(path, value):
    path = Path(canonical_absolute(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':')).encode('utf-8')
    try:
        handle = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as error:
        raise ValueError('branch execution original exists; reconcile instead') from error
    with os.fdopen(handle, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def delete_branch(p, row, manifest):
    """调用方持lease/guard；只一次事务verify全部retained再删精确旧ref。"""
    if not isinstance(row, dict) or row.get('kind') != 'branch':
        raise ValueError('branch native delete requires branch row')
    identity = branch_ready(p, row)
    values = _retained_values(p, manifest)
    if (canonical_digest(manifest.get('identity')) != canonical_digest(identity)
            or manifest.get('object_digest') != row.get('object_digest')):
        raise ValueError('branch archive subject mismatch')
    native.receipt_paths_ready(row)
    path = native.execution_evidence(row)
    if path.exists():
        raise ValueError('branch execution original exists; reconcile instead')
    argv = ['git', '--git-dir', p['common_git_dir'], 'update-ref', '--no-deref', '--stdin']
    text = _transaction(row, manifest)
    proc = subprocess.run(argv, input=text.encode('utf-8'), capture_output=True, timeout=120)
    receipt = {'argv': argv, 'stdin': text, 'exit_code': proc.returncode,
               'stdout': proc.stdout.decode('utf-8', 'replace'),
               'stderr': proc.stderr.decode('utf-8', 'replace')}
    _exclusive(path, receipt)
    if receipt['exit_code'] != 0:
        raise ValueError('branch delete transaction failed; recorded original')
    for name, oid in values.items():
        check = _call(p, 'rev-parse', '--verify', name)
        if check.returncode != 0:
            raise ValueError('branch retained ref lost')
        if check.stdout.decode('utf-8', 'replace').strip() != oid:
            raise ValueError('branch retained ref lost')
    if _call(p, 'show-ref', '--verify', '--quiet', identity['branch']).returncode != 1:
        raise ValueError('branch delete absence unknown')
    return receipt


def finish_branch(p, row, manifest, *, existing_only=True):
    """只读重放已有 CAS 原件；缺原件或效果未知不推成功，也不产生新效果。"""
    if not isinstance(row, dict) or row.get('kind') != 'branch':
        raise ValueError('branch native finish requires branch row')
    if existing_only is not True:
        raise ValueError('branch finish requires the existing original only')
    _retained_values(p, manifest)
    path = native.execution_evidence(row)
    if not path.exists():
        raise ValueError('branch original execution missing; outcome unknown')
    try:
        receipt = json.loads(path.read_bytes())
    except (OSError, ValueError) as error:
        raise ValueError('branch original execution unreadable') from error
    expected_argv = ['git', '--git-dir', p['common_git_dir'],
                     'update-ref', '--no-deref', '--stdin']
    if (not isinstance(receipt, dict)
            or set(receipt) != {'argv', 'stdin', 'exit_code', 'stdout', 'stderr'}
            or not isinstance(receipt.get('argv'), list)
            or not all(isinstance(part, str) for part in receipt['argv'])
            or receipt['argv'] != expected_argv
            or not isinstance(receipt.get('stdin'), str)
            or receipt['stdin'] != _transaction(row, manifest)
            or not isinstance(receipt.get('stdout'), str)
            or not isinstance(receipt.get('stderr'), str)
            or type(receipt.get('exit_code')) is not int
            or receipt.get('exit_code') != 0):
        raise ValueError('branch original receipt mismatch')
    if _call(p, 'show-ref', '--verify', '--quiet', row['identity']['branch']).returncode != 1:
        raise ValueError('branch absence unknown after original delete')
    return receipt
