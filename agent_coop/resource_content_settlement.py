"""已独审保全内容的准确逐文件结清；不负责授权、派发或业务接收。"""
import hashlib
import json
import os
import stat
from pathlib import Path

from .paths import canonical_absolute
from .resource_policy import read_ref
from .store import canonical_digest
from .resource_content_identity import (enabled, file_identity, changes,
    directory_identity as _directory, directory_chain as _chain)


def validate_options(p):
    value = p['retirement']
    if not isinstance(value, dict):
        raise ValueError('content settlement options invalid')
    if value.get('preserve_untracked') is not True or value.get('settle_archived_dirty') is not True:
        raise ValueError('content settlement exact opt-in required')
    roots = value.get('settlement_temp_roots')
    if not isinstance(roots, list) or not 1 <= len(roots) <= 2:
        raise ValueError('content finite temp roots required')
    paths = set()
    for item in roots:
        if not isinstance(item, dict) or set(item) != {'path', 'parent', 'authority_ref'}:
            raise ValueError('content temp root fields invalid')
        parent = item['parent']
        if (not isinstance(parent, dict) or set(parent) != {'path', 'device', 'inode'}
                or any(type(parent[k]) is not int or parent[k] < 1 for k in ('device', 'inode'))):
            raise ValueError('content temp parent identity invalid')
        root = Path(canonical_absolute(item['path']))
        if root.parent != Path(canonical_absolute(parent['path'])) or str(root) in paths:
            raise ValueError('content temp roots must have exact distinct parents')
        read_ref(item['authority_ref'])
        paths.add(str(root))


def disposition(p, row, document):
    if not enabled(p):
        raise ValueError('dirty content requires explicit new policy')
    value = json.loads(read_ref(document['content_disposition_ref']))
    keys = {'schema', 'resource_id', 'object_digest', 'owner_id', 'files', 'owner_intake_ref'}
    if (set(value) != keys or value['schema'] != 'resource-content-disposition/1'
            or any(value[k] != row[k] for k in ('resource_id', 'object_digest'))
            or value['owner_id'] != row['owner']):
        raise ValueError('content disposition identity/owner invalid')
    original = {f['path']: f for f in row['identity']['files'] + row['identity']['untracked_files']}
    expected = {name for _, name in changes(row['identity'])}
    if not isinstance(value['files'], list) or len(value['files']) != len(expected):
        raise ValueError('content disposition incomplete')
    seen = set()
    for entry in value['files']:
        _preserved(row, entry, original, expected, seen)
    if seen != expected:
        raise ValueError('content disposition paths incomplete')
    receipt = json.loads(read_ref(value['owner_intake_ref']))
    if receipt != {'schema': 'resource-content-owner-intake/1', 'resource_id': row['resource_id'],
            'object_digest': row['object_digest'], 'owner_id': row['owner'],
            'files_digest': canonical_digest(value['files']), 'accepted': True}:
        raise ValueError('actual content owner intake required')
    return value


def _preserved(row, entry, original, expected, seen):
    keys = {'path', 'sha256', 'size', 'disposition', 'preservation_ref'}
    name = entry.get('path') if isinstance(entry, dict) else None
    if (not isinstance(entry, dict) or set(entry) != keys or name not in expected or name in seen
            or entry['disposition'] not in ('absorbed', 'superseded', 'preserved')
            or any(entry[k] != original[name][k] for k in ('sha256', 'size'))):
        raise ValueError('content disposition exact file required')
    preserved = Path(canonical_absolute(entry['preservation_ref']['path']))
    if preserved.is_relative_to(Path(row['identity']['path'])):
        raise ValueError('content preserved bytes still depend on victim')
    data = read_ref(entry['preservation_ref'])
    if len(data) != entry['size'] or hashlib.sha256(data).hexdigest() != entry['sha256']:
        raise ValueError('content preserved original bytes mismatch')
    seen.add(name)


def _ref(path):
    return {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}



def _exclusive(path, value):
    canonical_absolute(path)
    from .resource_archive import _json_bytes
    with path.open('xb') as stream:
        stream.write(_json_bytes(value))
    return _ref(path)


def _temporary(p, row):
    target = _directory(row['identity']['path'])
    candidates = p['retirement']['settlement_temp_roots']
    for item in candidates:
        parent = _directory(item['parent']['path'])
        root = Path(canonical_absolute(item['path']))
        if parent != item['parent'] or root.parent != Path(parent['path']):
            raise ValueError('content temp parent identity drift')
        read_ref(item['authority_ref'])
        if (parent['device'] != target['device'] or (os.name == 'nt' and
                root.drive.casefold() != Path(target['path']).drive.casefold())):
            continue
        victim = Path(target['path'])
        if root == victim or root.is_relative_to(victim) or victim.is_relative_to(root):
            raise ValueError('content temp root overlaps victim')
        return _generation(p, row, root, item)
    raise ValueError('content temp root must be on the same volume outside target')


def _generation(p, row, root, item):
    marker = root / '.owner.json'
    if not root.exists():
        root.mkdir()
        owner = {'schema': 'resource-content-temp-owner/1',
            'controller_id': p['controller_id'], 'root': _directory(root),
            'authority_ref': item['authority_ref']}
        try:
            if root.is_relative_to(Path(canonical_absolute(p['archive_root']))):
                from .resource_archive import _budget_json
                _budget_json(p, {marker: [owner]})
        except ValueError:
            if _directory(root) == owner['root'] and not any(root.iterdir()):
                root.rmdir()
            raise
        _exclusive(marker, owner)
    canonical_absolute(marker)
    saved = json.loads(marker.read_bytes())
    expected = {'schema': 'resource-content-temp-owner/1', 'controller_id': p['controller_id'],
                'root': _directory(root), 'authority_ref': item['authority_ref']}
    if saved != expected:
        raise ValueError('content existing temp root ownership unknown')
    name = canonical_digest({k: row[k] for k in ('resource_id', 'object_digest', 'cleanup_id')})[:32]
    generation = root / name
    generation.mkdir()
    return _directory(generation)


def prepare(p, row):
    if not enabled(p) or not changes(row['identity']):
        return {}
    from .resource_retirement import basis
    from .resource_archive import verify
    from .resource_content_attributes import settlement_attributes, replacement_payloads
    basis(p, row)
    verify(p, row['archive'])
    attributes = settlement_attributes(row)
    payloads = replacement_payloads(p, row)
    if settlement_attributes(row) != attributes:
        raise ValueError('content attribute inputs drift during preparation')
    archive_root = Path(row['archive']['manifest']['path']).parent
    plan_path = archive_root / (canonical_digest(row['cleanup_id']) + '.settlement.json')
    if plan_path.exists():
        result = _ref(plan_path)
        _plan(row, result)
        return {'content_settlement': result}
    generation = _temporary(p, row)
    entries = _entries(p, row, Path(generation['path']), payloads)
    plan = {'schema': 'resource-content-settlement/1', 'resource_id': row['resource_id'],
        'object_digest': row['object_digest'], 'cleanup_id': row['cleanup_id'],
        'directory': _directory(row['identity']['path']), 'generation': generation,
        'directory_parents': _chain(Path(row['identity']['path']).parent),
        'temporary_parents': _chain(Path(generation['path']).parent), 'attribute_inputs': attributes, 'entries': entries}
    try:
        _budget_plan(p, row, plan, plan_path)
    except ValueError:
        _discard_empty(plan)
        raise
    _fill_empty(plan, payloads)
    return {'content_settlement': _exclusive(plan_path, plan)}


def _entries(p, row, generation, payloads):
    from .resource_content_attributes import require_raw_checkout
    all_files = row['identity']['files'] + row['identity']['untracked_files']
    originals = {item['path']: item for item in all_files}
    entries = []
    for index, (status, name) in enumerate(changes(row['identity'])):
        entry = {'path': name, 'status': status, 'original': originals[name]}
        parent = Path(row['identity']['path']) / name
        entry['parents'] = _chain(parent.parent, Path(row['identity']['path']))
        if status == ' M':
            require_raw_checkout(row, name)
            data = payloads[name]  # 原生clean证明过的原HEAD bytes，未做转码/smudge。
            temp = generation / str(index)
            with temp.open('xb'):
                pass
            os.chmod(temp, parent.stat().st_mode & 0o777)
            entry.update(temp=str(temp), replacement={'sha256': hashlib.sha256(data).hexdigest(),
                'size': len(data), **file_identity(temp)})
        entries.append(entry)
    return entries


def _plan(row, reference=None):
    value = json.loads(read_ref(reference or row['content_settlement']))
    if (value.get('schema') != 'resource-content-settlement/1'
            or any(value.get(k) != row[k] for k in ('resource_id', 'object_digest', 'cleanup_id'))
            or value['directory'] != _directory(row['identity']['path'])):
        raise ValueError('content settlement plan/generation drift')
    for item in value['directory_parents'] + value['temporary_parents']:
        if _directory(item['path']) != item:
            raise ValueError('content ancestor generation drift')
    return value


def _matches(path, entry):
    if not path.exists():
        return False
    data = path.read_bytes()
    return (file_identity(path) == {k: entry[k] for k in ('device', 'inode')}
            and len(data) == entry['size'] and hashlib.sha256(data).hexdigest() == entry['sha256'])


def execute(p, row):
    if not row.get('content_settlement'):
        return
    if row.get('content_settlement_started') is not True:
        raise ValueError('content durable settlement start required')
    plan = _plan(row)
    from .resource_retirement import basis
    from .resource_archive import verify
    basis(p, row)
    verify(p, row['archive'])
    _partial(p, row, plan)
    _budget_plan(p, row, plan, Path(row['content_settlement']['path']))
    generation = Path(plan['generation']['path'])
    if not generation.exists():
        _settled(p, row, plan)
        return _completion(row, plan)
    if _directory(generation) != plan['generation']:
        raise ValueError('content temp generation replaced')
    results = []
    for index, entry in enumerate(plan['entries']):
        target = Path(row['identity']['path']) / entry['path']
        if any(_directory(item['path']) != item for item in entry['parents']):
            raise ValueError('content target parent replaced')
        results.append(_effect(target, entry, index, row))
    _settled(p, row, plan)
    if list(generation.iterdir()):
        raise ValueError('content temp generation has unexpected entries')
    generation.rmdir()
    return _completion(row, plan)


def _effect(target, entry, index, row):
    result_path = Path(row['content_settlement']['path']).with_suffix('.result-' + str(index) + '.json')
    if _matches(target, entry['original']):
        if result_path.exists():
            raise ValueError('content original reappeared after recorded effect')
        if entry['status'] == ' M':
            temp = Path(entry['temp'])
            if not _matches(temp, entry['replacement']):
                raise ValueError('content exclusive replacement identity drift')
            os.replace(temp, target)
        else:
            target.unlink()
        result = {'kind': 'original_effect', 'path': entry['path'], 'original_effect_receipt_available': True}
    elif ((entry['status'] == ' M' and _matches(target, entry['replacement']))
            or (entry['status'] == '??' and not target.exists())):
        result = {'kind': 'reconciled_postcondition', 'path': entry['path'],
                  'original_effect_receipt_available': False, 'effect_actor': 'unknown'}
    else:
        raise ValueError('content target third identity/bytes; preserve replacement')
    result['intent_digest'] = canonical_digest(entry)
    if result_path.exists():
        saved = json.loads(result_path.read_bytes())
        if (saved.get('path') != entry['path'] or saved.get('intent_digest') != result['intent_digest']
                or saved.get('kind') not in ('original_effect', 'reconciled_postcondition')):
            raise ValueError('content effect receipt binding invalid')
        return saved
    _exclusive(result_path, result)
    return result


def _settled(p, row, plan):
    from .resource_git import inspect
    current = inspect(p, row['identity']['path'])
    expected = dict(row['identity'], untracked_files=[],
        status=''.join(x + '\0' for x in row['identity']['status'].split('\0') if x.startswith('!! ')))
    changed = {entry['path']: entry for entry in plan['entries'] if entry['status'] == ' M'}
    expected['files'] = [dict(item, **changed[item['path']]['replacement'])
                         if item['path'] in changed else item for item in expected['files']]
    if current != expected:
        raise ValueError('content settled complete identity mismatch')
    return current


def _completion(row, plan):
    paths = [Path(row['content_settlement']['path']).with_suffix('.result-' + str(i) + '.json')
             for i in range(len(plan['entries']))]
    if any(not path.is_file() for path in paths):
        raise ValueError('content completion receipts incomplete')
    value = {'schema': 'resource-content-completion/1', 'plan_ref': row['content_settlement'],
             'results': [_ref(path) for path in paths]}
    path = Path(row['content_settlement']['path']).with_suffix('.completed.json')
    if path.exists():
        if json.loads(path.read_bytes()) != value:
            raise ValueError('content completion receipt drift')
        return _ref(path)
    return _exclusive(path, value)


def launch(row):
    if row.get('content_settlement'):
        path = Path(row['content_settlement']['path']).with_suffix('.native-launch.json')
        _exclusive(path, {'schema': 'resource-content-native-launch/1',
            'plan_ref': row['content_settlement'], 'cleanup_id': row['cleanup_id'],
            'object_digest': row['object_digest']})


def resume_document(row, document):
    from .resource_git import execution_evidence
    expected = {'schema': 'resource-content-reconciliation/1', 'cleanup_id': row.get('cleanup_id'),
        'object_digest': row['object_digest'], 'settlement_ref': row.get('content_settlement')}
    if not row.get('content_settlement'):
        raise ValueError('content exact settlement plan required')
    launch_path = Path(row['content_settlement']['path']).with_suffix('.native-launch.json')
    if (document != expected or row['state'] != 'held'
            or row.get('content_settlement_started') is not True or execution_evidence(row).exists()
            or launch_path.exists()):
        raise ValueError('content resume requires exact pre-native interruption')
    _plan(row)


def prepare_remove(state, row, payload, proof):
    from .resource_reclaim import _ready
    from .resource_policy import for_item
    from . import resource_archive as archive, resource_git as native
    if (set(payload) != {'cleanup_id', 'delete_branch'} or type(payload['delete_branch']) is not bool
            or not isinstance(payload['cleanup_id'], str) or not payload['cleanup_id']):
        raise ValueError('resource cleanup identity required')
    if row['state'] != 'archived' or 'cleanup_id' in row:
        raise ValueError('resource removal already prepared or archive missing')
    _ready(state, row, proof)
    p = for_item(state, row)
    archive.verify(p, row['archive'])
    if payload['delete_branch']:
        native.branch_ready(p, row)
    native.receipt_paths_ready(dict(row, cleanup_id=payload['cleanup_id'],
                                   delete_branch=payload['delete_branch']))
    row.update(cleanup_id=payload['cleanup_id'], delete_branch=payload['delete_branch'],
               branch_state='pending' if payload['delete_branch'] else 'not_requested',
               epoch=row['epoch'] + 1, reason='removal prepared; same lease required')
    row.update(prepare(p, row))


def _partial(p, row, plan):
    from .resource_git import inspect
    from .resource_content_attributes import settlement_attributes, require_raw_checkout
    if settlement_attributes(row) != plan['attribute_inputs']:
        raise ValueError('content effective attribute inputs drift')
    for entry in plan['entries']:
        if any(_directory(item['path']) != item for item in entry['parents']):
            raise ValueError('content target ancestor generation drift')
    current, original = inspect(p, row['identity']['path']), row['identity']
    ignored = {'files', 'untracked_files', 'status'}
    if {k: v for k, v in current.items() if k not in ignored} != {
            k: v for k, v in original.items() if k not in ignored}:
        raise ValueError('content original directory/ignored identity drift')
    replacements = {item['path']: item for item in plan['entries'] if item['status'] == ' M'}
    for name in replacements:
        require_raw_checkout(row, name)
    previous = {item['path']: item for item in original['files']}
    if set(previous) != {item['path'] for item in current['files']}:
        raise ValueError('content tracked membership changed')
    for item in current['files']:
        old = previous[item['path']]
        new = dict(old, **replacements[item['path']]['replacement']) if item['path'] in replacements else old
        if item != old and item != new:
            raise ValueError('content tracked third identity/bytes')
    previous = {item['path']: item for item in original['untracked_files']}
    if any(item != previous.get(item['path']) for item in current['untracked_files']):
        raise ValueError('content untracked third identity or unexpected file')
    if any(item not in changes(original) for item in changes(current)):
        raise ValueError('content unexpected status')


def previous_bytes(p, row, old):
    if (not p or not enabled(p) or not row.get('content_settlement')
            or row.get('content_settlement_started') is not True):
        return read_ref(old)
    plan = _plan(row)
    _partial(p, row, plan)
    from .resource_archive import verify
    manifest = verify(p, row['archive'])
    source = canonical_absolute(old['path'])
    matches = [item for item in manifest['files'] if item['source'] == source]
    if len(matches) != 1 or matches[0]['sha256'] != old['sha256']:
        raise ValueError('content prior consumer ref not in exact original archive')
    item = matches[0]
    data = Path(item['target']).read_bytes()
    if len(data) != item['size'] or hashlib.sha256(data).hexdigest() != old['sha256']:
        raise ValueError('content prior archived consumer bytes drift')
    return data


def removed_path(row):
    try:
        Path(row['identity']['path']).lstat()
    except FileNotFoundError:
        return
    raise ValueError('resource original path replaced; preserve new object')


def finish_result(row):
    if not row.get('content_settlement'):
        return
    plan = json.loads(read_ref(row['content_settlement']))
    if (plan.get('schema') != 'resource-content-settlement/1'
            or any(plan.get(key) != row[key] for key in ('resource_id', 'object_digest', 'cleanup_id'))):
        raise ValueError('content original completion plan invalid')
    path = Path(row['content_settlement']['path']).with_suffix('.completed.json')
    if not path.is_file():
        raise ValueError('content original completion receipt missing; do not infer from absence')
    reference = _completion(row, plan)
    completed = json.loads(read_ref(reference))
    for entry, ref in zip(plan['entries'], completed['results']):
        effect = json.loads(read_ref(ref))
        if (effect.get('path') != entry['path'] or effect.get('intent_digest') != canonical_digest(entry)
                or effect.get('kind') not in ('original_effect', 'reconciled_postcondition')):
            raise ValueError('content original effect receipt identity invalid')
    row['content_settlement_result'] = reference
    row['result']['content_settlement'] = reference



def _budget_plan(p, row, plan, path):
    from .resource_archive import _budget_json, _json_bytes
    reference = {'path': str(path), 'sha256': hashlib.sha256(_json_bytes(plan)).hexdigest()}
    documents, results, growth = {path: [plan]}, [], {}
    archive_root = Path(canonical_absolute(p['archive_root']))
    for index, entry in enumerate(plan['entries']):
        result_path = path.with_suffix('.result-' + str(index) + '.json')
        base = {'path': entry['path'], 'intent_digest': canonical_digest(entry)}
        documents[result_path] = [dict(base, kind='original_effect', original_effect_receipt_available=True),
            dict(base, kind='reconciled_postcondition', original_effect_receipt_available=False, effect_actor='unknown')]
        # SHA256输出的64个ASCII hex字符等长；不是任意预留字节或未来inode估计。
        results.append({'path': str(result_path), 'sha256': '0' * 64})
    documents[path.with_suffix('.completed.json')] = [{'schema': 'resource-content-completion/1',
        'plan_ref': reference, 'results': results}]
    documents[path.with_suffix('.native-launch.json')] = [{'schema': 'resource-content-native-launch/1',
        'plan_ref': reference, 'cleanup_id': row['cleanup_id'], 'object_digest': row['object_digest']}]
    for entry in plan['entries']:
        temp = Path(entry['temp']) if entry['status'] == ' M' else None
        if temp is not None and temp.exists() and temp.is_relative_to(archive_root):
            growth[str(temp)] = entry['replacement']['size']
    _budget_json(p, documents, growth=growth)


def _empty_generation(plan):
    root = Path(plan['generation']['path'])
    entries = [(Path(item['temp']), item) for item in plan['entries'] if item['status'] == ' M']
    if _directory(root) != plan['generation'] or set(root.iterdir()) != {path for path, item in entries}:
        raise ValueError('content empty temp cleanup unknown; preserve generation')
    for path, entry in entries:
        identity = {key: entry['replacement'][key] for key in ('device', 'inode')}
        if file_identity(path) != identity or path.stat().st_size != 0:
            raise ValueError('content empty temp replaced or populated; preserve generation')
    return entries


def _discard_empty(plan):
    for path, entry in _empty_generation(plan):
        path.unlink()
    Path(plan['generation']['path']).rmdir()


def _fill_empty(plan, payloads):
    for path, entry in _empty_generation(plan):
        with path.open('r+b') as stream:
            info = os.fstat(stream.fileno())
            if (info.st_dev, info.st_ino, info.st_size) != (entry['replacement']['device'], entry['replacement']['inode'], 0):
                raise ValueError('content temporary handle identity drift')
            stream.write(payloads[entry['path']])
        if not _matches(path, entry['replacement']):
            raise ValueError('content temporary payload readback drift')
