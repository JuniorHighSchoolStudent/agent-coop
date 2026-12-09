"""结构性派发阻断与计数。

范围：unknown writer、reconciliation_required、publication_pending 与无 finding 时的 blocked/closing
维护：纯函数；当前投影与 publication 扣留后继 prompt 时共用这一处。
状态：候选，未接收；模拟执行见准确交付。来源：design §7.6 与 950de59a。
"""

STRUCTURAL_BLOCKS = frozenset((
    'unknown_writer', 'reconciliation_required', 'publication_pending',
))

PHASES = frozenset((
    'ready', 'running', 'paused', 'complete',
    'closing', 'blocked', 'reconciliation_required',
))


def _running(state):
    if state.get('current_step') is not None:
        return True
    return any(
        step.get('status') == 'running' for step in state.get('steps') or ())


def _valid_steps(state):
    """运行字段的最小读取边界；缺席/坏项不能折成健康空集合。"""
    from .stage_state import STAGE_STATUSES
    steps = state.get('steps')
    return (isinstance(steps, list) and all(
        isinstance(step, dict) and step.get('status') in
        STAGE_STATUSES for step in steps))


def writer_verdict(state):
    """全部精确配对释放且非非法运行态才 unbound；Hold-blocked 逻辑阶段例外。"""
    from . import reconciliation
    if not isinstance(state, dict) or not _valid_steps(state):
        return 'unknown'
    loaded = reconciliation._registry(state)
    if loaded is None:
        return 'unknown'
    for claim in loaded[0]:
        if not reconciliation._qualified_release_pair(loaded, claim):
            return 'unknown'
    if _running(state) and state.get('phase') != 'blocked':
        return 'unknown'
    return 'unbound'


def dispatch_blocks(state):
    """非 dict 与越界 phase 均 fail-closed，既有三元阻断原样保留。"""
    if not isinstance(state, dict):
        return ['unknown_writer', 'reconciliation_required']
    blocks = []
    if writer_verdict(state) == 'unknown':
        blocks.append('unknown_writer')
    phase = state.get('phase')
    if phase not in PHASES:
        blocks.append('reconciliation_required')
    if phase in ('reconciliation_required', 'blocked', 'closing'):
        blocks.append(phase)
    return blocks


def blocker_count(items, blocks):
    obligations = sum(
        1 for item in items
        if item.get('finding_id') and item.get('closed') is not True)
    structural = sum(1 for block in blocks if block in STRUCTURAL_BLOCKS)
    if obligations == 0 and ('blocked' in blocks or 'closing' in blocks):
        structural += 1
    return obligations + structural
