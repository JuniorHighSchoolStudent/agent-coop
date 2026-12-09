"""Roadmap 状态投影：同 revision 由既有事实/历史/收据纯推导。

范围：读取最新 roadmap_binding 收据，把每个批准项映射到既有 work_ref 的实际
接收事实，产出 `roadmap-summary/1` 与具名下一步。纯函数、绝不 IO，不写业务
接收，也不新增状态文件或第二台账。

判定（严格）：
- full_item 仅当该 work_ref 有精确 completed 终态、实际资源接收依据且无未闭
  阻断时才是 `accepted`；exit_code=0、空 current、任意 acceptance_evidence_digest
  字符串都不构成完整接收。
- bounded_component 最多 `component_accepted`，绝不冒整 slice 接收。
- 缺收据为 `unknown`；有收据未接收为 `pending`，仅当依赖全部 `accepted` 才 `ready`。
- 非 resource 的真实 completed stage/work 为 `awaiting_independent_acceptance`，
  保留真实证据/owner，但绝不在无独立业务接收时 `accepted`。
- 无绑定为 `unbound`。

维护：投影判定单一 owner；不承担发布、不写盘、不调用 controller。
状态：候选实现，等待独立审核与宿主定向测试。来源：B 合同。
"""
from . import roadmap_binding
from .work_fact import EXIT_DISPOSITIONS
from .work_item import _receipt, exit_ready

SUMMARY_SCHEMA = 'roadmap-summary/1'
ITEM_SCHEMA = 'roadmap-summary-item/1'
_BUSINESS_KEYS = frozenset(('work-item', 'resource-binding'))


def _revision_of(item):
    value = item.get('terminal_revision')
    return value if type(value) is int else -1


def _terminal(state, work):
    best = None
    for item in state.get('history_index') or []:
        if item.get('work_ref') != work:
            continue
        if item.get('disposition') not in EXIT_DISPOSITIONS:
            continue
        if best is None or _revision_of(item) > _revision_of(best):
            best = item
    return best


def _completion(state, work):
    """同 revision 的真实 completed 进展：history/work fact，或显式 steps。"""
    terminal = _terminal(state, work)
    if terminal is not None and terminal.get('disposition') == 'completed':
        return terminal
    for item in state.get('work_facts') or []:
        if item.get('work_ref') == work and item.get('disposition') == 'completed':
            return item
    for step in state.get('steps') or []:
        if step.get('status') != 'done':
            continue
        if work in (step.get('name'), f'step:{step.get("name")}'):
            return {'work_ref': work, 'owner': 'unknown', 'evidence_refs': []}
    return None


def _blocked(state, work):
    for item in state.get('work_facts') or []:
        if item.get('work_ref') != work or item.get('semantic_key') in _BUSINESS_KEYS:
            continue
        if (item.get('disposition') == 'retained_constraint'
                and item.get('constraint_applicable') is not False):
            return True
        if (item.get('finding_id') and item.get('closed') is not True
                and item.get('disposition') == 'open_obligation'):
            return True
    return False


def _accepted(state, work):
    terminal = _terminal(state, work)
    if terminal is None or terminal.get('disposition') != 'completed':
        return False
    return exit_ready(state, {'work_ref': work}, terminal)


def _base_status(state, work, coverage):
    receipt = _receipt(state, work)
    if receipt is not None:
        if _blocked(state, work):
            return 'blocked'
        if _accepted(state, work):
            return 'component_accepted' if coverage == 'bounded_component' else 'accepted'
        return 'pending'
    if _completion(state, work) is None:
        return 'unknown'
    if _blocked(state, work):
        return 'blocked'
    return 'awaiting_independent_acceptance'


def _next_action(status, item):
    if status == 'accepted':
        return None
    work = item['work_ref']
    if status == 'component_accepted':
        return f'complete remaining slice scope for {work}'
    if status == 'unknown':
        return f'read or record trusted current facts for {work}; seek independent acceptance'
    if status == 'unbound':
        return f'bind roadmap item {item["roadmap_item_id"]} to accepted work'
    if status == 'blocked':
        return f'clear open obligation for {work}'
    if status == 'awaiting_independent_acceptance':
        return f'await independent acceptance of {work}'
    if status == 'ready':
        return f'begin {work}'
    return f'await acceptance of {work}'


def _owner(receipt, progress, fallback):
    observation = receipt.get('observation') or {}
    owner = observation.get('owner')
    if not isinstance(owner, str) or not owner:
        owner = (progress or {}).get('owner')
    if not isinstance(owner, str) or not owner or owner == 'unknown':
        owner = fallback
    return owner if isinstance(owner, str) and owner else 'unknown'


def _project(state, items, binding_owner):
    statuses = {item['roadmap_item_id']: _base_status(
        state, item['work_ref'], item['coverage']) for item in items}
    accepted = {key for key, value in statuses.items() if value == 'accepted'}
    for _ in range(len(items) + 1):
        grown = False
        for item in items:
            key = item['roadmap_item_id']
            if statuses[key] != 'pending':
                continue
            if all(dep in accepted for dep in item['depends_on']):
                statuses[key] = 'ready'
                grown = True
        if not grown:
            break
    projected = []
    for item in items:
        work = item['work_ref']
        receipt = _receipt(state, work) or {}
        progress = _completion(state, work)
        status = statuses[item['roadmap_item_id']]
        evidence = list(receipt.get('evidence_refs') or [])
        if not evidence and progress is not None:
            evidence = list(progress.get('evidence_refs') or [])
        projected.append({
            'schema': ITEM_SCHEMA,
            'roadmap_item_id': item['roadmap_item_id'],
            'work_ref': work,
            'requirement': item['requirement'],
            'depends_on': list(item['depends_on']),
            'coverage': item['coverage'],
            'status': status,
            'owner': _owner(receipt, progress, binding_owner),
            'evidence_refs': evidence,
            'blocked': status == 'blocked',
            'next_action': _next_action(status, item),
        })
    return projected


def build_summary(state):
    """未配置且无绑定时返回 None，保持旧根发布体不变。"""
    binding = roadmap_binding.latest_binding(state)
    configured = (state.get('config') or {}).get('roadmap_authority_ref') is not None
    if not configured and binding is None:
        return None
    base = {
        'schema': SUMMARY_SCHEMA, 'revision': state['revision'],
        'config_digest': state['config_digest'],
    }
    if binding is None:
        return dict(base, status='unbound', roadmap_ref=None, owner=None, items=[])
    observation = binding['observation']
    items = _project(state, observation['items'], observation['owner'])
    return dict(
        base, status='ok', roadmap_ref=observation['roadmap_ref'],
        owner=observation['owner'], items=items)


def next_actions(summary):
    """当前层与恢复层共用的具名下一步。"""
    return [
        {'work_ref': item['work_ref'], 'owner': item['owner'],
         'next_action': item['next_action']}
        for item in summary.get('items') or []
        if item.get('next_action')
    ]
