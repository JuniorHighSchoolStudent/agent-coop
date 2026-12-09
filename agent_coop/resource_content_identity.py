"""显式/4完整文件与目录代际身份；不授权、不结清、不持久写状态。"""
import hashlib
import os
from pathlib import Path
import stat

from .paths import canonical_absolute


def enabled(p):
    return p.get('schema') == 'resource-reclaim-policy/4'



def file_identity(path):
    path = Path(canonical_absolute(path))
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError('content settlement requires exclusive regular files')
    return {'device': info.st_dev, 'inode': info.st_ino}



def changes(identity):
    return [(item[:2], item[3:]) for item in identity['status'].split('\0')
            if item and not item.startswith('!! ')]



def complete(p, target, identity):
    if not enabled(p):
        return
    entries = changes(identity)
    if any(Path(name).name == '.gitattributes' for _, name in entries):
        raise ValueError('content mutable attributes are unsupported')
    if any(status not in (' M', '??') for status, _ in entries):
        raise ValueError('content settlement supports only unstaged modified/untracked')
    for item in identity['files'] + identity['ignored_files']:
        item.update(file_identity(target / item['path']))
    untracked = []
    for status, name in entries:
        if status == '??':
            path = Path(canonical_absolute(target / name))
            if not path.is_relative_to(target):
                raise ValueError('untracked path escaped target')
            data = path.read_bytes()
            untracked.append({'path': name, 'size': len(data),
                'sha256': hashlib.sha256(data).hexdigest(), **file_identity(path)})
    identity['untracked_files'] = sorted(untracked, key=lambda item: item['path'])

    remaining = p['retirement']['max_files'] - sum(len(identity[key]) for key in ('files', 'ignored_files', 'untracked_files'))
    identity['directory_generations'] = _directories(target, remaining)


def directory_identity(path):
    path = Path(canonical_absolute(path))
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode) or not info.st_ino:
        raise ValueError('content directory identity unknown')
    return {'path': str(path), 'device': info.st_dev, 'inode': info.st_ino}



def directory_chain(path, stop=None):
    path = Path(canonical_absolute(path))
    result = []
    while True:
        result.append(directory_identity(path))
        if path == stop or path.parent == path:
            return result
        path = path.parent



def _directories(target, remaining):
    if remaining < 0:
        raise ValueError('content complete file/directory capacity exceeded')
    result = []
    for parent, names, unused in os.walk(target, followlinks=False, onerror=_unreadable):
        for name in sorted(names):
            if len(result) >= remaining:
                raise ValueError('content complete file/directory capacity exceeded')
            result.append(directory_identity(Path(parent) / name))
    return sorted(result, key=lambda item: item['path'])


def _unreadable(error):
    raise error
