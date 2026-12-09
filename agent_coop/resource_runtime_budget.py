"""已接收资源策略的有限运行预算；原配置、历史和普通增长门不变。"""
import copy
import datetime
import hashlib
import json
from contextvars import ContextVar
from pathlib import Path

from .store import canonical_digest

_context = ContextVar('authorized_resource_budget', default=None)
_KEYS = frozenset(('schema base_config_digest base_runtime_policy_digest store_identity '
    'checkpoint_ref scope_ref allowed_actions limits event_byte_caps max_additional_events '
    'remediation_events valid_until authority_ref').split())
_ACTIONS = frozenset(('classify_batch observe_batch promote participant_adopt qualify_retirement '
    'release review archive prepare_remove apply reconcile accept hold '
    'policy_append policy_review policy_accept register_empty_dir record_resource_process '
    'release_failed work_item work_terminal history_revision').split())
_REPAIR = frozenset(('hold', 'participant_adopt', 'qualify_retirement'))
_CONTROLS = frozenset(('policy_append', 'policy_review', 'policy_accept'))
_RECOVERY_SCHEMA = 'resource-budget-control-recovery/1'
_RECOVERY_KEYS = frozenset(('schema active_policy_digest candidate_digest active_source_digest '
    'candidate_source_digest config_digest store_identity checkpoint_ref scope_ref store_revision '
    'policy_revision valid_until request_binding preserved_budget reviews supervision_ref').split())
_PRESERVED_KEYS = ('limits', 'event_byte_caps', 'allowed_actions', 'max_additional_events', 'remediation_events')
_REVIEW_SCHEMA = 'resource-budget-recovery-review/1'
_REVIEW_KEYS = frozenset(('schema role reviewer_id author_id verdict subject valid_until original_ref').split())
_SUPER_SCHEMA = 'resource-budget-recovery-supervision/1'
_SUPER_KEYS = frozenset(('schema supervisor_id verdict subject valid_until original_ref').split())
_SUBJECT_SCHEMA = 'resource-budget-recovery-subject/1'
_CONTEXT_KEYS = frozenset(('resource_id', 'action', 'payload', 'row', 'source_digest', 'policy_digest'))


def begin(store):
    return _context.set({'store': store, 'request': None})


def end(token):
    _context.reset(token)


def authorized(store, request, selected, *, state=None, recovery_ref=None,
               control_proof=None, control_subject=None):
    """旧三参兼容。state 缺省不读 Store；恢复证明只在调用方显式传入时核。"""
    current = _context.get()
    if current is None or current['store'] is not store:
        raise ValueError('runtime budget requires original resource operation scope')
    current.update(request=copy.deepcopy(request), policy_digest=canonical_digest(selected),
                   recovery_ref=recovery_ref, control_proof=control_proof,
                   control_subject=control_subject)
    if state is None:
        if any(item is not None for item in (recovery_ref, control_proof, control_subject)):
            raise ValueError('resource runtime budget recovery requires original state')
        return
    _preflight(store, state, request, selected, recovery_ref, control_proof, control_subject)


def _document(ref):
    from .resource_policy import read_ref
    return json.loads(read_ref(ref))


def _positive(value):
    return type(value) is int and 0 < value < 2 ** 63


def _due(value):
    if not isinstance(value, str):
        raise ValueError('resource runtime budget expiry invalid')
    date = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if date.tzinfo is None:
        raise ValueError('resource runtime budget expiry timezone required')
    return date


def _checkpoint(budget):
    doc = _document(budget['checkpoint_ref'])
    keys = {'schema', 'store_identity', 'config_digest', 'revision', 'runtime_policy_digest',
            'events', 'event_count', 'event_bytes'}
    if (not isinstance(doc, dict) or set(doc) != keys or doc['schema'] != 'resource-runtime-checkpoint/1'
            or doc['store_identity'] != budget['store_identity']
            or doc['config_digest'] != budget['base_config_digest']
            or doc['runtime_policy_digest'] != budget['base_runtime_policy_digest']
            or not _positive(doc['event_count']) or not _positive(doc['event_bytes'])
            or type(doc['revision']) is not int or doc['event_count'] != doc['revision'] + 1
            or not isinstance(doc['events'], list) or len(doc['events']) != doc['event_count']):
        raise ValueError('resource runtime checkpoint identity/count invalid')
    for revision, row in enumerate(doc['events']):
        if (not isinstance(row, list) or len(row) != 3 or row[0] != revision
                or not isinstance(row[1], str) or len(row[1]) != 64 or not _positive(row[2])):
            raise ValueError('resource runtime checkpoint event invalid')
    if sum(row[2] for row in doc['events']) != doc['event_bytes']:
        raise ValueError('resource runtime checkpoint byte total invalid')
    return doc


def _accepted(state):
    entries = state.get('data', {}).get('resource_reclaims', {}).get('policy_revisions', {})
    return [entry['document'] for entry in entries.values() if entry.get('ever_accepted')
            and 'runtime_budget' in entry['document']['policy']]


def validate(state, budget):
    from .resource_observation import scope_items
    from .resource_policy import read_ref
    from .stage_policy import _ref, validate_policy
    if not isinstance(budget, dict) or set(budget) != _KEYS or budget['schema'] != 'resource-runtime-budget/1':
        raise ValueError('resource runtime budget fields invalid')
    base = validate_policy(state['config'])
    if (base is None or budget['base_config_digest'] != state['config_digest']
            or budget['base_runtime_policy_digest'] != canonical_digest(base)):
        raise ValueError('resource runtime budget original config mismatch')
    _limits(budget, base)
    for key in ('checkpoint_ref', 'scope_ref', 'authority_ref'):
        _ref(budget[key])
    if not read_ref(budget['authority_ref']):
        raise ValueError('resource runtime budget authority is empty')
    _scope_capacity(state, budget)
    identity = budget['store_identity']
    if (not isinstance(identity, dict) or set(identity) != {'path', 'device', 'inode'}
            or not isinstance(identity['path'], str) or not Path(identity['path']).is_absolute()
            or any(type(identity[k]) is not int or identity[k] < 1 for k in ('device', 'inode'))):
        raise ValueError('resource runtime budget Store identity invalid')
    checkpoint = _checkpoint(budget)
    if budget['limits']['event_count'] > checkpoint['event_count'] + budget['max_additional_events']:
        raise ValueError('resource runtime budget total exceeds finite allocation')
    anchors = _accepted(state)
    if anchors and budget['checkpoint_ref'] != min(anchors, key=lambda d: d['revision'])['policy']['runtime_budget']['checkpoint_ref']:
        raise ValueError('resource runtime budget checkpoint cannot reset consumed allocation')
    if not anchors:
        _initial_anchor(state, budget)
    if (_due(budget['valid_until']) <= datetime.datetime.now(datetime.timezone.utc)
            and not any(doc['policy']['runtime_budget'] == budget for doc in anchors)):
        raise ValueError('resource runtime budget first activation expired')


def _scope_capacity(state, budget):
    from .resource_observation import scope_items
    value = state['data']['resource_reclaims']
    entries = value.get('policy_revisions', {})
    entry = entries.get(value.get('active_policy_digest'))
    policy = entry['document']['policy'] if entry else state['config']['resource_reclaim_policy']
    items = scope_items(budget['scope_ref'])
    for kind, field in (('worktree', 'max_observed_worktrees'), ('branch', 'max_observed_heads')):
        count = sum(item['kind'] == kind for item in items.values())
        if count > policy.get(field, policy['max_worktrees']):
            raise ValueError('resource runtime budget scope exceeds configured observation capacity')
    observed = value.get('observations', {})
    if any(rid not in observed or item != {k: observed[rid][k] for k in ('resource_id', 'kind', 'locator')}
           for rid, item in items.items()):
        raise ValueError('resource runtime budget exact observed scope mismatch')


def _initial_anchor(state, budget):
    import sqlite3
    from contextlib import closing
    current = _context.get()
    if current is None:
        return  # 纯候选校验不是准入；实际typed append/accept一定有原Store作用域。
    if ((current.get('request') or {}).get('action') == 'policy_append'
            and _checkpoint(budget)['revision'] != state['revision']):
        raise ValueError('resource runtime budget initial checkpoint is stale')
    with closing(sqlite3.connect('file:' + current['store'].db_path.as_posix() + '?mode=ro', uri=True)) as db:
        _verify_anchor(db, budget, current)


def _limits(budget, base):
    limits, caps, actions = budget['limits'], budget['event_byte_caps'], budget['allowed_actions']
    if (not isinstance(limits, dict) or set(limits) != {'event_count', 'event_bytes'}
            or any(not _positive(v) for v in limits.values())
            or any(limits[k] < base['limits'][k] for k in limits)
            or not _positive(budget['max_additional_events'])
            or type(budget['remediation_events']) is not int
            or not 0 <= budget['remediation_events'] <= budget['max_additional_events']
            or not isinstance(actions, list) or not actions or any(not isinstance(a, str) for a in actions)
            or len(set(actions)) != len(actions)
            or not set(actions) <= _ACTIONS or not isinstance(caps, dict) or set(caps) != set(actions)
            or any(not _positive(v) or v > limits['event_bytes'] for v in caps.values())):
        raise ValueError('resource runtime budget finite action limits invalid')


def _active(state):
    value = state.get('data', {}).get('resource_reclaims', {})
    entry = value.get('policy_revisions', {}).get(value.get('active_policy_digest'))
    if not entry or not entry.get('ever_accepted'):
        return None
    return entry['document']['policy'].get('runtime_budget')


def _request_ids(state, request):
    from .resource_exit_scope import request_ids
    return request_ids(state, request)


def _verify_anchor(conn, budget, current):
    checkpoint = _checkpoint(budget)
    store = current['store']
    info = store.db_path.parent.stat(follow_symlinks=False)
    actual = {'path': str(store.db_path.resolve()), 'device': info.st_dev, 'inode': info.st_ino}
    if actual != budget['store_identity']:
        raise ValueError('resource runtime budget wrong Store generation')
    rows = conn.execute('SELECT revision,snapshot FROM events WHERE revision<=? ORDER BY revision',
                        (checkpoint['revision'],)).fetchall()
    observed = [[row[0], hashlib.sha256(row[1].encode()).hexdigest(), len(row[1].encode())] for row in rows]
    if observed != checkpoint['events']:
        raise ValueError('resource runtime budget historical checkpoint drift')
    return checkpoint


def _repairs(conn, checkpoint):
    count = 0
    for row in conn.execute('SELECT snapshot FROM events WHERE revision>?', (checkpoint['revision'],)):
        event = json.loads(row[0])
        slots = {item['path'][3] for item in event.get('changes', []) if len(item['path']) >= 4
                 and item['path'][:3] == ['data', 'resource_reclaims', 'requests']}
        count += any(slot.split(':')[1] in _REPAIR for slot in slots)
    return count


def _necessary(before, after, request):
    from . import resource_git as native
    if request['action'] not in ('apply', 'reconcile', 'hold'):
        return False
    rid = request['resource_id']
    old = before['data']['resource_reclaims']['rows'].get(rid, {})
    new = after['data']['resource_reclaims']['rows'].get(rid, {})
    if (old.get('state') == 'removing' and new.get('state') == 'held' and old.get('cleanup_id')
            and old.get('cleanup_id') == new.get('cleanup_id') and old.get('epoch') == new.get('epoch')
            and old.get('object_digest') == new.get('object_digest') and not new.get('result')):
        return True
    if (old.get('result') or not new.get('result') or old.get('cleanup_id') != new.get('cleanup_id')
            or old.get('object_digest') != new.get('object_digest') or new.get('state') != 'reclaimed'):
        return False
    if new.get('kind') == 'owned_empty_dir':
        # owned 效果无 Git execution receipt；在读旧 Git 原件前按准确 kind 分派。
        from .resource_empty_dir_effect import necessary_result
        return necessary_result(old, new, request)
    path = native.execution_evidence(new)
    return json.loads(path.read_bytes()) == new['result']['native'] and new['result']['native']['exit_code'] == 0


def _opinion_closure(before, after, request):
    """首个必要反对及原owner准确关闭；不把重复反对/复核循环变成免费增长。"""
    action, payload = request['action'], request['payload']
    value = before['data']['resource_reclaims']
    if action == 'policy_accept':
        digest = payload['candidate_digest']
        old = value['policy_revisions'][digest]
        new = after['data']['resource_reclaims']['policy_revisions'][digest]
        return old.get('ever_accepted') and old['state'] == 'blocked' and new['state'] == 'accepted'
    if action not in ('review', 'policy_review'):
        return False
    document = _document(payload['evidence'] if action == 'review' else payload['evidence_ref'])
    if action == 'policy_review':
        reviews = value['policy_revisions'][payload['candidate_digest']]['reviews']
        slot = document['role']
    else:
        reviews = value['rows'][request['resource_id']]['reviews']
        slot = document['phase'] + ':' + document['role']
    previous = reviews.get(slot)
    if previous is None:
        return document['verdict'] == 'CHANGES'
    old = _document(previous)
    if document['verdict'] == 'CHANGES':
        return old['verdict'] != 'CHANGES' and (old['subject'] != document['subject'] or not old.get('supersedes'))
    return (old['verdict'] == 'CHANGES' and document.get('supersedes') == previous
            and document.get('resolution_ref') is not None)


def _resource_transition(before, after):
    ignored = {'revision', 'data', 'work_facts', 'history_index', 'phase'}
    if any(before.get(key) != after.get(key) for key in set(before) | set(after) if key not in ignored):
        return False
    old, new = before.get('data', {}), after.get('data', {})
    return (old.get('resource_reclaims') != new.get('resource_reclaims')
            and {k: v for k, v in old.items() if k != 'resource_reclaims'}
            == {k: v for k, v in new.items() if k != 'resource_reclaims'})


def capacity(conn, before, after, base, event_bytes):
    """返回(采用的policy,必要实际效果)；None保持未启用时的原语义。"""
    current = _context.get()
    budget = _active(before) if before else None
    if not budget or current is None or current['request'] is None:
        return None
    request = current['request']
    from .resource_exit_scope import history_revision_transition, work_receipt_transition
    if not (_resource_transition(before, after)
            or work_receipt_transition(before, after, request)
            or history_revision_transition(before, after, request)):
        return base, False
    if _necessary(before, after, request) or _opinion_closure(before, after, request):
        return base, True
    all_entries = before['data']['resource_reclaims']['policy_revisions'].values()
    trusted = any(e.get('ever_accepted') and canonical_digest(e['document']['policy']) == current['policy_digest'] for e in all_entries)
    covered = trusted and _in_budget(before, budget, request)
    if not covered:
        return base, False
    if (_due(budget['valid_until']) <= datetime.datetime.now(datetime.timezone.utc)
            and not _expired_control(before, budget, current, request)):
        raise ValueError('resource runtime budget window_expired')
    validate(before, budget)
    checkpoint = _verify_anchor(conn, budget, current)
    count = conn.execute('SELECT COUNT(*) FROM events').fetchone()[0]
    if count + 1 - checkpoint['event_count'] > budget['max_additional_events']:
        raise ValueError('resource runtime budget amount_exhausted: additional allocation exhausted')
    if request['action'] in _REPAIR and _repairs(conn, checkpoint) + 1 > budget['remediation_events']:
        raise ValueError('resource runtime budget amount_exhausted: remediation allocation exhausted')
    if event_bytes > budget['event_byte_caps'][request['action']]:
        raise ValueError('resource runtime budget amount_exhausted: per-action event bytes exceeded')
    result = copy.deepcopy(base)
    result['limits'].update(budget['limits'])
    return result, False


def guard_native_effect(store, state):
    """新 Native 或可能首写 branch 前核窗口、额度与 scope。已证 tree+branch 不调用。"""
    current = _context.get()
    if current is None or current.get('store') is not store or not current.get('request'):
        raise ValueError('runtime budget requires original resource operation scope')
    budget = _active(state)
    if budget is None:
        return
    request = current['request']
    if _due(budget['valid_until']) <= datetime.datetime.now(datetime.timezone.utc):
        raise ValueError('resource runtime budget window_expired')
    if not _in_budget(state, budget, request):
        raise ValueError('resource runtime budget scope mismatch')
    _reject_amount(store, budget)


def _preflight(store, state, request, selected, recovery_ref, proof, subject):
    budget = _active(state)
    if budget is None:
        if recovery_ref is not None:
            raise ValueError('resource runtime budget recovery requires active budget')
        return
    if recovery_ref is not None:
        _recovery_gate(state, budget, request, selected, recovery_ref, proof, subject)
        _reject_amount(store, budget)
        return
    if _defer_precise(state, request):
        return
    if _due(budget['valid_until']) <= datetime.datetime.now(datetime.timezone.utc):
        raise ValueError('resource runtime budget window_expired')
    if _in_budget(state, budget, request):
        _reject_amount(store, budget)
    else:
        from .resource_exit_scope import is_owned_request
        if is_owned_request(state, request):
            raise ValueError('resource runtime budget exact owned scope mismatch')


def _defer_precise(state, request):
    """停机、已证收口和 CHANGES 关闭仍交给原判定，不提前拒死，也不一律放行。"""
    action = request.get('action')
    value = state.get('data', {}).get('resource_reclaims', {})
    if action in ('hold', 'review', 'policy_review', 'reconcile'):
        return True
    if action == 'apply':
        row = value.get('rows', {}).get(request.get('resource_id')) or {}
        return row.get('state') in ('removing', 'held') and bool(row.get('cleanup_id'))
    digest = (request.get('payload') or {}).get('candidate_digest') if action == 'policy_accept' else None
    entry = value.get('policy_revisions', {}).get(digest) if isinstance(digest, str) else None
    return bool(entry and entry.get('ever_accepted') and entry.get('state') == 'blocked')


def _in_budget(state, budget, request):
    from .resource_exit_scope import in_scope
    return in_scope(state, budget, request)


def _reject_amount(store, budget):
    import sqlite3
    path = getattr(store, 'db_path', None)
    if path is None:
        raise ValueError('resource runtime budget wrong Store generation')
    conn = sqlite3.connect('file:' + path.as_posix() + '?mode=ro', uri=True)
    try:
        checkpoint = _verify_anchor(conn, budget, {'store': store})
        count = conn.execute('SELECT COUNT(*) FROM events').fetchone()[0]
    finally:
        conn.close()
    if count + 1 - checkpoint['event_count'] > budget['max_additional_events']:
        raise ValueError('resource runtime budget amount_exhausted: additional allocation exhausted')


def _expired_control(before, budget, current, request):
    ref = current.get('recovery_ref')
    if ref is None:
        return False
    from .resource_policy import selected_policy
    active = before['data']['resource_reclaims'].get('active_policy_digest')
    selected = selected_policy(before, active)
    if canonical_digest(selected) != current.get('policy_digest'):
        raise ValueError('resource runtime budget recovery proof mismatch')
    _recovery_gate(before, budget, request, selected, ref, current.get('control_proof'), current.get('control_subject'))
    return True


def _recovery_gate(state, budget, request, selected, ref, proof, subject):
    """过期窗口内的三项策略控制：证明、原件与旧锚同门，不重置限额。"""
    action, payload = request.get('action'), request.get('payload')
    actor = proof.get('actor_id') if isinstance(proof, dict) else None
    if action not in _CONTROLS or action not in budget['allowed_actions']:
        raise ValueError('resource runtime budget recovery requires an exact policy control')
    if (not isinstance(actor, str) or not actor or actor == selected.get('author_id')
            or proof.get('controller_id') != selected.get('controller_id')
            or proof.get('subject_digest') != canonical_digest(subject)):
        raise ValueError('resource runtime budget recovery proof mismatch')
    rows = state.get('data', {}).get('resource_reclaims', {})
    enhanced = {**payload, 'expired_control_recovery_ref': ref} if isinstance(payload, dict) else None
    context = {'resource_id': request.get('resource_id'), 'action': action, 'payload': enhanced,
               'row': rows.get('rows', {}).get(request.get('resource_id')),
               'source_digest': canonical_digest(selected['source_refs']),
               'policy_digest': canonical_digest(selected)}
    if (not isinstance(subject, dict) or set(subject) != _CONTEXT_KEYS or subject != context
            or not isinstance(payload, dict) or 'expired_control_recovery_ref' in payload):
        raise ValueError('resource runtime budget recovery subject mismatch')
    document = _document(ref)
    if not isinstance(document, dict) or set(document) != _RECOVERY_KEYS or document['schema'] != _RECOVERY_SCHEMA:
        raise ValueError('resource runtime budget recovery subject mismatch')
    raw = {} if action == 'policy_append' else rows.get('policy_revisions', {}).get(payload.get('candidate_digest'))
    candidate = _document(payload['document_ref']) if action == 'policy_append' else (
        raw.get('document') if isinstance(raw, dict) else None)
    if not isinstance(candidate, dict):
        raise ValueError('resource runtime budget recovery subject mismatch')
    bound = _recovery_matches(state, budget, request, document, candidate, context['source_digest'])
    roles, reviews = selected['review_roles']['pre'], document.get('reviews')
    if not isinstance(reviews, dict) or set(reviews) != set(roles) or len(set(roles)) != 2:
        raise ValueError('resource runtime budget recovery independent originals missing')
    seen, author, now = [], selected['author_id'], datetime.datetime.now(datetime.timezone.utc)
    for role in roles:
        _one_original(_document(reviews[role]), _REVIEW_KEYS, _REVIEW_SCHEMA, 'reviewer_id', role, author, actor, bound, seen, now)
    _one_original(_document(document['supervision_ref']), _SUPER_KEYS, _SUPER_SCHEMA, 'supervisor_id', None, author, actor, bound, seen, now)


def _recovery_matches(state, budget, request, document, candidate, source_digest):
    policy = candidate.get('policy') if isinstance(candidate, dict) else None
    source = policy.get('source_refs') if isinstance(policy, dict) else None
    rows = state['data']['resource_reclaims']
    binding = {'idempotency_key': request.get('idempotency_key'), 'action': request.get('action'),
               'request_digest': canonical_digest(request)}
    preserved = {key: budget[key] for key in _PRESERVED_KEYS}
    digest = canonical_digest(candidate) if request.get('action') == 'policy_append' else request['payload'].get('candidate_digest')
    expected = {
        'active_policy_digest': rows.get('active_policy_digest'), 'candidate_digest': digest,
        'active_source_digest': source_digest,
        'candidate_source_digest': canonical_digest(source) if isinstance(source, list) else None,
        'config_digest': state['config_digest'], 'store_identity': budget['store_identity'],
        'checkpoint_ref': budget['checkpoint_ref'], 'scope_ref': candidate.get('scope_ref'),
        'store_revision': state['revision'], 'policy_revision': candidate.get('revision'),
        'valid_until': document.get('valid_until'), 'request_binding': binding, 'preserved_budget': preserved}
    if not isinstance(source, list) or canonical_digest({key: document[key] for key in expected}) != canonical_digest(expected):
        raise ValueError('resource runtime budget recovery subject mismatch')
    if _due(document['valid_until']) <= datetime.datetime.now(datetime.timezone.utc):
        raise ValueError('resource runtime budget recovery expired')
    successor = policy.get('runtime_budget')
    updated_refs = {key: successor.get(key) for key in ('scope_ref', 'authority_ref')} if isinstance(successor, dict) else {}
    if canonical_digest(successor) != canonical_digest(dict(budget, **updated_refs, valid_until=document['valid_until'])):
        raise ValueError('resource runtime budget recovery allocation reset')
    from .resource_evolution import blocked_policies
    from .resource_observation import scope_items
    control, allowed = scope_items(candidate.get('scope_ref')), scope_items(budget['scope_ref'])
    if any(key not in allowed or control[key] != allowed[key] for key in control):
        raise ValueError('resource runtime budget recovery scope exceeds budget')
    previous = rows.get('policy_revisions', {}).get(rows.get('active_policy_digest'))
    old = previous['document']['revision'] if isinstance(previous, dict) else None
    if (type(document['store_revision']) is not int or type(document['policy_revision']) is not int
            or type(old) is not int or candidate.get('revision') != old + 1):
        raise ValueError('resource runtime budget recovery revision fence')
    if blocked_policies(rows):
        raise ValueError('resource runtime budget recovery unresolved CHANGES')
    return {'schema': _SUBJECT_SCHEMA, 'candidate_source_digest': canonical_digest(source),
            'checkpoint_sha256': document['checkpoint_ref']['sha256'],
            'scope_sha256': document['scope_ref']['sha256'], 'request_binding': binding,
            **{key: document[key] for key in ('active_policy_digest', 'candidate_digest', 'active_source_digest',
               'config_digest', 'store_identity', 'store_revision', 'policy_revision', 'valid_until')}}


def _one_original(doc, keys, schema, id_key, role, author, actor, bound, seen, now):
    ident = doc.get(id_key) if isinstance(doc, dict) else None
    original = _document(doc.get('original_ref')) if isinstance(doc, dict) else None
    verdict = 'PASS' if schema == _REVIEW_SCHEMA else 'SUPPORT'
    body = {key: doc.get(key) for key in keys if key != 'original_ref'} if isinstance(doc, dict) else None
    if schema == _SUPER_SCHEMA:
        body = {'source': original.get('source'), 'stance': 'SUPPORT', 'subject': bound} if isinstance(original, dict) else None
    if (not isinstance(doc, dict) or set(doc) != keys or doc.get('schema') != schema
            or doc.get('verdict') != verdict or canonical_digest(doc.get('subject')) != canonical_digest(bound) or canonical_digest(original) != canonical_digest(body)
            or (schema == _SUPER_SCHEMA and isinstance(original, dict) and (type(original.get('source')) is not str or not original.get('source').strip()))
            or (role is not None and doc.get('role') != role)
            or (schema == _REVIEW_SCHEMA and doc.get('author_id') != author)
            or not isinstance(ident, str) or not ident or ident in seen or ident in (author, actor)
            or _due(doc.get('valid_until')) <= now):
        raise ValueError('resource runtime budget recovery independent originals missing')
    seen.append(ident)
