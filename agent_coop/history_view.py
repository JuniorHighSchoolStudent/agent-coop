"""历史层、失效票与证据字节状态。

范围：退出项、未承接 finding、失效票、WorkRef 触及的 revision、证据字节是否存在。
维护：纯函数；历史文件仍只由 Store.publish 写入。
状态：候选，未执行，未接收。来源：design §7.6 历史引用与验收 51 的义务层。
"""
from .work_fact import (
    EXIT_DISPOSITIONS, _history_stub, _identity, dumps, projection_sha256,
)


def _invalid_tickets(facts):
    chosen = {}
    for fact in facts:
        status = fact.get('ticket_status')
        ticket_id = fact.get('ticket_id')
        if ticket_id and status in ('invalid', 'consumed'):
            chosen[ticket_id] = {
                'ticket_id': ticket_id,
                'work_ref': fact['work_ref'],
                'ticket_status': status,
            }
    return list(chosen.values())


def _accepted(items):
    accepted = set()
    for item in items:
        for finding_id in item.get('obligations_accepted') or []:
            accepted.add(finding_id)
    return accepted


def attach_retained(history_items, current_items):
    by_parent = {}
    for item in current_items:
        finding_id = item.get('finding_id')
        parent = item.get('parent_work_ref')
        if parent and finding_id and item.get('closed') is not True:
            by_parent.setdefault(parent, []).append(finding_id)
    attached = []
    for item in history_items:
        copy = dict(item)
        copy['retained_finding_ids'] = list(
            by_parent.get(copy['work_ref'], []))
        attached.append(copy)
    return attached


def unaccepted_findings(history_items, current_items):
    exited = {
        item['work_ref'] for item in history_items
        if item.get('disposition') in EXIT_DISPOSITIONS
    }
    accepted = _accepted(current_items)
    found = []
    for item in current_items:
        finding_id = item.get('finding_id')
        parent = item.get('parent_work_ref')
        if not finding_id or item.get('closed') is True:
            continue
        if parent in exited and finding_id not in accepted:
            found.append(finding_id)
    return found


def build_history(state, advisory, persisted, current_items, invalid):
    items = [dict(item) for item in persisted]
    seen = {_identity(item) for item in items}
    for fact in advisory:
        if _identity(fact) in seen:
            continue
        items.append(_history_stub(fact, state['revision']))
        seen.add(_identity(fact))
    return {
        'schema': 'agent-coop-history-view/1',
        'revision': state['revision'],
        'items': attach_retained(items, current_items),
        'invalid_tickets': invalid,
    }


def paginate_history(state, history, cursor=None, page_size=None):
    from .stage_policy import validate_policy
    policy = validate_policy(state.get('config') or {})
    maximum = policy['limits']['history_page_size'] if policy else 100
    size = maximum if page_size is None else page_size
    if type(size) is not int or size < 1 or size > maximum:
        raise ValueError('history page size exceeds policy')
    offset = 0
    if cursor is not None:
        if (not isinstance(cursor, dict) or set(cursor) != {'revision', 'offset'}
                or cursor['revision'] != state['revision']
                or type(cursor['offset']) is not int or cursor['offset'] < 0):
            raise ValueError('history cursor stale or invalid')
        offset = cursor['offset']
    items = history['items']
    if offset > len(items):
        raise ValueError('history cursor out of range')
    stop = min(offset + size, len(items))
    return {**history, 'items': items[offset:stop], 'total_count': len(items),
            'next_cursor': ({'revision': state['revision'], 'offset': stop}
                            if stop < len(items) else None)}


def history_page(state, cursor=None, page_size=None):
    """显式同revision游标展开完整历史，分页不参与派发资格判断。"""
    import copy
    from .work_fact import collect_facts, reconcile_facts
    state = copy.deepcopy(state)
    reconcile_facts(state)
    facts, _ = collect_facts(state)
    advisory = [item for item in facts if item['disposition'] in EXIT_DISPOSITIONS
                or item['semantic_key'] in ('heartbeat', 'suggestion')]
    current = [item for item in facts if item not in advisory]
    history = build_history(state, advisory, state.get('history_index') or [],
                            current, _invalid_tickets(facts))
    return paginate_history(state, history, cursor, page_size)


def revisions_touching(snapshots, work_ref):
    found = []
    previous = None
    seen = False
    for revision, snapshot in snapshots:
        digest = _fact_digest(snapshot, work_ref)
        if digest is None or (seen and digest == previous):
            continue
        found.append(revision)
        previous = digest
        seen = True
    return found


def _fact_digest(snapshot, work_ref):
    blobs = []
    for fact in snapshot.get('work_facts') or []:
        if fact.get('work_ref') == work_ref:
            blobs.append(dumps(fact))
    for item in snapshot.get('history_index') or []:
        if item.get('work_ref') == work_ref:
            blobs.append(dumps(item))
    for step in snapshot.get('steps') or []:
        if work_ref == f'step:{step.get("name")}':
            blobs.append(step.get('status') or '')
    if not blobs:
        return None
    return projection_sha256('\n'.join(blobs))


def bind_evidence(refs, existing_paths):
    existing = set(existing_paths)
    bound = []
    for ref in refs:
        status = 'present' if ref.get('path') in existing else 'unknown'
        bound.append({
            'path': ref.get('path'),
            'sha256': ref.get('sha256'),
            'byte_status': status,
        })
    return bound
