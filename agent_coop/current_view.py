"""同一 Store revision 的当前层与恢复投影。

范围：由一次纯函数产出当前层、恢复层和 STATUS 正文。历史层由 history_view 提供。
维护：Store.publish 单写这些投影文件。本模块不写盘。
状态：候选，未执行，未接收。来源：design §7.6、§7.8，验收 46 与 51 的义务层。
"""
from . import roadmap_view
from .dispatch_block import blocker_count, dispatch_blocks, writer_verdict
from .history_view import (
    _invalid_tickets, bind_evidence, build_history, revisions_touching,
    unaccepted_findings, paginate_history,
)
from .publication import FILE_NAMES, publication_of, response_for
from .work_fact import (
    EXIT_DISPOSITIONS, MAX_PROMPT_TEXT, apply_fact, collect_facts, dumps,
    projection_sha256, reconcile_facts,
)

ADVISORY_KEYS = frozenset(('heartbeat', 'suggestion'))


def _layer(facts):
    current = []
    advisory = []
    for fact in facts:
        exited = fact.get('disposition') in EXIT_DISPOSITIONS
        if fact.get('semantic_key') in ADVISORY_KEYS or exited:
            advisory.append(fact)
        else:
            current.append(fact)
    return current, advisory


def _public_item(fact):
    item = {
        'work_ref': fact['work_ref'],
        'semantic_key': fact['semantic_key'],
        'disposition': fact['disposition'],
        'owner': fact.get('owner', 'unknown'),
        'finding_id': fact.get('finding_id'),
        'closed': fact.get('closed'),
        'parent_work_ref': fact.get('parent_work_ref'),
        'constraint_id': fact.get('constraint_id'),
        'constraint_applicable': fact.get('constraint_applicable'),
        'next_action': fact.get('next_action'),
        'next_due_at': fact.get('next_due_at'),
        'recheck_condition': fact.get('recheck_condition'),
        'observed_at': fact.get('observed_at'),
        'freshness': fact.get('freshness') or 'unknown',
        'evidence_refs': list(fact.get('evidence_refs') or []),
        'obligations_accepted': list(fact.get('obligations_accepted') or []),
    }
    if fact.get('ticket_id'):
        item['ticket_id'] = fact['ticket_id']
        item['ticket_status'] = fact.get('ticket_status')
    if fact.get('descriptor') is not None:
        item['descriptor'] = fact['descriptor']
    return item


def _valid_ticket_ids(items):
    return list(dict.fromkeys(item['ticket_id'] for item in items
                             if item.get('ticket_id')
                             and item.get('ticket_status') == 'valid'
                             and item.get('freshness') not in ('stale', 'unknown',
                                                               'reconciliation_required')))


def successor_prompt(state, items, history_count, invalid_count, repeats):
    config = state.get('config') or {}
    project_id = config.get('project_id')
    findings = [
        item['finding_id'] for item in items
        if item.get('finding_id') and item.get('closed') is not True
    ]
    constraints = [
        item['constraint_id'] for item in items if item.get('constraint_id')]
    return {
        'schema': 'agent-coop-successor-prompt/1',
        'revision': state['revision'],
        'config_digest': state['config_digest'],
        'project_id': project_id if isinstance(project_id, str) else 'unknown',
        'work_refs': list(dict.fromkeys(item['work_ref'] for item in items)),
        'open_finding_ids': findings,
        'constraint_ids': constraints,
        'valid_ticket_ids': _valid_ticket_ids(items),
        'history_count': history_count,
        'invalid_ticket_count': invalid_count,
        'collapsed_repeats': repeats,
    }


def bounded_error(error):
    if error is None:
        return None
    if isinstance(error, str) and len(error) <= MAX_PROMPT_TEXT and '\n' not in error:
        return error
    if not isinstance(error, str):
        return {'status': 'omitted', 'length': None, 'sha256': None}
    return {
        'status': 'omitted',
        'length': len(error),
        'sha256': projection_sha256(error),
    }


def build_current(state, items, prompt, blocks, close_blocked):
    return {
        'schema': 'agent-coop-current-view/1',
        'revision': state['revision'],
        'phase': state['phase'],
        'paused': state['paused'],
        'config': state.get('config') or {},
        'config_digest': state['config_digest'],
        'current_step': state.get('current_step'),
        'error': bounded_error(state.get('error')),
        'publication': 'ok',
        'writer_verdict': writer_verdict(state),
        'dispatch_blocks': blocks,
        'current_blocker_count': blocker_count(items, blocks),
        'current_items': items,
        'open_findings': prompt['open_finding_ids'],
        'active_constraints': prompt['constraint_ids'],
        'valid_ticket_ids': prompt['valid_ticket_ids'],
        'successor_prompt': prompt,
        'close_blocked': close_blocked,
        'history_ref': FILE_NAMES['history'],
        'recovery_ref': FILE_NAMES['recovery'],
        'next_actions': [
            {
                'work_ref': item['work_ref'],
                'owner': item['owner'],
                'next_action': item.get('next_action'),
                'next_due_at': item.get('next_due_at'),
                'recheck_condition': item.get('recheck_condition'),
            }
            for item in items
        ],
    }


def _unknown_text(value):
    if not isinstance(value, str) or not value or len(value) > MAX_PROMPT_TEXT:
        return 'unknown'
    return value


def build_recovery(state, current):
    prompt = current['successor_prompt']
    recovery = {
        'schema': 'agent-coop-recovery-view/1',
        'revision': state['revision'],
        'config_digest': state['config_digest'],
        'publication': 'ok',
        'resume_authority': 'projection_only',
        'reconcile_implemented': False,
        'native_session_resume': 'unsupported',
        'continuation': 'new_session_continuation',
        'phase': state['phase'],
        'error': bounded_error(state.get('error')),
        'paused': state['paused'],
        'writer_verdict': current['writer_verdict'],
        'head': _unknown_text(state.get('head')),
        'input_digest': _unknown_text(state.get('input_digest')),
        'current_work_refs': list(prompt['work_refs']),
        'open_finding_ids': list(prompt['open_finding_ids']),
        'applicable_constraint_ids': list(prompt['constraint_ids']),
        'valid_ticket_ids': list(prompt['valid_ticket_ids']),
        'next_actions': list(current['next_actions']),
        'dispatch_blocks': list(current['dispatch_blocks']),
        'invalid_ticket_count': prompt['invalid_ticket_count'],
        'history_count': prompt['history_count'],
    }
    if (state.get('config') or {}).get('runtime_policy') is not None:
        recovery['resume_authority'] = 'runner_preflight_required'
        recovery['continuation'] = 'committed_stage_continuation'
    return recovery


def status_text(current):
    error = current.get('error')
    if error is None:
        error_line = 'error: None'
    elif isinstance(error, dict):
        error_line = 'error: omitted'
    else:
        error_line = f'error: {error}'
    lines = [
        f'revision: {current["revision"]}',
        f'phase: {current["phase"]}',
        f'paused: {current["paused"]}',
        f'current_step: {current["current_step"]}',
        error_line,
        f'publication: {current["publication"]}',
        f'current_blocker_count: {current["current_blocker_count"]}',
        f'writer_verdict: {current["writer_verdict"]}',
        f'history_ref: {current["history_ref"]}',
        f'recovery_ref: {current["recovery_ref"]}',
    ]
    for item in current['current_items']:
        lines.append(f'current {item["work_ref"]}: {item["disposition"]}')
    for block in current['dispatch_blocks']:
        lines.append(f'block: {block}')
    return '\n'.join(lines) + '\n'


def _goal_summary(state, head=None):
    """纯派生已提交 Goal 收据摘要；不 IO、不建第六文件；无 Goal 返回 None。

    经原 LC ``_load_rows`` 复算完整信封后取每 Goal 最新行；损坏无法复算且确有
    Goal 行时失败关闭为 ``status=unknown``，绝不伪装「无记录」回退。有 scope 的
    条目按传入 head 派生 binding_superseded；head 坏/项目不符时只标 unknown/False。
    """
    from . import goal_scope
    raw = (state.get('data') or {}).get('lifecycle_receipts') or []
    present = isinstance(raw, list) and any(
        isinstance(row, dict) and isinstance(row.get('document'), dict)
        and row['document'].get('axis') == goal_scope.AXIS for row in raw)
    if not present:
        return None
    try:
        goal_ids = []
        for row in goal_scope.goal_rows(state):
            goal_id = row['document']['observation']['goal_id']
            if goal_id not in goal_ids:
                goal_ids.append(goal_id)
        goals = []
        for goal_id in goal_ids:
            row = goal_scope.latest_row(state, goal_id)
            observation = row['document']['observation']
            scope = observation.get('scope')
            entry = {
                'goal_id': goal_id,
                'operation': observation['operation'],
                'record_digest': row['record_digest'],
                'store_revision': row['store_revision'],
                'scope_digest': None if scope is None else scope['scope_digest'],
                'work_refs': [] if scope is None else [
                    work['work_ref'] for work in scope.get('work_scopes') or []]}
            if scope is not None:
                aligned = head is not None and head['project_id'] == scope['project_id']
                entry['binding_superseded'] = bool(
                    aligned and scope['binding_digest'] != head['binding_digest'])
                if not aligned:
                    entry['status'] = 'unknown'
            goals.append(entry)
    except (ValueError, KeyError, TypeError):
        return {'revision': state['revision'], 'goals': [], 'status': 'unknown'}
    if not goal_ids:
        return None
    return {'revision': state['revision'], 'goals': goals}


def _pin_only(state):
    """同 loaded revision 派生 pin-only held/pending 与最近退出依据（纯读）。"""
    from . import project_pin_reservation
    data = state.get('data') or {}
    receipts, claims = data.get('lifecycle_receipts') or [], data.get('claims') or []
    if not isinstance(receipts, list) or not isinstance(claims, list):
        return None
    axis = project_pin_reservation.AXIS
    relevant = [row for row in receipts if isinstance(row, dict)
                and isinstance(row.get('document'), dict)
                and row['document'].get('axis') == axis]
    if not relevant:
        return None
    held = [
        {'claim_id': claim.get('claim_id'), 'epoch': claim.get('epoch'),
         'work_ref': claim.get('work_ref')}
        for claim in claims if isinstance(claim, dict)
        and claim.get('occupancy') == 'held'
        and str(claim.get('idempotency_key') or '').startswith(
            project_pin_reservation.CLAIM_KEY_PREFIX)]
    released, pending, last_exit = set(), [], None
    for row in relevant:
        observation = row['document'].get('observation') or {}
        attempt = observation.get('attempt_id')
        if observation.get('operation') == 'release':
            released.add(attempt)
            last_exit = {'record_digest': row.get('record_digest'),
                         'reason': observation.get('reason'),
                         'store_revision': row.get('store_revision')}
        elif observation.get('operation') == 'reserve':
            pending.append({'record_digest': row.get('record_digest'),
                            'work_ref': row['document'].get('work_ref'),
                            'attempt_id': attempt})
    pending = [item for item in pending if item['attempt_id'] not in released]
    return {'held': held, 'pending': pending, 'last_exit': last_exit}


def _goal_holding(summary):
    """由已提交 Goal 摘要派生结构性扣留判定；无 Goal/机制未启用返回 None。

    只读摘要既有字段：顶层 status=unknown、任一条目 status=unknown 或
    binding_superseded=True 时返回 {unknown, blocked}；否则 None。blocked 为可辨认
    的受影响 WorkRef 集合，无法辨认时为空集（由调用方按全局未知扣留）。
    """
    if not isinstance(summary, dict):
        return None
    goals = [goal for goal in summary.get('goals') or []
             if isinstance(goal, dict)]
    unknown = summary.get('status') == 'unknown'
    blocked = set()
    for goal in goals:
        if goal.get('status') == 'unknown':
            unknown = True
        if goal.get('status') == 'unknown' or goal.get('binding_superseded') is True:
            blocked.update(goal.get('work_refs') or [])
    if not unknown and not blocked:
        return None
    return {'unknown': unknown, 'blocked': blocked}


def _withhold_goal_actions(current, recovery, summary):
    """纯扣留相依 Goal 的 WorkRef 新动作并清空后继提示；保留只读/对账/终态。

    可辨认受影响 scope 时只裁掉这些 WorkRef；无法辨认时扣留全部新动作。仅改已
    构建的投影正文，不写盘、不改 state、不另选 head。
    """
    holding = _goal_holding(summary)
    if holding is None:
        return
    blocked = holding['blocked']
    for body in (current, recovery):
        if holding['unknown'] and not blocked:
            body['next_actions'] = []
        elif blocked:
            body['next_actions'] = [
                action for action in body.get('next_actions') or []
                if action.get('work_ref') not in blocked]
    current['successor_prompt'] = None
    if 'successor_prompt' in recovery:
        recovery['successor_prompt'] = None


def build_projection(state):
    """由同一快照产出三层视图。不写文件，不改 state。"""
    import copy
    from . import project_binding_successor
    state = copy.deepcopy(state)
    head = project_binding_successor.project_binding_head(state)
    reconcile_facts(state)
    facts, repeats = collect_facts(state)
    current_facts, advisory = _layer(facts)
    items = [_public_item(fact) for fact in current_facts]
    sources = list(current_facts) + list(advisory)
    sources.extend(state.get('history_index') or [])
    invalid = _invalid_tickets(sources)
    history = build_history(
        state, advisory, state.get('history_index') or [], items, invalid)
    close_blocked = bool(unaccepted_findings(history['items'], items))
    prompt = successor_prompt(
        state, items, len(history['items']), len(invalid), repeats)
    current = build_current(
        state, items, prompt, dispatch_blocks(state), close_blocked)
    summary = roadmap_view.build_summary(state)
    if summary is not None:
        current['next_actions'] = list(current['next_actions']) + roadmap_view.next_actions(summary)
    recovery = build_recovery(state, current)
    if summary is not None:
        recovery['roadmap_summary'] = summary
    if head is not None:
        current['project_bindings'] = head
        current['project_binding_head'] = head
        recovery['project_bindings'] = head
        recovery['project_binding_head'] = head
    goal_view = _goal_summary(state, head)
    if goal_view is not None:
        current['goal_summary'] = goal_view
        recovery['goal_summary'] = goal_view
        _withhold_goal_actions(current, recovery, goal_view)
    from . import pipeline_acceptance_lifecycle as pipeline_view
    pipeline_summary = pipeline_view.current_summary(state)
    if pipeline_summary is not None:
        current['pipeline_acceptance'] = pipeline_summary
        recovery['pipeline_acceptance'] = pipeline_summary
        pipeline_view.withhold_actions(current, recovery, pipeline_summary)
    pin_only = _pin_only(state)
    if pin_only is not None:
        current['pin_only'] = pin_only
        recovery['pin_only'] = dict(pin_only)
    return {
        'current': current,
        'history': paginate_history(state, history),
        'recovery': recovery,
        'status_text': status_text(current),
    }
