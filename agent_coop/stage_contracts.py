"""阶段职责合同静态校验：纯值、确定性、无 I/O、不改入参。

只验证模板声明的业务/工程职责覆盖（引用、DAG、覆盖），不判断实际履责、
自然语言职责语义、输入输出兼容或 profile 实际能力；valid 仅表示静态合同
检查无 violations，不等于 approved/accepted。
"""
import graphlib

REPORT_SCHEMA = 'stage-contract-report/1'
WORKFLOW_SCHEMA = 'stage-contracts/1'

_WORKFLOW_KEYS = frozenset({
    'schema', 'workflow_id', 'revision', 'workflow_bindings',
    'coverage_requirements', 'stages',
})
_STAGE_KEYS = frozenset({
    'id', 'slot', 'depends_on', 'input_contract_refs',
    'output_contract_refs', 'coverage_ids',
})
_COVERAGE_KEYS = frozenset({'coverage_id', 'contract_ref', 'required_stage_ids'})
_ROLE_KEYS = frozenset({'contract_ref', 'profile_ref', 'requires',
                        'independent_from'})
_REF_KEYS = frozenset({'artifact_id', 'sha256'})
_HEX = frozenset('0123456789abcdef')


def _is_id(value):
    return isinstance(value, str) and value != ''


def _is_positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_sha(value):
    return isinstance(value, str) and len(value) == 64 and all(c in _HEX for c in value)


def _require_id(value, path):
    if not _is_id(value):
        raise ValueError(f'{path} must be a non-empty string')


def _require_object(value, path, allowed):
    if not isinstance(value, dict):
        raise ValueError(f'{path} must be an object')
    if set(value) != allowed:
        raise ValueError(f'{path} has unexpected keys')


def _require_id_list(value, path, allow_empty):
    if not isinstance(value, list):
        raise ValueError(f'{path} must be a list')
    if not value and not allow_empty:
        raise ValueError(f'{path} must be non-empty')
    ids = []
    for item in value:
        _require_id(item, path)
        ids.append(item)
    if len(set(ids)) != len(ids):
        raise ValueError(f'{path} must not repeat identifiers')
    return ids


def _require_ref(value, path):
    _require_object(value, path, _REF_KEYS)
    _require_id(value['artifact_id'], f'{path}.artifact_id')
    if not _is_sha(value['sha256']):
        raise ValueError(f'{path}.sha256 must be 64 lowercase hex characters')
    return value


def _require_refs(value, path):
    if not isinstance(value, list) or not value:
        raise ValueError(f'{path} must be a non-empty list of refs')
    seen = set()
    result = []
    for index, item in enumerate(value):
        ref = _require_ref(item, f'{path}[{index}]')
        if ref['artifact_id'] in seen:
            raise ValueError(f'{path} must be unique by artifact_id')
        seen.add(ref['artifact_id'])
        result.append(ref)
    return result


def _validate_bindings(bindings):
    if not isinstance(bindings, dict) or not bindings:
        raise ValueError('workflow_bindings must be a non-empty mapping')
    result = {}
    for slot, role_id in bindings.items():
        _require_id(slot, 'workflow_bindings key')
        _require_id(role_id, f'workflow_bindings.{slot}')
        result[slot] = role_id
    return result


def _validate_coverage(items):
    if not isinstance(items, list) or not items:
        raise ValueError('coverage_requirements must be a non-empty list')
    result = []
    seen = set()
    for index, item in enumerate(items):
        path = f'coverage_requirements[{index}]'
        _require_object(item, path, _COVERAGE_KEYS)
        _require_id(item['coverage_id'], f'{path}.coverage_id')
        if item['coverage_id'] in seen:
            raise ValueError('coverage_id must be unique')
        seen.add(item['coverage_id'])
        _require_ref(item['contract_ref'], f'{path}.contract_ref')
        required = _require_id_list(item['required_stage_ids'],
                                    f'{path}.required_stage_ids', allow_empty=False)
        result.append({'coverage_id': item['coverage_id'],
                       'required_stage_ids': required})
    return result


def _validate_stages(items):
    if not isinstance(items, list) or not items:
        raise ValueError('stages must be a non-empty list')
    result = []
    seen = set()
    for index, item in enumerate(items):
        path = f'stages[{index}]'
        _require_object(item, path, _STAGE_KEYS)
        _require_id(item['id'], f'{path}.id')
        if item['id'] in seen:
            raise ValueError('stage id must be unique')
        seen.add(item['id'])
        _require_id(item['slot'], f'{path}.slot')
        depends = _require_id_list(item['depends_on'], f'{path}.depends_on',
                                   allow_empty=True)
        _require_refs(item['input_contract_refs'], f'{path}.input_contract_refs')
        _require_refs(item['output_contract_refs'], f'{path}.output_contract_refs')
        coverage = _require_id_list(item['coverage_ids'], f'{path}.coverage_ids',
                                    allow_empty=True)
        result.append({'id': item['id'], 'slot': item['slot'],
                       'depends_on': depends, 'coverage_ids': coverage})
    return result


def _validate_roles(roles):
    if not isinstance(roles, dict) or not roles:
        raise ValueError('roles must be a non-empty mapping')
    result = {}
    for role_id, value in roles.items():
        _require_id(role_id, 'roles key')
        path = f'roles.{role_id}'
        _require_object(value, path, _ROLE_KEYS)
        _require_ref(value['contract_ref'], f'{path}.contract_ref')
        _require_ref(value['profile_ref'], f'{path}.profile_ref')
        _require_id_list(value['requires'], f'{path}.requires', allow_empty=True)
        independent = _require_id_list(value['independent_from'],
                                       f'{path}.independent_from', allow_empty=True)
        result[role_id] = {'independent_from': independent}
    return result


def _validate_workflow(workflow):
    _require_object(workflow, 'workflow', _WORKFLOW_KEYS)
    if workflow['schema'] != WORKFLOW_SCHEMA:
        raise ValueError('workflow.schema must be stage-contracts/1')
    _require_id(workflow['workflow_id'], 'workflow.workflow_id')
    if not _is_positive_int(workflow['revision']):
        raise ValueError('workflow.revision must be a positive int')
    return {
        'workflow_id': workflow['workflow_id'],
        'revision': workflow['revision'],
        'bindings': _validate_bindings(workflow['workflow_bindings']),
        'coverage': _validate_coverage(workflow['coverage_requirements']),
        'stages': _validate_stages(workflow['stages']),
    }


def _violation(code, location, related_ids):
    return {'code': code, 'location': location, 'related_ids': sorted(related_ids)}


def _stage_violations(index, stage, bindings, stage_ids, coverage_ids, out):
    prefix = f'stages[{index}]'
    if stage['slot'] not in bindings:
        out.append(_violation('UNKNOWN_SLOT', f'{prefix}.slot', [stage['slot']]))
    for dep in stage['depends_on']:
        if dep not in stage_ids:
            out.append(_violation('UNKNOWN_DEPENDENCY', f'{prefix}.depends_on', [dep]))
    for cid in stage['coverage_ids']:
        if cid not in coverage_ids:
            out.append(_violation('UNKNOWN_COVERAGE', f'{prefix}.coverage_ids', [cid]))


def _coverage_violations(index, item, stage_ids, stage_by_id, out):
    prefix = f'coverage_requirements[{index}]'
    cid = item['coverage_id']
    for sid in item['required_stage_ids']:
        if sid not in stage_ids:
            out.append(_violation('UNKNOWN_REQUIRED_STAGE',
                                  f'{prefix}.required_stage_ids', [sid]))
        elif cid not in stage_by_id[sid]['coverage_ids']:
            out.append(_violation('MISSING_COVERAGE',
                                  f'{prefix}.required_stage_ids', [sid]))


def _cycle_violation(stages, stage_ids):
    graph = graphlib.TopologicalSorter()
    # 节点按排序后的稳定序插入，避免 stage_ids 集合迭代顺序受 hash seed 影响
    # 导致多不相交环时选中的环不确定；边仍按 stages 声明序插入（本就确定）。
    for sid in sorted(stage_ids):
        graph.add(sid)
    for stage in stages:
        for dep in stage['depends_on']:
            if dep in stage_ids:
                graph.add(stage['id'], dep)
    try:
        graph.prepare()
    except graphlib.CycleError as exc:
        cycle = exc.args[1] if len(exc.args) > 1 else []
        return _violation('DEPENDENCY_CYCLE', 'stages', sorted(set(cycle)))
    return None


def _collect_violations(wf, roles, role_ids, stage_ids, coverage_ids):
    bindings = wf['bindings']
    stages = wf['stages']
    violations = []
    used_slots = {s['slot'] for s in stages}
    for slot in sorted(bindings):
        role_id = bindings[slot]
        if slot not in used_slots:
            violations.append(_violation('UNUSED_SLOT', f'workflow_bindings.{slot}',
                                         [slot]))
        elif role_id not in role_ids:
            violations.append(_violation('UNKNOWN_ROLE', f'workflow_bindings.{slot}',
                                         [role_id]))
    for index, stage in enumerate(stages):
        _stage_violations(index, stage, bindings, stage_ids, coverage_ids, violations)
    for role_id in sorted(roles):
        for target in roles[role_id]['independent_from']:
            if target == role_id or target not in role_ids:
                violations.append(_violation(
                    'INVALID_INDEPENDENCE', f'roles.{role_id}.independent_from',
                    [target]))
    stage_by_id = {s['id']: s for s in stages}
    for index, item in enumerate(wf['coverage']):
        _coverage_violations(index, item, stage_ids, stage_by_id, violations)
    cycle = _cycle_violation(stages, stage_ids)
    if cycle is not None:
        violations.append(cycle)
    return violations


def _coverage_mapping(stages, bindings, role_ids, stage_ids, coverage_ids):
    mapping = []
    for stage in stages:
        role_id = bindings.get(stage['slot'])
        if role_id is None or role_id not in role_ids:
            continue
        if any(d not in stage_ids for d in stage['depends_on']):
            continue
        if any(c not in coverage_ids for c in stage['coverage_ids']):
            continue
        mapping.append({'stage_id': stage['id'], 'role_id': role_id,
                        'coverage_ids': sorted(stage['coverage_ids'])})
    mapping.sort(key=lambda item: item['stage_id'])
    return mapping


def _analyze(wf, roles):
    role_ids = set(roles)
    stage_ids = {s['id'] for s in wf['stages']}
    coverage_ids = {c['coverage_id'] for c in wf['coverage']}
    violations = _collect_violations(wf, roles, role_ids, stage_ids, coverage_ids)
    violations.sort(key=lambda v: (v['code'], v['location'], tuple(v['related_ids'])))
    mapping = _coverage_mapping(wf['stages'], wf['bindings'], role_ids,
                                stage_ids, coverage_ids)
    return {
        'schema': REPORT_SCHEMA,
        'workflow_id': wf['workflow_id'],
        'revision': wf['revision'],
        'valid': not violations,
        'coverage_mapping': mapping,
        'violations': violations,
    }


def validate_stage_contracts(workflow, roles):
    """校验阶段职责合同；schema/类型错误抛 ValueError，语义问题返回报告。"""
    wf = _validate_workflow(workflow)
    validated_roles = _validate_roles(roles)
    return _analyze(wf, validated_roles)
