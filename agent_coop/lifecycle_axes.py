"""生命周期特殊轴的单一分派 owner：terminal / work_item / history_revision。

范围：既有特殊轴的 schema 选择、observation 校验、受权执行与事实派生的分派；
不含 Store 事务、信封、分类或发布。store_lifecycle 只保留薄调用。
维护：新增或改动特殊轴时只改本模块，避免在 store_lifecycle 内堆长分支。
状态：从 store_lifecycle 原样抽出，行为保持；roadmap_binding 另由 roadmap_binding
自身 owner 校验，不并入本模块。
来源：B 合同、现有 terminal/work_item/history_revision 实现、QUALITY 500 行约束。
"""
from agent_coop.authority_guard import ConfigError
from agent_coop import history_revision
from agent_coop.resource_exit import (
    OUTCOMES, TERMINAL_AXIS, TERMINAL_REQUEST, authorize_terminal, terminal_fact)
from agent_coop.work_item import (
    AXIS as WORK_ITEM_AXIS, REQUEST_SCHEMA as WORK_ITEM_REQUEST,
    authorize_receipt as authorize_work_item,
    derive_fact as work_item_fact,
    validate_observation as validate_work_item_observation)

HISTORY_AXIS = history_revision.AXIS
TERMINAL_KEYS = frozenset({
    'disposition', 'terminal_ref', 'successor', 'owner', 'policy_digest'})
_EVIDENCE_KEYS = frozenset({'path', 'sha256'})
_HEX = frozenset('0123456789abcdef')
SPECIAL_AXES = frozenset({TERMINAL_AXIS, WORK_ITEM_AXIS, HISTORY_AXIS})
PIPELINE_AXIS = 'pipeline_acceptance'
PIPELINE_REQUEST = 'pipeline-acceptance-request/1'
GENERIC_REQUEST = 'lifecycle-receipt-request/1'
# PC2/C4 正式登记与执行两轴：只路由 schema/observation，不复制其 DTO/事务。
WORK_DISPATCH_AXIS = 'work_dispatch'
PROJECT_EXECUTION_AXIS = 'project_execution'
PROJECT_AXES = frozenset({WORK_DISPATCH_AXIS, PROJECT_EXECUTION_AXIS})
PROJECT_PIN_AXES = frozenset({'project_pin_authority', 'project_pin_reservation'})
PROJECT_PIN_SCHEMAS = {
    'project_pin_authority': 'project-pin-authority-request/1',
    'project_pin_reservation': 'project-pin-reservation-request/1',
    'project_pin_probe': 'project-pin-probe-request/1',
    'project_pin_retained': 'project-pin-retained-request/1'}


def text(value):
    if (not isinstance(value, str) or not value or len(value) > 512
            or '\n' in value or '\r' in value):
        raise ConfigError('type_invalid')
    return value


def digest(value):
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in _HEX for char in value)):
        raise ConfigError('type_invalid')
    return value


def revision(value):
    if isinstance(value, bool) or type(value) is not int:
        raise ConfigError('type_invalid')
    return value


def mapping(value, keys):
    if not isinstance(value, dict):
        raise ConfigError('type_invalid')
    if set(value) != keys:
        raise ConfigError('missing_field' if keys - set(value) else 'unknown_field')
    return value


def refs(value):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 20:
        raise ConfigError('type_invalid')
    cleaned = []
    for item in value:
        mapping(item, _EVIDENCE_KEYS)
        text(item['path'])
        digest(item['sha256'])
        cleaned.append({'path': item['path'], 'sha256': item['sha256']})
    return cleaned


OBSERVATION_KEYS = frozenset({
    'exit_code', 'evidence', 'verification_passed', 'superseded_by',
    'acceptance_evidence_digest'})


def normalize_observation(value):
    """通用四轴 observation 归一化；从 store_lifecycle 迁出的既有纯逻辑。"""
    mapping(value, OBSERVATION_KEYS)
    exit_code = value['exit_code']
    if exit_code is not None and type(exit_code) is not int:
        raise ConfigError('type_invalid')
    evidence = value['evidence']
    if evidence is not None:
        mapping(evidence, _EVIDENCE_KEYS)
        text(evidence['path'])
        digest(evidence['sha256'])
        evidence = {'path': evidence['path'], 'sha256': evidence['sha256']}
    passed = value['verification_passed']
    if passed is not None and type(passed) is not bool:
        raise ConfigError('type_invalid')
    superseded = value['superseded_by']
    if superseded is not None:
        text(superseded)
    acceptance = value['acceptance_evidence_digest']
    if acceptance is not None:
        digest(acceptance)
    return {
        'exit_code': exit_code, 'evidence': evidence,
        'verification_passed': passed, 'superseded_by': superseded,
        'acceptance_evidence_digest': acceptance}


def is_special(axis):
    return axis in SPECIAL_AXES


def is_pipeline(axis):
    return axis == PIPELINE_AXIS


def requires_binding(axis):
    return axis in SPECIAL_AXES


def schema_for(axis):
    if axis == PIPELINE_AXIS:
        return PIPELINE_REQUEST
    if axis == TERMINAL_AXIS:
        return TERMINAL_REQUEST
    if axis == WORK_ITEM_AXIS:
        return WORK_ITEM_REQUEST
    return history_revision.REQUEST_SCHEMA


def project_pin_module(axis):
    from agent_coop import (
        project_pin, project_pin_authority, project_pin_reservation,
        project_pin_retained)
    if axis == 'project_pin_probe':
        return project_pin
    if axis == 'project_pin_authority':
        return project_pin_authority
    if axis == 'project_pin_retained':
        return project_pin_retained
    return project_pin_reservation


def route_schema(axis):
    """既有/新增轴的 schema 路由单一入口；不复制分类器或信封。"""
    if axis == WORK_DISPATCH_AXIS:
        from agent_coop import work_dispatch
        return work_dispatch.REQUEST_SCHEMA
    if axis == PROJECT_EXECUTION_AXIS:
        from agent_coop import project_execution
        return project_execution.REQUEST_SCHEMA
    from agent_coop import (
        goal_scope, project_binding_successor, roadmap_binding, roadmap_successor)
    if axis == project_binding_successor.AXIS:
        return project_binding_successor.REQUEST_SCHEMA
    if axis in PROJECT_PIN_SCHEMAS:
        return PROJECT_PIN_SCHEMAS[axis]
    for module in (roadmap_binding, roadmap_successor, goal_scope):
        if axis == module.AXIS:
            return module.REQUEST_SCHEMA
    if is_special(axis) or axis == PIPELINE_AXIS:
        return schema_for(axis)
    return GENERIC_REQUEST


def validate_project(document, refs):
    """work_dispatch/project_execution 闭集 observation 仅委托原 DTO owner。"""
    from agent_coop import project_execution_contracts as contracts
    axis = document['axis']
    request = {'schema': route_schema(axis), 'idempotency_key': 'shape-only',
               'receipt_id': document['receipt_id'], 'work_ref': document['work_ref'],
               'axis': axis, 'source': document['source'],
               'parent_work_ref': document['parent_work_ref'],
               'evidence_refs': refs, 'observation': document['observation']}
    if axis == WORK_DISPATCH_AXIS:
        normalized = contracts.validate_registration_request(request)
    else:
        normalized = contracts.validate_execution_request(request)
    return dict(document, evidence_refs=normalized['evidence_refs'],
                observation=normalized['observation'])


def authorize_project(state, next_revision, request, controller_check, store):
    """work_dispatch/project_execution 受权委托其原 owner；返回冲突码或 None。"""
    from agent_coop import project_execution, work_dispatch
    if request['axis'] == WORK_DISPATCH_AXIS:
        return work_dispatch.apply_registration(
            store, state, next_revision, request, controller_check)
    return project_execution.apply_receipt(
        store, state, next_revision, request, controller_check)


def apply_project_axis(state, next_revision, request, controller_check, store,
                       document):
    """项目两轴受权；release 成功后在同 state 精确释放该正式 claim。"""
    conflict = authorize_project(
        state, next_revision, request, controller_check, store)
    if (conflict is None and request['axis'] == PROJECT_EXECUTION_AXIS
            and document['observation'].get('operation') == 'release'):
        from agent_coop import store_claim
        store_claim.release_after_qualified_stop(
            state, document['observation']['claim_id'],
            document['observation']['epoch'])
    return conflict


def apply_receipt_in_state(store, state, next_revision, request,
                           controller_check=None):
    """同已装载 state/next_revision 归约一条收据；复用原 classifier/信封。"""
    from agent_coop import store_lifecycle
    expected_revision = state['revision']
    document = store_lifecycle._validate_request(request, expected_revision)
    return store_lifecycle._apply(
        state, next_revision, request, store_lifecycle.canonical_digest(request),
        document, expected_revision, controller_check=controller_check,
        store=store)


def pin_source_context(store, state, request, controller_check, initialized):
    """正式 pin 在 metadata/controller 分支前选择来源。

    命中已登记 work_dispatch 时，从 registration.observation 建受信
    ``ProjectExecutionGate(authority_ref, source_use_ref)`` 再交 C4 resolver 独立核；
    否则保留原 project_pin_gate metadata 分支，缺载具诚实拒绝。
    """
    from agent_coop import project_execution, work_dispatch
    ref = request.get('work_ref_or_package_id')
    if isinstance(ref, str) and ref.startswith('step:'):
        try:
            registered = work_dispatch.read_registered_work(store, state, ref)
        except Exception as exc:
            if not (exc.args and exc.args[0] == 'work_not_registered'):
                raise
        else:
            observation = registered['registration_record']['document']['observation']
            gate = work_dispatch.ProjectExecutionGate(
                observation['authority_ref'], observation['source_use_ref'])
            return project_execution.resolve_formal_pin_context(
                store, state, request, controller_check=gate), False
    from agent_coop import project_pin, project_pin_gate
    pc_context, controller = project_pin_gate.controller_for(
        state, controller_check)
    if initialized and not pc_context:
        raise ValueError('missing carrier: deployment_state')
    if pc_context:
        return project_pin.resolve_context(
            store, state, request, controller_check=controller), True
    raise NotImplementedError('attempt pin context resolution pending')


def _registered_specs(state):
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_execution_read as reader
    specs = {}
    rows = (state.get('data') or {}).get('lifecycle_receipts') or []
    for row in rows:
        document = row.get('document') if isinstance(row, dict) else None
        if not isinstance(document, dict) or document.get('axis') != WORK_DISPATCH_AXIS:
            continue
        observation = document.get('observation')
        refs = observation.get('work_spec_refs') if isinstance(observation, dict) else None
        for ref in refs or []:
            spec = contracts.validate_work_spec(reader.read_json_ref(ref))
            specs[spec['work_ref']] = spec
    return specs


def review_group(state, work_ref):
    """纯读：由已登记 review_children 派生 parent/role；非只读子席返回 None。"""
    specs = _registered_specs(state)
    parent = None
    for spec in specs.values():
        if spec.get('execution_kind') != 'review_control':
            continue
        for child in spec.get('review_children') or []:
            if child.get('work_ref') != work_ref:
                continue
            if parent is not None:
                return None
            parent = spec['work_ref']
    target = specs.get(work_ref)
    if parent is None or target is None or target.get('write_paths'):
        return None
    if target.get('execution_kind') != 'model':
        return None
    return {'parent': parent, 'role': target.get('role_instance_id')}


def held_group_conflict(state, work_refs):
    """同父、不同子 WorkRef/角色、[] 写集才允许并发 held；否则返回冲突码。"""
    if not work_refs:
        return None
    groups = []
    for work_ref in work_refs:
        group = review_group(state, work_ref)
        if group is None:
            return 'claim_occupancy_conflict'
        groups.append(group)
    if len({group['parent'] for group in groups}) != 1:
        return 'claim_occupancy_conflict'
    if len({group['role'] for group in groups}) != len(groups):
        return 'claim_identity_conflict'
    if len(set(work_refs)) != len(work_refs):
        return 'claim_identity_conflict'
    return None


def validate_pipeline(value, work_ref):
    """pipeline_acceptance observation 仅委托原 R 闭集 DTO owner。"""
    from agent_coop.pipeline_acceptance_contracts import validate_observation
    return validate_observation(value, work_ref)


def authorize_pipeline(state, document, request, controller_check,
                       expected_revision, store):
    """pipeline_acceptance 受权仅委托 R LC owner；不复制分类器/信封/台账。"""
    from agent_coop import pipeline_acceptance_lifecycle
    return pipeline_acceptance_lifecycle.authorize_receipt(
        state, document, request, controller_check,
        expected_revision=expected_revision, store=store)


def validate(axis, value, work_ref):
    """按轴校验并归一化 observation；返回闭集结果。"""
    if axis == HISTORY_AXIS:
        return history_revision.validate_observation(value)
    if axis == TERMINAL_AXIS:
        return _terminal_observation(value, work_ref)
    return validate_work_item_observation(value)


def _terminal_observation(value, work_ref):
    mapping(value, TERMINAL_KEYS)
    disposition = value['disposition']
    if not isinstance(disposition, str) or disposition not in OUTCOMES:
        raise ConfigError('type_invalid')
    successor = value['successor']
    if disposition == 'superseded':
        text(successor)
        if successor == work_ref:
            raise ConfigError('superseded_by_conflict')
    elif successor is not None:
        raise ConfigError('superseded_by_conflict')
    text(value['owner'])
    digest(value['policy_digest'])
    return dict(value, terminal_ref=refs([value['terminal_ref']])[0])


def derive_fact(document):
    if document['axis'] == TERMINAL_AXIS:
        return terminal_fact(document)
    return work_item_fact(document)


def apply(state, rows, document, request, request_digest, controller_check,
          expected_revision, store):
    """执行特殊轴受权；返回冲突码或 None（None 表示放行到信封追加）。"""
    axis = document['axis']
    if axis == TERMINAL_AXIS:
        if any(row['document']['axis'] == TERMINAL_AXIS
               and row['document']['work_ref'] == document['work_ref']
               for row in rows):
            return 'work_terminal_conflict'
        authorize_terminal(state, document, controller_check)
    elif axis == WORK_ITEM_AXIS:
        authorize_work_item(state, document, request, controller_check)
    else:
        history_revision.authorize_corrections(
            state, document, controller_check, expected_revision, request_digest)
        history_revision.apply_corrections(
            state, store, document, expected_revision)
    return None
