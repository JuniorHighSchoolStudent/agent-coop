"""Git属性/clean转换的有界准入适配；不转码、不smudge、不写index/对象。"""
import hashlib
from pathlib import Path
import subprocess

from .paths import canonical_absolute


def require_raw_checkout(row, name):
    from .resource_git import run
    command = ['git', '-C', row['identity']['path'], 'check-attr']
    args = ['-z', 'filter', 'eol', 'working-tree-encoding', 'text', 'ident', '--', name]
    value = run(command + args)
    if any(run(command + variant + args)['stdout'] != value['stdout']
           for variant in (['--cached'], ['--source=HEAD'])):
        raise ValueError('content working/index/HEAD attributes disagree')
    fields = value['stdout'].split('\0')
    attributes = {fields[i + 1]: fields[i + 2] for i in range(0, len(fields) - 1, 3)}
    required = {'filter': 'unspecified', 'eol': 'lf', 'working-tree-encoding': 'unspecified'}
    if any(attributes.get(key) != value for key, value in required.items()):
        raise ValueError('content raw HEAD requires explicit LF, no custom filter or working-tree-encoding')



def settlement_attributes(row):
    from .resource_content_identity import directory_identity as _directory, directory_chain, file_identity, changes
    from .resource_git import run
    import subprocess
    root = Path(row['identity']['path'])
    config, paths = _attribute_config(root)
    for status, name in changes(row['identity']):
        if status != ' M':
            continue
        parent = (root / name).parent
        while parent.is_relative_to(root):
            paths.add(parent / '.gitattributes')
            if parent == root:
                break
            parent = parent.parent
    info = run(['git', '-C', str(root), 'rev-parse', '--git-path', 'info/attributes'])['stdout'].strip()
    paths.add(Path(canonical_absolute(root / info)))
    for variable in ('GIT_ATTR_GLOBAL', 'GIT_ATTR_SYSTEM'):
        paths.add(Path(run(['git', '-C', str(root), 'var', variable])['stdout'].strip()))
    result = []
    for path in sorted(paths):
        path = Path(canonical_absolute(path))
        if path.exists():
            result.append({'path': str(path), 'exists': True, **_ref(path), **file_identity(path),
                           'parents': directory_chain(path.parent)})
        else:
            parent = path.parent
            while not parent.exists():
                parent = parent.parent
            result.append({'path': str(path), 'exists': False, 'parent': _directory(parent)})
    return {'files': result, 'config': config}



def replacement_sizes(p, row):
    from .resource_content_identity import changes
    from .resource_git import run
    sizes, total = {}, 0
    for status, name in changes(row['identity']):
        if status != ' M':
            continue
        require_raw_checkout(row, name)
        size = int(run(['git', '-C', row['identity']['path'], 'cat-file', '-s',
                        row['identity']['head'] + ':' + name])['stdout'])
        total += size
        if size < 0 or total > p['retirement']['max_bytes']:
            raise ValueError('content aggregate HEAD replacement bytes exceed exact budget')
        sizes[name] = size
    return sizes



def _attribute_config(root):
    result, paths = [], set()
    for key in ('core.autocrlf', 'core.eol', 'core.attributesfile', 'core.safecrlf'):
        proc = subprocess.run(['git', '-C', str(root), 'config', '-z', '--show-origin', '--get', key], capture_output=True)
        if proc.returncode not in (0, 1):
            raise ValueError('content effective Git configuration unknown')
        if proc.returncode == 0:
            origin = proc.stdout.split(b'\0')[0].decode('utf-8')
            if origin.startswith('file:'):
                paths.add(Path(canonical_absolute(root / origin[5:])))
            elif origin != 'command line:':
                raise ValueError('content effective Git configuration origin unsupported')
        result.append({'key': key, 'exit_code': proc.returncode,
                       'sha256': hashlib.sha256(proc.stdout).hexdigest()})
    return result, paths



def replacement_payloads(p, row):
    sizes = replacement_sizes(p, row)  # 全部真实HEAD size累计过门后，才能捕获有界payload。
    indexed = {entry['path']: entry['git_oid'] for entry in row['identity']['files']}
    result = {}
    for name, size in sizes.items():
        data = subprocess.run(['git', '-C', row['identity']['path'], 'cat-file',
            'blob', row['identity']['head'] + ':' + name], capture_output=True, check=True).stdout
        if len(data) != size:
            raise ValueError('content immutable HEAD blob size drift')
        require_raw_checkout(row, name)
        clean = subprocess.run(['git', '-C', row['identity']['path'], 'hash-object',
            '--path=' + name, '--stdin'], input=data, capture_output=True)
        if clean.returncode or clean.stdout.decode('ascii').strip() != indexed[name]:
            raise ValueError('content raw HEAD is not a clean fixed point')
        result[name] = data
    return result



def _ref(path):
    return {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}

