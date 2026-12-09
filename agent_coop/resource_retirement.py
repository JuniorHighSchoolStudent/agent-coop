"""精确资源分类/保全退出依据与归档身份引用；不推断宿主无人占用。"""
import copy
import hashlib
import json
from itertools import chain
import stat
from pathlib import Path

from .paths import canonical_absolute
from .resource_policy import read_ref, for_action, for_item, released
from .store import canonical_digest

ACTIONS = frozenset(('classify_batch', 'qualify_retirement'))
KINDS = frozenset(('active_consumer', 'unique_changes', 'evidence_to_preserve',
                   'retirement_candidate', 'unknown'))
OPTIONS = frozenset(('schema preserve_ignored allow_qualified_nonancestor '
                      'compact_accepted_identity max_files max_bytes').split())


def options(p):
    return p.get('retirement') if p.get('schema') in ('resource-reclaim-policy/3', 'resource-reclaim-policy/4') else None


def validate(p):
    value = p.get('retirement')
    extra = {'preserve_untracked', 'settle_archived_dirty', 'settlement_temp_roots'} if p['schema'] == 'resource-reclaim-policy/4' else set()
    if extra:
        from .resource_content_settlement import validate_options
        validate_options(p)
    if (not isinstance(value, dict) or set(value) != OPTIONS | extra
            or value['schema'] != ('resource-retirement/2' if extra else 'resource-retirement/1')
            or any(type(value[key]) is not bool for key in
                   ('preserve_ignored', 'allow_qualified_nonancestor', 'compact_accepted_identity'))
            or value['compact_accepted_identity'] is not True
            or any(type(value[key]) is not int or value[key] < 1 for key in ('max_files', 'max_bytes'))
            or value['max_bytes'] > p['max_archive_bytes']):
        raise ValueError('resource retirement opt-in contract invalid')


def ignored(p, target):
    from .resource_git import run
    config = options(p)
    if not config:
        return None
    names = run(['git', '-C', str(target), 'ls-files', '--others', '--ignored',
                 '--exclude-standard', '-z'])['stdout'].split('\0')
    result, size = [], 0
    for name in sorted(item for item in names if item):
        path = Path(canonical_absolute(target / name))
        info = path.stat(follow_symlinks=False)
        size += info.st_size
        if (not path.is_relative_to(target) or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1 or len(result) >= config['max_files'] or size > config['max_bytes']):
            raise ValueError('resource ignored object unsupported/capacity exceeded')
        result.append({'path': name, 'size': info.st_size,
                       'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
    if result and not config['preserve_ignored']:
        raise ValueError('resource ignored preservation not enabled')
    return result


def qualify(state, p, row, ref, proof):
    from .resource_review import guard_identity_refinement
    from .resource_exit import COPY_MODE, terminal_reference
    if not options(p) or row['state'] != 'held' or not released(row, proof):
        raise ValueError('resource retirement requires opt-in and exact released held scope')
    guard_identity_refinement(state, row)
    check_readers(state, row)
    document = basis(p, row, ref)
    if proof.get('retirement_basis_digest') != canonical_digest(document):
        raise ValueError('resource retirement basis not authorized by trusted controller')
    copy_mode = row.get('exit_mode') == COPY_MODE
    terminal = None if copy_mode else terminal_reference(state, row)
    if terminal is not None:
        disposition = 'superseded' if terminal['disposition'] == 'superseded' else 'retired'
        if document['terminal_ref'] != terminal['ref'] or document['disposition'] != disposition:
            raise ValueError('resource retirement basis differs from exact work terminal')
        if disposition == 'superseded':
            original = json.loads(read_ref(terminal['ref']))
            if document['successor_ref'] != original['evidence_ref']:
                raise ValueError('resource retirement successor differs from exact work terminal')
    if copy_mode:
        _qualify_copy(state, row, document, proof)
    row.update(retirement_basis=ref, adoption_digest=canonical_digest(document))
    if copy_mode:
        from .resource_git import same
        same(p, row)
        check_readers(state, row)


def _qualify_copy(state, row, basis, proof):
    from .dispatch_block import writer_verdict
    prior = state['data']['resource_reclaims']['rows'].get(row['resource_id'])
    if (prior is None or prior['object_digest'] != row['object_digest']
            or basis['schema'] != 'resource-retirement-basis/2' or writer_verdict(state) != 'unbound'):
        raise ValueError('resource copy terminal requires complete current-copy scope and no current writer')
    fields = ('resource_id', 'work_ref', 'owner', 'participants', 'epoch', 'policy_digest', 'object_digest')
    current = {key: row[key] for key in fields}
    ref = basis['terminal_ref']
    try:
        terminal = json.loads(read_ref(ref))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError('resource exact copy terminal original invalid') from exc
    owner_intake = json.loads(read_ref(basis['content_disposition_ref']))['owner_intake_ref']
    expected = {'schema': 'resource-copy-terminal/1', **current, 'disposition': basis['disposition'],
                'successor_ref': basis['successor_ref'], 'owner_intake_ref': owner_intake}
    if (not isinstance(terminal, dict) or set(terminal) != set(expected) | {'source_work_ref', 'authority_ref'}
            or canonical_digest({key: terminal[key] for key in expected}) != canonical_digest(expected)
            or not isinstance(terminal['source_work_ref'], str) or not terminal['source_work_ref']
            or terminal['source_work_ref'] == row['work_ref']
            or proof.get('copy_terminal_digest') != canonical_digest(terminal)):
        raise ValueError('resource exact copy terminal generation/owner unproven')
    _copy_authority(terminal, basis, current, proof)
    recorded = {'ref': ref, 'digest': canonical_digest(terminal), 'disposition': terminal['disposition']}
    if row.get('copy_terminal', recorded) != recorded:
        raise ValueError('resource copy terminal already bound to another original')
    row['copy_terminal'] = recorded


def _copy_authority(terminal, basis, current, proof):
    authority = json.loads(read_ref(terminal['authority_ref']))
    expected = {'schema': 'resource-copy-authority/1', **current,
                'source_work_ref': terminal['source_work_ref'], 'actor_id': proof['actor_id'],
                'accepted': True, 'current_writer': 'unbound',
                'consumers_digest': canonical_digest(basis['consumers'])}
    if (not isinstance(authority, dict) or set(authority) != set(expected) | {'original_ref'}
            or canonical_digest(expected) != canonical_digest(
                {key: value for key, value in authority.items() if key != 'original_ref'})
            or not read_ref(authority['original_ref'])):
        raise ValueError('resource copy terminal current-copy authority unproven')


def basis(p, row, ref=None):
    document = json.loads(read_ref(ref or row.get('retirement_basis')))
    keys = {'schema', 'resource_id', 'object_digest', 'work_ref', 'disposition',
            'terminal_ref', 'successor_ref', 'consumer_scope_complete', 'consumers'}
    extended = isinstance(document, dict) and document.get('schema') == 'resource-retirement-basis/2'
    if extended:
        keys.add('content_disposition_ref')
    if (not isinstance(document, dict) or set(document) != keys
            or document['schema'] not in ('resource-retirement-basis/1', 'resource-retirement-basis/2')
            or any(document[key] != row[key] for key in ('resource_id', 'object_digest', 'work_ref'))
            or document['disposition'] not in ('retired', 'superseded')
            or document['consumer_scope_complete'] is not True
            or not isinstance(document['consumers'], list) or len(document['consumers']) > 64):
        raise ValueError('resource retirement exact terminal/consumer basis invalid')
    if not read_ref(document['terminal_ref']):
        raise ValueError('resource retirement terminal evidence empty')
    if document['disposition'] == 'superseded':
        if not read_ref(document['successor_ref']):
            raise ValueError('resource retirement successor evidence empty')
    elif document['successor_ref'] is not None:
        raise ValueError('resource retired basis has unexpected successor')
    if extended:
        from .resource_content_settlement import disposition
        disposition(p, row, document)
    elif row['identity'].get('untracked_files') or any(
            token and not token.startswith('!! ') for token in row['identity']['status'].split('\0')):
        raise ValueError('dirty retirement requires exact content disposition')
    actors = set()
    for consumer in document['consumers']:
        _consumer(row, consumer, actors, p)
    return document


def _consumer(row, item, actors, p=None):
    if (not isinstance(item, dict) or set(item) !=
            {'consumer_id', 'previous_ref', 'replacement_ref', 'receipt_ref'}
            or not isinstance(item['consumer_id'], str) or not item['consumer_id']
            or item['consumer_id'] in actors):
        raise ValueError('resource reader handoff identity invalid')
    actors.add(item['consumer_id'])
    old, new = item['previous_ref'], item['replacement_ref']
    root = Path(row['identity']['path'])
    if (not Path(canonical_absolute(old['path'])).is_relative_to(root)
            or Path(canonical_absolute(new['path'])).is_relative_to(root)
            or old['sha256'] != new['sha256']):
        raise ValueError('resource live reader not migrated to immutable preserved bytes')
    from .resource_content_settlement import previous_bytes
    if previous_bytes(p, row, old) != read_ref(new):
        raise ValueError('resource live reader bytes do not match preserved original')
    expected = {'schema': 'resource-reader-handoff/1', 'consumer_id': item['consumer_id'],
                'previous_ref': old, 'replacement_ref': new,
                'readback_sha256': new['sha256'], 'accepted': True}
    if canonical_digest(json.loads(read_ref(item['receipt_ref']))) != canonical_digest(expected):
        raise ValueError('resource actual reader handoff receipt invalid')


def perform(store, state, request, proof):
    from .resource_control import commit
    from .resource_evolution import guard_optional
    def extension(current, value):
        p = for_action(current, request['resource_id'], request['action'], request['payload'])
        if not options(p):
            raise ValueError('resource retirement explicit accepted opt-in required')
        pin = (value['rows'].get(request['resource_id']) or {}).get('policy_digest')
        guard_optional(current, pin if request['action'] == 'qualify_retirement' else value['active_policy_digest'])
        if request['action'] == 'classify_batch':
            return _classify(current, value, request['payload'], p)
        row = value['rows'].get(request['resource_id'])
        if row is None or set(request['payload']) != {'evidence_ref'}:
            raise ValueError('resource retirement qualification fields invalid')
        if row.get('kind') == 'branch':
            from .resource_branch import qualify as qualify_branch
            qualify_branch(current, for_item(current, row), row, proof, request['payload']['evidence_ref'])
            return {'decision': 'qualified_held; fresh release/pre required'}
        qualify(current, for_item(current, row), row, request['payload']['evidence_ref'], proof)
        return {'decision': 'qualified_held; fresh release/pre required'}
    return commit(store, request, extension=extension)


def check_readers(state, row):
    """只核本产品仍直接读取的具名引用，不扫描任意字符串/历史原件。"""
    from .resource_policy import optional_renewal
    if row.get('kind') == 'branch':
        return
    from .resource_branch_readers import guard
    guard(state, row)
    if not options(for_item(state, row)) and optional_renewal(state, row) is None:
        return
    root = Path(row['identity']['path'])
    for ref in chain(_managed_readers(row), _known_readers(state, row['resource_id'])):
        if Path(canonical_absolute(ref['path'])).is_relative_to(root):
            raise ValueError('resource known immutable reader still requires original path')
    for path in _content_control_paths(state, row['resource_id']):
        if Path(canonical_absolute(path)).is_relative_to(root):
            raise ValueError('resource live control dependency still requires original path')


def _known_readers(state, victim_id):
    from .resource_policy import policy
    value = state['data']['resource_reclaims']
    entries = list(value.get('policy_revisions', {}).values())
    policies = [policy(state), *(entry['document']['policy'] for entry in entries if entry.get('ever_accepted'))]
    for p in policies:
        yield from p['source_refs']
        yield p['authority_ref']
        yield p['controller_binding']
        if p.get('managed_exit'):
            yield p['managed_exit']['authority_ref']
        if p.get('runtime_budget'):
            yield from (p['runtime_budget'][key] for key in ('checkpoint_ref', 'scope_ref', 'authority_ref'))
    for p in _live_content_policies(state):
        yield from (item['authority_ref'] for item in p['retirement']['settlement_temp_roots'])
    for current, plan in _content_plans(state, victim_id):
        yield current['content_settlement']
        for item in plan['attribute_inputs']['files']:
            if item['exists']:
                yield {'path': item['path'], 'sha256': item['sha256']}
    runtime = state['config'].get('runtime_policy', {})
    yield from runtime.get('inputs', [])
    yield from runtime.get('handlers', {}).values()
    for entry in entries:
        yield entry['document_ref']  # 首次接收与晚反对关闭后的重收均核原JSON。
        if entry.get('ever_accepted'):
            yield entry['document']['scope_ref']
        yield from _review_readers(entry.get('reviews', {}))
    for current in value['rows'].values():
        yield from _review_readers(current.get('reviews', {}))
        if current['resource_id'] != victim_id:
            yield from _managed_readers(current)
            yield from _lifecycle_readers(current)
    yield from _renewal_named_refs(state, victim_id)


def _managed_readers(row):
    from .resource_exit import ALLOCATION
    if row.get('kind') == 'branch' or ALLOCATION not in row or row['accepted']:
        return
    ref = row[ALLOCATION]
    yield ref
    yield json.loads(read_ref(ref))['basis_ref']
    if row.get('work_terminal'):
        ref = row['work_terminal']['ref']
        yield ref
        yield json.loads(read_ref(ref))['evidence_ref']
    if row.get('copy_terminal'):
        ref = row['copy_terminal']['ref']
        yield ref
        terminal = json.loads(read_ref(ref))
        yield terminal['owner_intake_ref']
        yield terminal['authority_ref']
        yield json.loads(read_ref(terminal['authority_ref']))['original_ref']
    if row.get('archive_adoption'):
        ref = row['archive_adoption']['ref']
        yield ref
        adoption = json.loads(read_ref(ref))
        yield adoption['original_ref']
        for ref in adoption['cold_refs']:
            yield ref
            cold = json.loads(read_ref(ref))
            yield cold['original_ref']
            yield cold['execution_ref']
            execution = json.loads(read_ref(cold['execution_ref']))
            yield execution['launch_ref']
            yield execution['exit_ref']
            yield from execution.get('managed_output', {}).values()
            yield from _bootstrap_readers(execution)


def _renewal_named_refs(state, victim_id):
    from .resource_policy import optional_renewal
    row = state['data']['resource_reclaims']['rows'].get(victim_id)
    bundle = optional_renewal(state, row) if isinstance(row, dict) else None
    if bundle is None:
        return
    qualification = json.loads(read_ref(bundle['renewal']['qualification_ref']))
    yield bundle['renewal']['qualification_ref']
    yield qualification['root_adoption_ref']
    yield from qualification['cold_original_refs']
    item = next(item for item in qualification['objects'] if item['resource_id'] == victim_id)
    yield item['manifest_ref']
    yield json.loads(read_ref(item['manifest_ref']))['bundle']


def _lifecycle_readers(row):
    """仅其它尚在物理前的活依赖；self/removing/reclaimed不永久hold旧票。"""
    if row.get('kind') == 'branch':
        return
    if row['state'] in ('ready', 'archived') and row.get('release'):
        yield row['release']
        yield json.loads(read_ref(row['release']))['terminal_ref']
    if row['state'] in ('held', 'ready', 'archived') and row.get('retirement_basis'):
        ref = row['retirement_basis']
        yield ref
        document = json.loads(read_ref(ref))
        yield document['terminal_ref']
        if document['successor_ref'] is not None:
            yield document['successor_ref']
        if document.get('schema') == 'resource-retirement-basis/2':
            ref = document['content_disposition_ref']
            yield ref
            content = json.loads(read_ref(ref))
            yield content['owner_intake_ref']
            yield from (item['preservation_ref'] for item in content['files'])
        for consumer in document['consumers']:
            for key in ('previous_ref', 'replacement_ref', 'receipt_ref'):
                yield consumer[key]


def _review_readers(reviews):
    for ref in reviews.values():
        yield ref
        document = json.loads(read_ref(ref))
        if not isinstance(document, dict) or 'original' not in document:
            raise ValueError('resource known reader opinion invalid')
        yield document['original']
        yield from _bootstrap_readers(document)


def _bootstrap_readers(document):
    from .resource_review import BOOTSTRAP_REFS
    ref = document.get('bootstrap_ref')
    if ref is not None:
        yield ref
        original = json.loads(read_ref(ref))
        yield from (original[key] for key in BOOTSTRAP_REFS)


def _classify(state, value, payload, p):
    from .resource_observation import scope_items
    from .resource_git import run
    if not options(p) or set(payload) != {'items', 'policy_digest'}:
        raise ValueError('resource typed classification opt-in/fields invalid')
    items = payload['items']
    if not isinstance(items, list) or not 1 <= len(items) <= 16:
        raise ValueError('resource classification batch must contain 1..16')
    scope = scope_items(value['policy_revisions'][payload['policy_digest']]['document']['scope_ref'])
    assessments = value.setdefault('classifications', {})
    for item in items:
        _classification(value, item, scope)
        observed = value['observations'][item['resource_id']]
        if observed['identity_status'] == 'unknown':
            read_ref(item['evidence_ref'])
            assessments[item['resource_id']] = dict(item, policy_digest=payload['policy_digest'])
            continue
        path = Path(canonical_absolute(observed['locator']))
        info = path.stat(follow_symlinks=False)
        current = {'path': str(path.as_posix()), 'device': info.st_dev, 'inode': info.st_ino}
        if (current != observed['directory_identity']
                or run(['git', '-C', str(path), 'rev-parse', 'HEAD'])['stdout'].strip() != observed['native']['HEAD']
                or run(['git', '-C', str(path), 'rev-parse', '--symbolic-full-name', 'HEAD'])['stdout'].strip()
                   != observed['native'].get('branch', 'HEAD')):
            raise ValueError('resource classification original native identity drift')
        read_ref(item['evidence_ref'])  # 大文件清单只留准确原件ref，不回填snapshot。
        assessments[item['resource_id']] = dict(item, policy_digest=payload['policy_digest'])
    return {'decision': 'classified_held', 'count': len(items)}


def _classification(value, item, scope):
    keys = {'resource_id', 'observation_digest', 'classification', 'evidence_ref', 'owner', 'recheck_condition'}
    if not isinstance(item, dict) or set(item) != keys:
        raise ValueError('resource classification item fields invalid')
    observed = value.get('observations', {}).get(item['resource_id'])
    if (not observed or observed['kind'] != 'worktree'
            or observed['identity_status'] != 'observed' and item['classification'] != 'unknown'
            or observed['observation_digest'] != item['observation_digest']
            or scope.get(item['resource_id']) != {key: observed[key] for key in ('resource_id', 'kind', 'locator')}
            or item['classification'] not in KINDS
            or any(not isinstance(item[key], str) or not item[key] or len(item[key]) > 512
                   for key in ('owner', 'recheck_condition'))):
        raise ValueError('resource classification exact observed identity required')


def classification_counts(value, *, observation_ids=None):
    items = [item['classification'] for rid, item in value.get('classifications', {}).items()
             if observation_ids is None or rid in observation_ids]
    return {kind: items.count(kind) for kind in sorted(KINDS)}


def identity(row):
    """按需展开唯一档案身份；不让读取/晚反对自动回填大清单。"""
    if 'identity_ref' not in row:
        return copy.deepcopy(row['identity'])
    ref = row['identity_ref']
    if not isinstance(ref, dict) or set(ref) != {'manifest', 'fragment'} or ref['fragment'] != 'identity':
        raise ValueError('resource compact identity reference invalid')
    manifest = json.loads(read_ref(ref['manifest']))
    full = manifest.get('identity')
    if (manifest.get('schema') not in ('resource-archive/2', 'resource-archive/3')
            or manifest.get('resource_id') != row['resource_id']
            or manifest.get('object_digest') != row['object_digest']
            or canonical_digest(full) != row['object_digest']
            or not isinstance(full, dict)
            or canonical_digest(full.get('status')) != row.get('identity_status_digest')
            or {key: full.get(key) for key in row['identity']} != row['identity']):
        raise ValueError('resource compact identity archive mismatch')
    return copy.deepcopy(full)


def compact(p, row):
    if not options(p) or row.get('kind') == 'branch':
        return
    from .resource_archive import verify
    manifest = verify(p, row['archive'])
    if canonical_digest(manifest.get('identity')) != row['object_digest']:
        raise ValueError('resource complete archive identity required before acceptance')
    full = identity(row)
    row['identity'] = {key: value for key, value in full.items() if key not in ('files', 'ignored_files', 'untracked_files', 'directory_generations', 'status')}
    row['identity_status_digest'] = canonical_digest(full['status'])
    row['identity_ref'] = {'manifest': copy.deepcopy(row['archive']['manifest']), 'fragment': 'identity'}



def _live_content_policies(state):
    from .resource_content_identity import enabled
    value = state['data']['resource_reclaims']
    pins = {value.get('active_policy_digest')}
    pins.update(row.get('policy_digest') for row in value['rows'].values()
                if row['state'] in ('held', 'ready', 'archived', 'removing'))
    for pin in pins:
        entry = value.get('policy_revisions', {}).get(pin)
        if entry and entry.get('ever_accepted') and enabled(entry['document']['policy']):
            yield entry['document']['policy']


def _content_plans(state, victim_id):
    for row in state['data']['resource_reclaims']['rows'].values():
        if (row['resource_id'] == victim_id or row['state'] not in ('held', 'ready', 'archived', 'removing')
                or not row.get('content_settlement')):
            continue
        plan = json.loads(read_ref(row['content_settlement']))
        if (plan.get('schema') != 'resource-content-settlement/1'
                or any(plan.get(key) != row[key] for key in ('resource_id', 'object_digest', 'cleanup_id'))):
            raise ValueError('resource live content control plan invalid')
        yield row, plan


def _content_control_paths(state, victim_id):
    for p in _live_content_policies(state):
        for item in p['retirement']['settlement_temp_roots']:
            yield item['path']
            yield item['parent']['path']
    for row, plan in _content_plans(state, victim_id):
        yield plan['generation']['path']
        for item in plan['directory_parents'] + plan['temporary_parents']:
            yield item['path']
        for entry in plan['entries']:
            yield from (item['path'] for item in entry['parents'])
            if entry.get('temp'):
                yield entry['temp']
        for item in plan['attribute_inputs']['files']:
            if item['exists']:
                yield from (parent['path'] for parent in item['parents'])
            else:
                yield item['parent']['path']
