"""A/B/budget 共享的有限资源 scope 纯判据。

范围：请求涉及的精确 resource_id 集合，以及“未被政策阻断 + action 在有限
allowed_actions + 请求全部落在同一 accepted budget scope”三者合取。不持有状态、
不写 Store、不新增台账。resource_runtime_budget 的 _in_budget/capacity 共用此处，
消除同一逻辑的两份权威。
来源：43f97 定点补充与 Root f9ac 必要分解（resource_exit_scope）。
"""
import json

# 历史终态修订首切片的预算 scope/transition 判据；仅此轴 opt-in，不扩旧 action/轴。
_HISTORY_ACTION = 'history_revision'
_HISTORY_SEMANTIC = frozenset(('acceptance', 'inventory'))
_HISTORY_PAYLOAD_KEYS = frozenset(
    ('work_ref', 'owner', 'policy_digest', 'input_digest', 'corrections'))
_HISTORY_CORRECTION_KEYS = frozenset(
    ('work_ref', 'semantic_key', 'old_terminal_revision', 'terminal_revision',
     'target_digest', 'basis_event_revision', 'basis_event_sha256'))
_HISTORY_CAP = 65536
_WORK_AXES = frozenset(('work_item', 'work_terminal'))


def request_ids(state, request):
    """请求精确涉及的 resource_id 集合；policy_* 取候选 scope 全集。"""
    from .resource_observation import scope_items
    action, payload = request['action'], request['payload']
    if action in ('classify_batch', 'observe_batch'):
        return {item['resource_id'] for item in payload['items']}
    if action.startswith('policy_'):
        if action == 'policy_append':
            from .resource_policy import read_ref
            document = json.loads(read_ref(payload['document_ref']))
        else:
            document = state['data']['resource_reclaims']['policy_revisions'][
                payload['candidate_digest']]['document']
        return set(scope_items(document['scope_ref']))
    return {request['resource_id']}


def in_scope(state, budget, request):
    """单一有限预算 scope 判据；未知/越界/被阻断一律 False，不扩原配额。"""
    from .resource_evolution import blocked_policies
    from .resource_observation import scope_items
    value = state.get('data', {}).get('resource_reclaims', {})
    if blocked_policies(value) or request['action'] not in budget['allowed_actions']:
        return False
    if request['action'] == _HISTORY_ACTION:
        return _history_revision_scope(state, request, value, budget)
    if is_owned_request(state, request):
        return _approved_request(state, request, value)
    return request_ids(state, request) <= set(scope_items(budget['scope_ref']))


def is_owned_request(state, request):
    action = request['action']
    if action in ('register_empty_dir', 'record_resource_process', 'release_failed',
                  'work_item', 'work_terminal'):
        return True
    value = state.get('data', {}).get('resource_reclaims', {})
    row = value.get('rows', {}).get(request.get('resource_id')) or {}
    return row.get('kind') == 'owned_empty_dir'


def _approved_request(state, request, value):
    from .paths import canonical_absolute
    from .resource_policy import selected_policy

    pin = value.get('active_policy_digest')
    if pin is None:
        return False
    policy = selected_policy(state, pin)
    action = request['action']
    payload = request['payload']
    rid = request.get('resource_id')
    row = value.get('rows', {}).get(rid)
    identity = payload if row is None or action in ('work_item', 'work_terminal') else row
    work, owner = identity.get('work_ref'), identity.get('owner')
    if identity.get('policy_digest') != pin or not isinstance(work, str):
        return False
    approved = (policy.get('work_resources') or {}).get(work)
    managed = (policy.get('managed_exit') or {}).get('work_refs', {})
    if not isinstance(approved, list) or managed.get(work) != owner:
        return False
    if action in ('work_item', 'work_terminal'):
        return True
    owned = policy.get('owned_empty_dirs') or {}
    if rid not in approved or (owned.get('work_refs') or {}).get(work) != owner:
        return False
    roots = {canonical_absolute(path): actor for path, actor in owned.get('owners', {}).items()}
    return roots.get(canonical_absolute(identity['allowed_root'])) == owner


def work_receipt_transition(before, after, request):
    if request['action'] not in ('work_item', 'work_terminal'):
        return False
    ignored = {'revision', 'data', 'work_facts', 'history_index', 'phase'}
    if any(before.get(key) != after.get(key) for key in (set(before) | set(after)) - ignored):
        return False
    old, new = before.get('data', {}), after.get('data', {})
    keys = (set(old) | set(new)) - {'lifecycle_receipts', 'resource_reclaims'}
    if any(old.get(key) != new.get(key) for key in keys):
        return False
    receipts = old.get('lifecycle_receipts', [])
    updated = new.get('lifecycle_receipts', [])
    if len(updated) != len(receipts) + 1 or updated[:-1] != receipts:
        return False
    document = updated[-1]['document']
    observation = document['observation']
    scope = request['payload']
    if (document['axis'] != request['action']
            or document['work_ref'] != scope['work_ref']
            or any(observation[key] != scope[key] for key in ('owner', 'policy_digest'))):
        return False
    previous = old.get('resource_reclaims', {})
    current = new.get('resource_reclaims', {})
    if any(previous.get(key) != current.get(key)
           for key in (set(previous) | set(current)) - {'rows'}):
        return False
    old_rows, new_rows = previous.get('rows', {}), current.get('rows', {})
    return set(old_rows) == set(new_rows) and all(
        {key: value for key, value in row.items() if key != 'work_terminal'}
        == {key: value for key, value in new_rows[rid].items() if key != 'work_terminal'}
        and (row.get('work_ref') == scope['work_ref']
             or row.get('work_terminal') == new_rows[rid].get('work_terminal'))
        for rid, row in old_rows.items())


def _positive_revision(value):
    return type(value) is int and value > 0


def _digest_text(value):
    return (isinstance(value, str) and len(value) == 64
            and all(char in '0123456789abcdef' for char in value))


def _correction_ok(correction):
    """单条 correction 闭集：仅 resource:* 的 acceptance/inventory，七字段齐全。"""
    if not isinstance(correction, dict) or set(correction) != _HISTORY_CORRECTION_KEYS:
        return False
    work = correction.get('work_ref')
    if not isinstance(work, str) or not work.startswith('resource:'):
        return False
    if correction.get('semantic_key') not in _HISTORY_SEMANTIC:
        return False
    if (not _positive_revision(correction.get('old_terminal_revision'))
            or not _positive_revision(correction.get('terminal_revision'))
            or not _positive_revision(correction.get('basis_event_revision'))):
        return False
    if correction['terminal_revision'] != correction['basis_event_revision']:
        return False
    return (_digest_text(correction.get('target_digest'))
            and _digest_text(correction.get('basis_event_sha256')))


def _history_stub(history, identity):
    """当前 history 中该 (work_ref, semantic_key) 的唯一 stub；缺失/多条返回 None。"""
    if not isinstance(history, list):
        return None
    matches = [entry for entry in history
               if isinstance(entry, dict)
               and (entry.get('work_ref'), entry.get('semantic_key')) == identity]
    return matches[0] if len(matches) == 1 else None


def _history_revision_scope(state, request, value, budget):
    """history_revision 的预算范围：active pin/selected policy/七字段闭集/唯一 stub。"""
    from .resource_policy import selected_policy
    from .store import canonical_digest

    payload = request.get('payload')
    if not isinstance(payload, dict) or set(payload) != _HISTORY_PAYLOAD_KEYS:
        return False
    caps = budget.get('event_byte_caps')
    cap = caps.get(_HISTORY_ACTION) if isinstance(caps, dict) else None
    if type(cap) is not int or not 0 < cap <= _HISTORY_CAP:
        return False
    pin = value.get('active_policy_digest')
    if pin is None or payload.get('policy_digest') != pin:
        return False
    if not _digest_text(payload.get('input_digest')):
        return False
    try:
        selected_policy(state, pin)
    except ValueError:
        return False
    corrections = payload.get('corrections')
    if not isinstance(corrections, list) or not 1 <= len(corrections) <= 16:
        return False
    if any(not _correction_ok(correction) for correction in corrections):
        return False
    identities = [(item['work_ref'], item['semantic_key']) for item in corrections]
    if len(set(identities)) != len(identities):
        return False
    history = state.get('history_index')
    for correction in corrections:
        stub = _history_stub(history, (correction['work_ref'], correction['semantic_key']))
        if stub is None:
            return False
        if (stub.get('terminal_revision') != correction['old_terminal_revision']
                or canonical_digest(stub) != correction['target_digest']):
            return False
    return True


def lifecycle_budget_event(state, document, request_digest):
    """lifecycle→准确 budget event 的纯映射：history 分派既有 owner，原轴沿旧逻辑。"""
    from . import history_revision

    axis = document.get('axis')
    if axis == history_revision.AXIS:
        return history_revision.budget_event(state, document, request_digest)
    if axis not in _WORK_AXES:
        return None
    from .resource_runtime_budget import _active

    budget = _active(state)
    if budget is None:
        return None
    resources = state.get('data', {}).get('resource_reclaims', {})
    pin = resources.get('active_policy_digest')
    policy = resources.get('policy_revisions', {}).get(pin, {}).get(
        'document', {}).get('policy', {})
    if axis != 'work_item' and 'work_resources' not in policy:
        return None
    observation = document['observation']
    return {'action': axis, 'resource_id': document['work_ref'],
            'payload': {'work_ref': document['work_ref'],
                        'owner': observation['owner'],
                        'policy_digest': observation['policy_digest']}}


def _history_delta_only(before, after):
    """除 revision/history_index/data.lifecycle_receipts 外，state 完全不变。"""
    if after.get('revision') != before.get('revision') + 1:
        return False
    allowed = {'revision', 'history_index', 'data'}
    if any(before.get(key) != after.get(key) for key in (set(before) | set(after)) - allowed):
        return False
    old, new = before.get('data', {}), after.get('data', {})
    if old.get('lifecycle_receipts', []) == new.get('lifecycle_receipts', []):
        return False
    return ({key: item for key, item in old.items() if key != 'lifecycle_receipts'}
            == {key: item for key, item in new.items() if key != 'lifecycle_receipts'})


def _history_receipt_appended(before, after, request):
    """lifecycle_receipts 末尾恰好新增一条，document 精确等于本次 request。"""
    payload = request['payload']
    old = before.get('data', {}).get('lifecycle_receipts', [])
    new = after.get('data', {}).get('lifecycle_receipts', [])
    if len(new) != len(old) + 1 or new[:-1] != old:
        return False
    receipt = new[-1]
    if not isinstance(receipt, dict):
        return False
    document = receipt.get('document')
    if not isinstance(document, dict):
        return False
    if document.get('axis') != _HISTORY_ACTION:
        return False
    observation = document.get('observation')
    if not isinstance(observation, dict):
        return False
    if (document.get('work_ref') != payload['work_ref']
            or observation.get('owner') != payload['owner']
            or observation.get('policy_digest') != payload['policy_digest']):
        return False
    if observation.get('corrections') != payload['corrections']:
        return False
    return (receipt.get('request_digest') == payload['input_digest']
            and receipt.get('store_revision') == after.get('revision'))


def _history_entry_shift(old_entry, new_entry, correction):
    """单条 history 仅 terminal_revision 从 old 变 basis；其余字段与顺序不变。"""
    if old_entry.get('terminal_revision') != correction['old_terminal_revision']:
        return False
    if new_entry.get('terminal_revision') != correction['basis_event_revision']:
        return False
    old_rest = {key: item for key, item in old_entry.items() if key != 'terminal_revision'}
    new_rest = {key: item for key, item in new_entry.items() if key != 'terminal_revision'}
    return old_rest == new_rest


def _history_index_shifted(before, after, corrections):
    """history 顺序与长度不变，仅所选 identity 各一条 terminal_revision 位移，未选全同。"""
    old, new = before.get('history_index'), after.get('history_index')
    if not isinstance(old, list) or not isinstance(new, list) or len(old) != len(new):
        return False
    expected = {(item['work_ref'], item['semantic_key']): item for item in corrections}
    if len(expected) != len(corrections):
        return False
    counts = {}
    for entry in old:
        if not isinstance(entry, dict):
            return False
        identity = (entry.get('work_ref'), entry.get('semantic_key'))
        counts[identity] = counts.get(identity, 0) + 1
    if any(counts.get(identity) != 1 for identity in expected):
        return False
    seen = set()
    for old_entry, new_entry in zip(old, new):
        if not isinstance(new_entry, dict):
            return False
        identity = (old_entry.get('work_ref'), old_entry.get('semantic_key'))
        if identity in expected and identity not in seen:
            seen.add(identity)
            if not _history_entry_shift(old_entry, new_entry, expected[identity]):
                return False
        elif old_entry != new_entry:
            return False
    return seen == set(expected)


def history_revision_transition(before, after, request):
    """严格判据：唯一允许的差异是 history terminal metadata 与末尾新 receipt。"""
    if request.get('action') != _HISTORY_ACTION:
        return False
    payload = request.get('payload')
    if not isinstance(payload, dict) or set(payload) != _HISTORY_PAYLOAD_KEYS:
        return False
    return (_history_delta_only(before, after)
            and _history_receipt_appended(before, after, request)
            and _history_index_shifted(before, after, payload['corrections']))


def work_resource_status(state, work_ref, owner, policy_digest):
    """以 WorkRef 保留全部未闭资源，复核当前收据策略的精确清单。

    已全收的旧代行只有在清单显式引用时参与这次范围核对。当前 owner/pin
    的行始终参与。终态授权和行身份仍绑定各自原 pin 与 owner。
    """
    from .resource_reclaim import registry
    rows = registry(state)['rows']
    approved = _approved_ids(state, work_ref, policy_digest)
    declared = set(approved or ())
    live = {rid: row for rid, row in rows.items()
            if row.get('kind') != 'branch'
            and row.get('work_ref') == work_ref
            and (not _reclaimed_and_accepted(row) or rid in declared
                 or (row.get('owner') == owner and row.get('policy_digest') == policy_digest))}
    ids = sorted(live)
    scope_complete = approved is not None and declared == live.keys()
    all_accepted = scope_complete and all(_reclaimed_and_accepted(row) for row in live.values())
    result = {'work_ref': work_ref, 'owner': owner, 'policy_digest': policy_digest,
              'resource_ids': ids, 'approved_resource_ids': approved,
              'scope_complete': scope_complete, 'all_accepted': all_accepted,
              'closed': scope_complete and all_accepted}
    if not ids and approved is None:
        result.update(status='absent', constraint_applicable=False)
    elif any(_process_unknown(row) for row in live.values()):
        result.update(status='unknown', constraint_applicable=True)
    elif result['closed']:
        result.update(status='released', constraint_applicable=False)
    else:
        result.update(status='held', constraint_applicable=True)
    return result


def _reclaimed_and_accepted(row):
    return row.get('accepted') is True and row.get('state') == 'reclaimed'


def _approved_ids(state, work_ref, policy_digest):
    """精确 policy 代的顶层 work_resources[work_ref]；缺条目返回 None（不冒批准）。"""
    from .resource_policy import selected_policy
    try:
        policy = selected_policy(state, policy_digest)
    except ValueError:
        return None
    work = policy.get('work_resources')
    if not isinstance(work, dict) or work_ref not in work:
        return None
    ids = work[work_ref]
    return list(ids) if isinstance(ids, list) else None


def _process_unknown(row):
    process = row.get('process')
    if not isinstance(process, dict):
        return False
    return process.get('occupancy') not in ('released', 'released_failed')


def terminal_links(state, rows):
    from .resource_exit import ALLOCATION, COPY_MODE, TERMINAL_AXIS
    from .work_fact import apply_fact


    terminals = {record['document']['work_ref']: record
                 for record in state['data'].get('lifecycle_receipts', ())
                 if record['document']['axis'] == TERMINAL_AXIS}
    linked = set()
    for row in rows.values():
        if row.get('kind') == 'branch':
            continue
        record = terminals.get(row['work_ref'])
        if record is None or row.get('exit_mode') == COPY_MODE:
            continue
        obs = record['document']['observation']
        if obs['policy_digest'] != row.get('policy_digest') or obs['owner'] != row.get('owner'):
            continue
        if row.get('kind') == 'owned_empty_dir':
            status = work_resource_status(state, row['work_ref'], obs['owner'], obs['policy_digest'])
            if not status['scope_complete'] or row['resource_id'] not in status['resource_ids']:
                row.pop('work_terminal', None)
                continue
        elif ALLOCATION not in row:
            continue
        row['work_terminal'] = {'record_digest': record['record_digest'], 'ref': obs['terminal_ref'],
                                'disposition': obs['disposition'], 'successor': obs['successor']}
        linked.add(row['work_ref'])
    for work, record in terminals.items():
        obs = record['document']['observation']
        if work not in linked and _approved_ids(state, work, obs['policy_digest']) == []:
            status = work_resource_status(state, work, obs['owner'], obs['policy_digest'])
            if status['scope_complete'] and status['resource_ids'] == []:
                linked.add(work)
        constraint = 'resource:binding:' + work
        if work not in linked or any(fact.get('constraint_id') == constraint for fact in state.get('work_facts', ())):
            apply_fact(state, {'work_ref': work, 'semantic_key': 'resource-binding',
                'disposition': 'completed' if work in linked else 'retained_constraint',
                'constraint_id': constraint, 'constraint_applicable': work not in linked,
                'owner': obs['owner'], 'evidence_refs': [obs['terminal_ref']],
                'next_action': 'resource_binding_unknown: verify exact allocation or promotion',
                'recheck_condition': 'same WorkRef, owner and policy-bound resource generation'},
                terminal_revision=state['revision'])
    return bool(terminals.keys() - linked)
