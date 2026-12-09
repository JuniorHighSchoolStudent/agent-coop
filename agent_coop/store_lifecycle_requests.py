"""生命周期收据请求与应用层：请求构造、提交编排与同事务逐轴写入。

范围：只做请求构造、提交重试与 _apply 执行；信封与派生仍归 store_lifecycle。
维护：本模块是收据请求构造、提交与应用的唯一 owner；Store 只保留薄门面。
状态：候选实现，等待独立审核。来源：B 合同与已冻结测试。
"""
import copy
import hashlib
from pathlib import Path

from agent_coop import (
    goal_authorization, goal_scope, lifecycle_axes, project_binding_successor,
    roadmap_binding, roadmap_successor, store_lifecycle as core)
from agent_coop.authority_guard import ConfigError
from agent_coop.lifecycle_axes import refs as _refs, text as _text
from agent_coop.resource_exit_scope import lifecycle_budget_event
from agent_coop.store import canonical_digest
from agent_coop.store_transactions import (
    classify_managed_write, mutate_managed_transaction)
from agent_coop.store_lifecycle import (
    COLLECTION, OBSERVATION_KEYS, REQUEST_SCHEMA, _PROJECT_PIN_AXES,
    _project_pin_module)


def _apply(state, next_revision, request, request_digest, document,
           expected_revision, precondition=None, controller_check=None,
           store=None):
    """分类并条件追加；precondition 在同一事务载入的行上先于分类否决。"""
    data, rows, by_key, by_id = core._load_rows(state)
    if precondition is not None and not precondition(rows):
        return False, None
    idem = by_key.get(request['idempotency_key'])
    identity = by_id.get(document['receipt_id'])
    proposed = None if identity is None else core._proposed(identity, document)
    kind = classify_managed_write(
        idempotency_match=idem, identity_match=identity,
        request_digest=request_digest, proposed_record_digest=proposed,
        expected_revision=expected_revision, loaded_revision=state['revision'])
    if kind['outcome'] != 'proceed':
        return False, core._project(kind, idem, identity, request_digest, state)
    conflict = None
    if document['axis'] in lifecycle_axes.PROJECT_AXES:
        conflict = lifecycle_axes.apply_project_axis(
            state, next_revision, request, controller_check, store, document)
    elif document['axis'] in _PROJECT_PIN_AXES:
        module = _project_pin_module(document['axis'])
        if document['axis'] == 'project_pin_authority':
            module.authorize_receipt(
                state, document, request, controller_check, store=store)
        else:
            conflict = module.apply_receipt(
                state, next_revision, document, request, controller_check,
                store=store)
    elif lifecycle_axes.is_special(document['axis']):
        conflict = lifecycle_axes.apply(
            state, rows, document, request, request_digest, controller_check,
            expected_revision, store)
    elif document['axis'] == lifecycle_axes.PIPELINE_AXIS:
        lifecycle_axes.authorize_pipeline(
            state, document, request, controller_check, expected_revision,
            store)
    elif document['axis'] == project_binding_successor.AXIS:
        conflict = project_binding_successor.apply_successor(
            state, next_revision, request, controller_check, store=store)
    else:
        for module in (roadmap_binding, roadmap_successor, goal_authorization):
            if document['axis'] == module.AXIS:
                module.authorize_receipt(
                    state, document, request, controller_check, store=store)
    if conflict is not None:
        return False, core._result(
            'conflict', conflict, None, request_digest, state['revision'])
    envelope = core._envelope(
        document, request['idempotency_key'], request_digest, next_revision)
    rows.append(envelope)
    if COLLECTION not in data:
        data[COLLECTION] = rows
    if (document['axis'] not in (
            lifecycle_axes.HISTORY_AXIS, roadmap_binding.AXIS,
            roadmap_successor.AXIS, goal_scope.AXIS)
            and document['axis'] not in _PROJECT_PIN_AXES
            and document['axis'] not in lifecycle_axes.PROJECT_AXES
            and document['axis'] not in (
                'project_pin_probe', project_binding_successor.AXIS,
                lifecycle_axes.PIPELINE_AXIS)):
        core.apply_fact(state, core._derive_fact(document))
    return True, core._result(
        'appended', 'appended', envelope['record_digest'], request_digest,
        next_revision)


def apply_receipt_in_state(store, state, next_revision, request,
                           controller_check=None):
    """C4 同事务薄转调；实现在 lifecycle_axes，复用本模块原 classifier/信封。"""
    return lifecycle_axes.apply_receipt_in_state(
        store, state, next_revision, request, controller_check)


def _make_request(axis, receipt_id, idempotency_key, work_ref, source,
                  observation, evidence_refs=None):
    return {
        'schema': REQUEST_SCHEMA, 'idempotency_key': idempotency_key,
        'receipt_id': receipt_id, 'work_ref': work_ref, 'axis': axis,
        'source': source, 'parent_work_ref': None,
        'evidence_refs': _refs(evidence_refs if evidence_refs is not None else []),
        'observation': lifecycle_axes.normalize_observation(
            {key: observation.get(key) for key in OBSERVATION_KEYS})}


def invoke_process_request(session_id, role, exit_code=None):
    _text(session_id)
    _text(role)
    if exit_code is not None and type(exit_code) is not int:
        exit_code = None
    receipt = f'invoke:{session_id}'
    return _make_request(
        'process', receipt, receipt, f'step:{role}', 'runtime.invoke',
        {'exit_code': exit_code})


def verification_request(role, passed, *, evidence_refs=None):
    _text(role)
    if type(passed) is not bool:
        raise ConfigError('type_invalid')
    refs = _refs(evidence_refs if evidence_refs is not None else [])
    outcome = 'passed' if passed else 'failed'
    receipt = f'verification:{role}:{outcome}:{canonical_digest(refs)}'
    return _make_request(
        'verification', receipt, receipt, f'step:{role}', 'runtime.verify',
        {'verification_passed': passed}, refs)


def feature_delivery_request(workspace):
    path = Path(workspace) / 'feature.py'
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    evidence = {'path': 'workspace/feature.py', 'sha256': sha}
    receipt = f'delivery:implement:{sha}'
    return _make_request(
        'delivery', receipt, receipt, 'step:implement', 'runtime.implement',
        {'evidence': evidence})


def _has_process(rows, work_ref, after_revision=0):
    return any(row['document']['axis'] == 'process'
               and row['document']['work_ref'] == work_ref
               and row['store_revision'] > after_revision for row in rows)


def _failure_episode(state, step, rows):
    """失败身份取阶段终态；已核恢复消费划定本次 process 覆盖边界。"""
    entries = [item for item in state['steps'] if item['name'] == step]
    if len(entries) != 1 or entries[0]['status'] != 'failed':
        raise ConfigError('failed_step_required')
    terminal = entries[0].get('terminal_revision')
    if type(terminal) is not int or not 0 < terminal <= state['revision']:
        raise ConfigError('failed_revision_invalid')
    from agent_coop.project_execution_contracts import RECOVERY_CONSUME_OPERATIONS
    floor = 0
    for row in rows:
        document = row['document']
        observation = document['observation']
        if (document['axis'] == 'project_execution'
                and document['work_ref'] == f'step:{step}'
                and observation.get('operation') in RECOVERY_CONSUME_OPERATIONS
                and observation.get('action') == 'consume'
                and row['store_revision'] < terminal):
            floor = max(floor, row['store_revision'])
    return terminal, floor


def _written(result):
    if result.get('decision') == 'conflict':
        raise ValueError(result.get('code'))
    return result


def record_unobserved_process_failure(store, step):
    """本次失败无当前 process 时记 unknown；旧已恢复记录不遮住新失败。"""
    _text(step)
    work_ref = f'step:{step}'

    def apply(state, next_revision):
        revision = state['revision']
        _data, rows, _by_key, _by_id = core._load_rows(state)
        terminal, floor = _failure_episode(state, step, rows)
        receipt = f'runner-fail:{step}:{terminal}'
        request = _make_request(
            'process', receipt, receipt, work_ref, 'runner.fail',
            {'exit_code': None})
        document = core._validate_request(request, revision)
        return _apply(
            state, next_revision, request, canonical_digest(request),
            document, revision,
            precondition=lambda rows: not _has_process(rows, work_ref, floor))

    result = mutate_managed_transaction(store, apply)
    if result is None:
        return None
    return copy.deepcopy(_written(result))


def _requires_binding(request):
    if not isinstance(request, dict):
        return False
    axis = request.get('axis')
    return (lifecycle_axes.requires_binding(axis)
            or axis == lifecycle_axes.PIPELINE_AXIS
            or axis in lifecycle_axes.PROJECT_AXES
            or axis in _PROJECT_PIN_AXES
            or axis in (roadmap_binding.AXIS, roadmap_successor.AXIS,
                        goal_scope.AXIS))


def _submit_once(store, request, expected_revision, controller_check):
    result = store.append_lifecycle_receipt(
        request, expected_revision=expected_revision,
        controller_check=controller_check)
    if result.get('decision') == 'conflict':
        raise ValueError(result.get('code'))
    return result


def submit_lifecycle_receipt(store, request, *, expected_revision=None,
                             controller_check=None):
    """提交生命周期收据。

    终态/工作项/roadmap 绑定 axis 必须显式 ``expected_revision`` 与受信 controller，
    且严格用传入 revision、不重读不重试；旧 axis 不传时保留原「读最新 revision」
    兼容行为，显式传入时同样严格不重试。
    """
    if _requires_binding(request):
        if expected_revision is None:
            raise ValueError('expected_revision required')
        if not callable(controller_check):
            raise ValueError('trusted resource controller required')
        return _submit_once(store, request, expected_revision, controller_check)
    if expected_revision is not None:
        return _submit_once(store, request, expected_revision, controller_check)
    for attempt in (0, 1):
        expected = store.read()['revision']
        result = store.append_lifecycle_receipt(
            request, expected_revision=expected)
        if result.get('code') == 'revision_conflict' and attempt == 0:
            continue
        if result.get('decision') == 'conflict':
            raise ValueError(result.get('code'))
        return result
    raise ValueError('revision_conflict')


def append_lifecycle_receipt_transaction(store, request, *,
                                         expected_revision, controller_check=None):
    document = core._validate_request(request, expected_revision)
    request_digest = canonical_digest(request)

    def apply(state, next_revision):
        return _apply(
            state, next_revision, request, request_digest, document,
            expected_revision, controller_check=controller_check, store=store)

    if document['axis'] == project_binding_successor.AXIS:
        return copy.deepcopy(mutate_managed_transaction(
            store, apply, existing_only=True))
    if (document['axis'] == lifecycle_axes.HISTORY_AXIS
            and core._history_record_exists(store, request, document)):
        return copy.deepcopy(mutate_managed_transaction(store, apply))
    if document['axis'] in (roadmap_binding.AXIS, roadmap_successor.AXIS,
                            goal_scope.AXIS, lifecycle_axes.PIPELINE_AXIS,
                            lifecycle_axes.WORK_DISPATCH_AXIS,
                            lifecycle_axes.PROJECT_EXECUTION_AXIS):
        return copy.deepcopy(mutate_managed_transaction(store, apply))

    budget_event = lifecycle_budget_event(store.read(), document, request_digest)
    if budget_event is None:
        return copy.deepcopy(mutate_managed_transaction(store, apply))

    from .resource_control import action_scope
    from .resource_policy import selected_policy
    from .resource_runtime_budget import authorized
    from .store_transactions import _mutate_managed_unlocked

    with action_scope(store):
        state = store.read()
        policy = selected_policy(state, budget_event['payload']['policy_digest'])
        authorized(store, budget_event, policy, state=state)
        return copy.deepcopy(_mutate_managed_unlocked(store, apply))
