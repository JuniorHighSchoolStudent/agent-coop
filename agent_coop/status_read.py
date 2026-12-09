"""当前层读端：CLI 与 Web 共享的最小发布消费入口。

范围：按 Store revision 核对并解析已发布层；roadmap 视图在 pending 时返回自身
roadmap-summary/1 扣留体，不落 current 形状。roadmap 视图只消费已经通过
publication 校验的 recovery.roadmap_summary，并在读端复核 Roadmap/权威当前性，
未绑定/漂移/未知时扣留。
维护：唯一读端接线；投影与清单核对仍属 current_view/publication，不在本模块复制。
状态：候选实现，等待独立审核与宿主验证。来源：D 合同、B 合同 roadmap 视图。
"""
import json

from .current_view import build_projection
from .publication import FILE_NAMES, read_published, response_for
from .roadmap_view import SUMMARY_SCHEMA


def _roadmap(state, root, publication, texts):
    if publication != 'ok':
        return _empty(state, 'publication_pending')
    summary = json.loads(texts[FILE_NAMES['recovery']]).get('roadmap_summary')
    from . import roadmap_binding
    status = roadmap_binding.currentness(state, root)
    if status in ('stale', 'unknown', 'unbound'):
        return _empty(state, status)
    if summary is None:
        return _empty(state, 'unconfigured')
    return summary


def _empty(state, status):
    return {
        'schema': SUMMARY_SCHEMA, 'revision': state['revision'],
        'config_digest': state['config_digest'], 'status': status,
        'roadmap_ref': None, 'owner': None, 'items': [],
    }


def _strip_stale(state, root, texts, body):
    """动态源未绑定/漂移/未知时，从已发布 body 扣留 Roadmap 相依提示。"""
    from . import roadmap_binding
    status = roadmap_binding.currentness(state, root)
    if status not in ('stale', 'unknown', 'unbound'):
        return body
    summary = json.loads(texts[FILE_NAMES['recovery']]).get('roadmap_summary') or {}
    refs = {item.get('work_ref') for item in summary.get('items') or []}
    body = dict(body)
    body['next_actions'] = [
        action for action in body.get('next_actions') or []
        if action.get('work_ref') not in refs
    ]
    if 'successor_prompt' in body:
        body['successor_prompt'] = None
    if 'current_work_refs' in body:
        body['current_work_refs'] = []
    if 'roadmap_summary' in body:
        body['roadmap_summary'] = _empty(state, status)
    return body


def _goal_currentness(state, root, body):
    """读端核已发布 Goal 摘要的独立当前性；只扣留相依提示，不全局锁。

    current/recovery 已带同 revision Goal 摘要；此处逐 Goal 补 currentness，
    仅对 stale/unknown/revoked 的相依 WorkRef 扣留 next_actions 与后继提示，
    保留无关 Goal 可推进。动作建议仍由 Store.begin 实时门守。
    """
    summary = body.get('goal_summary')
    if not isinstance(summary, dict):
        return body
    goals = summary.get('goals')
    if not isinstance(goals, list):
        return body
    from . import goal_authorization
    blocked = set()
    annotated = []
    for entry in goals:
        if not isinstance(entry, dict):
            annotated.append(entry)
            continue
        goal = dict(entry)
        status = goal_authorization.currentness(state, root, goal.get('goal_id'))
        goal['currentness'] = status
        if status != 'ok':
            blocked.update(goal.get('work_refs') or [])
        annotated.append(goal)
    body = dict(body)
    body['goal_summary'] = dict(summary, goals=annotated)
    if summary.get('status') == 'unknown' or blocked:
        if 'successor_prompt' in body:
            body['successor_prompt'] = None
    if blocked:
        body['next_actions'] = [
            action for action in body.get('next_actions') or []
            if action.get('work_ref') not in blocked]
        if 'current_work_refs' in body:
            body['current_work_refs'] = [
                work for work in body['current_work_refs'] if work not in blocked]
    return body


def _binding_withholding(body):
    """消费已发布 head/Goal 布尔与 unknown，仅扣留相依提示；不重算 head。

    只读已发布 goal_summary：顶层 status=unknown 或任一条目 status=unknown 即结构性
    未知，binding_superseded=True 或条目 unknown 的 WorkRef 视为受影响。可辨认时只
    裁受影响 WorkRef，无法辨认时扣留全部新动作并清空后继提示。缺 project_bindings
    键不构成放行依据（不再早退），无 goal_summary 的旧根保持原样。
    """
    summary = body.get('goal_summary')
    if not isinstance(summary, dict):
        return body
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
        return body
    body = dict(body)
    if unknown and not blocked:
        body['next_actions'] = []
    else:
        body['next_actions'] = [
            action for action in body.get('next_actions') or []
            if action.get('work_ref') not in blocked]
    if 'successor_prompt' in body:
        body['successor_prompt'] = None
    if 'current_work_refs' in body and blocked:
        body['current_work_refs'] = [
            work for work in body['current_work_refs'] if work not in blocked]
    return body


def payload(root, view='current', state=None):
    """返回已发布正文；退出码由调用方按真实 Store phase 单独判定。"""
    from .store import Store
    if state is None:
        state = Store(root).read()
    publication, texts = read_published(root, state['revision'])
    if view == 'roadmap':
        return _roadmap(state, root, publication, texts)
    built = None
    if publication != 'ok' and view != 'snapshot':
        built = build_projection(state)
    published = {}
    if publication == 'ok' and view in ('current', 'history', 'recovery'):
        published[view] = json.loads(texts[FILE_NAMES[view]])
    if publication == 'ok' and view in ('current', 'recovery'):
        published[view] = _strip_stale(state, root, texts, published[view])
        published[view] = _goal_currentness(state, root, published[view])
        published[view] = _binding_withholding(published[view])
    return response_for(state, view, publication, built, published)
