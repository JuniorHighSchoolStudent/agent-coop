"""Store.begin 事务体：原 publication/writer/阶段/Goal/claim 门保持，仅追加 R 门。

范围：迁出既有 ``Store.begin`` 的同一受管事务体；``Store.begin`` 仅薄委托本模块。
行为：preflight、failed/running/phase、pending、publication、roadmap、原 Goal
``require_begin``、pipeline acceptance 与 resource 回收门全部保留。对已登记正式
step，先经原 C4 ``project_execution.require_begin``/``read_registered_work``/
``permit_context`` 验证准确注册、当前 mode/Goal/C1/WorkSpec+permit+claim_id/epoch；
仅本次未消费 start 且无 native spawn/stop 的合法 formal claim 可越过 writer 门，
其它仍走原 ``writer_verdict``。通过后同一 CAS 追加标准 9 键 start LC 再
pending→running，不另开事务。
来源：已审 R 合同 §5、作者补正 b44dca06、lifecycle supplement 4fc44ccd。
"""


def begin(store, step, goal_context=None):
    """同一受管事务内的 begin；返回原资源回收结果，绝不绕过 R 后继门。"""
    from .resource_reclaim import begin as reclaim_begin

    def apply(state):
        _preflight_begin_state(store, state, step)
        _verify_begin_gates(store, state, step, goal_context)

    return reclaim_begin(store, apply)


def _preflight_begin_state(store, state, step):
    """begin 前置：failed/paused/phase/current/residual/pending/publication。"""
    from .stage_policy import preflight
    from .store import PausedError, PublicationPendingError
    from .publication import publication_of
    preflight(state)
    if any(item['status'] == 'failed' for item in state['steps']):
        raise ValueError('cannot begin with failed steps')
    if state['paused']:
        raise PausedError('paused; step not dispatched')
    if state['phase'] in ('blocked', 'reconciliation_required', 'closing'):
        raise ValueError(f'cannot begin from phase {state["phase"]}')
    if state['current_step'] is not None:
        raise ValueError(
            f'current_step {state["current_step"]} still running')
    if any(item['status'] == 'running' for item in state['steps']):
        raise ValueError('residual running step; reconcile first')
    entry = store._find_step(state, step)
    if entry['status'] != 'pending':
        raise ValueError(f'step {step} is {entry["status"]}, not pending')
    if publication_of(store.root, state['revision']) != 'ok':
        raise PublicationPendingError(
            f'publication_pending at revision {state["revision"]}; '
            'publish first')


def _verify_begin_gates(store, state, step, goal_context):
    """roadmap/Goal/formal writer/pipeline/start LC/transition 同事务顺序执行。"""
    from .dispatch_block import writer_verdict
    from . import (
        goal_authorization, pipeline_acceptance_lifecycle, roadmap_binding)
    roadmap_binding.require_current(store, state)
    goal_authorization.require_begin(store, state, step, goal_context)
    formal = _formal_start(store, state, step, goal_context)
    if formal is None:
        if writer_verdict(state) != 'unbound':
            from . import review_prepared_recovery as prepared
            if prepared.begin_context(store, state, step, goal_context) is None:
                raise ValueError('unknown_writer; reconcile before begin')
    elif not _writer_allows(state, formal['claim'], 'step:' + step):
        raise ValueError('unknown_writer; reconcile before begin')
    pipeline_acceptance_lifecycle.require_begin(
        store, state, step, goal_context)
    if formal is not None:
        _start_receipt(store, state, step, formal)
    from .stage_state import transition
    transition(state, step, 'begin')


def _formal_permit_matches(reader, state, work_ref):
    """收集与 work_ref 精确配对且 held/epoch 一致的 permit 行。"""
    matches = []
    for row in reader.project_rows(state, 'permit'):
        document = reader.document(row)
        if document.get('work_ref') != work_ref:
            continue
        observation = document['observation']
        claim = reader.claim(state, observation['claim_id'])
        if claim['occupancy'] == 'held' and claim['epoch'] == observation['epoch']:
            matches.append(row)
    return matches


def _formal_start(store, state, step, goal_context):
    """返回本次唯一合法 formal start 输入；未登记/逻辑 review_control 返回 None。"""
    from . import project_execution, project_execution_read as reader
    from . import work_dispatch, lifecycle_axes
    work_ref = 'step:' + step
    try:
        registered = work_dispatch.read_registered_work(store, state, work_ref)
    except Exception as exc:
        if exc.args and exc.args[0] == 'work_not_registered':
            return None
        raise
    derived = project_execution.require_begin(store, state, step, goal_context)
    if registered['work_spec']['execution_kind'] == 'review_control':
        return None
    if lifecycle_axes.review_group(state, work_ref) is not None:
        raise ValueError('child_review_start_via_parent_only')
    matches = _formal_permit_matches(reader, state, work_ref)
    if len(matches) != 1:
        raise ValueError('formal_permit_unproven')
    context = reader.permit_context(
        store, state, matches[0]['record_digest'], False)
    permit_document = reader.document(context['permit_record'])
    if context['work_ref'] != work_ref:
        raise ValueError('formal_permit_unproven')
    if context['start_record_digest'] is not None:
        raise ValueError('start_receipt_already_consumed')
    return {
        'permit_digest': matches[0]['record_digest'], 'claim': context['claim'],
        'source': permit_document['source'],
        'parent_work_ref': permit_document['parent_work_ref'],
        'goal_context': derived}


def _writer_allows(state, claim, work_ref):
    """仅精准放行本次 pre-spawn formal claim；其它 claim 仍须精确配对释放。"""
    from . import reconciliation
    loaded = reconciliation._registry(state)
    if loaded is None:
        return False
    claims, rows = loaded
    target = next((c for c in claims if c['claim_id'] == claim['claim_id']), None)
    if (target is None or target['work_ref'] != work_ref
            or target['occupancy'] != 'held'
            or target['start_intent'] != 'not_started'):
        return False
    if any(row.get('claim_id') == claim['claim_id'] for row in rows):
        return False
    for other in claims:
        if other['claim_id'] == claim['claim_id']:
            continue
        if not reconciliation._qualified_release_pair(loaded, other):
            return False
    return True


def _start_receipt(store, state, step, formal):
    """同 begin CAS 消费原准确 permit，追加标准 9 键 project_execution/start LC。"""
    from . import store_lifecycle
    claim = formal['claim']
    key = 'project-execution:start:%s:%s' % (
        formal['permit_digest'], claim['claim_id'])
    request = {
        'schema': 'project-execution-request/1',
        'idempotency_key': key, 'receipt_id': key,
        'work_ref': 'step:' + step, 'axis': 'project_execution',
        'source': formal['source'],
        'parent_work_ref': formal['parent_work_ref'], 'evidence_refs': [],
        'observation': {'operation': 'start',
                        'permit_record_digest': formal['permit_digest'],
                        'claim_id': claim['claim_id'], 'epoch': claim['epoch'],
                        'goal_context': formal['goal_context']}}
    dirty, result = store_lifecycle.apply_receipt_in_state(
        store, state, state['revision'] + 1, request)
    if not dirty or result.get('decision') not in ('appended', 'idempotent'):
        raise ValueError('start_receipt_unproven')