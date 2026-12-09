"""项目设定 leaf：settings 来源/独立采用/逐需求覆盖/义务的唯一只读 owner。

范围：从当前 C1 config 的 project_settings_ref / project_settings_adoption_ref 消费
设置正文与独立采用，严格核真实 FileRef/SHA、settings canonical subject 及 proposal
三元 Ref/摘要、作者与接收者独立、独立意见可读、逐需求 coverage 与未决义务，并核
每个 selected WorkSpec 的 bundle 同准确 anchor（换 Ref/缺锚即拒）。只读、不写
Store、不调用模型、不新 planner/scheduler/ledger、不内置品牌/项目特例。
来源：second-project-engineering-repair §settings_contract、policy-conformance-amendment。
"""
import json

from agent_coop import resource_policy
from agent_coop.authority_guard import ConfigError
from agent_coop.store import canonical_digest

SETTINGS_SCHEMA = 'project-settings/1'
ADOPTION_SCHEMA = 'project-settings-adoption/1'
ADOPTION_DECISION = 'ACCEPT_EXACT_PROJECT_SETTINGS'
SOURCE_KINDS = ('requirements', 'design', 'rules', 'roadmap', 'obligations')
PROPOSAL_KEYS = ('assignment', 'global_config', 'role_spec')
SETTINGS_KEYS = frozenset({
    'schema', 'project_id', 'revision', 'sources', 'interpretations',
    'requirement_ids', 'open_obligations', 'proposal_refs', 'work_bindings'})
ADOPTION_KEYS = frozenset({
    'schema', 'decision', 'project_id', 'settings_ref', 'settings_digest',
    'proposal_refs', 'author_id', 'receiver_id', 'independent_refs',
    'source_scope_ref', 'activation_condition'})
SOURCE_KEYS = frozenset({'kind', 'ref', 'revision'})
INTERPRETATION_KEYS = frozenset({'requirement_id', 'source_kind', 'locator', 'text'})
OBLIGATION_KEYS = frozenset({'obligation_id', 'disposition', 'owner', 'blocking_scope'})


def _loads(data):
    def reject(_value):
        raise ValueError('non-finite number rejected')

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate key rejected')
            result[key] = value
        return result
    return json.loads(data, parse_constant=reject, object_pairs_hook=pairs)


def _text(value):
    if not isinstance(value, str) or not value or '\n' in value or '\r' in value:
        raise ConfigError('type_invalid')
    return value


def _digest(value):
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in '0123456789abcdef' for char in value)
            or set(value) == {'0'}):
        raise ConfigError('type_invalid')
    return value


def _file_ref(value):
    if not isinstance(value, dict) or set(value) != {'path', 'sha256'}:
        raise ConfigError('type_invalid')
    return {'path': _text(value['path']), 'sha256': _digest(value['sha256'])}


def _read_json(ref):
    try:
        return _loads(resource_policy.read_ref(_file_ref(ref)))
    except (OSError, ValueError) as error:
        raise ConfigError('settings_source_unreadable') from error


def _mapping(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ConfigError('settings_shape_invalid')
    return value


def _sources(value):
    if not isinstance(value, list) or not value:
        raise ConfigError('settings_sources_missing')
    for item in value:
        _mapping(item, SOURCE_KEYS)
        if _text(item['kind']) not in SOURCE_KINDS:
            raise ConfigError('settings_source_kind')
        resource_policy.read_ref(_file_ref(item['ref']))
        _text(item['revision'])


def _interpretations(value, requirement_ids):
    if not isinstance(value, list) or not value:
        raise ConfigError('settings_interpretations_missing')
    seen = set()
    for item in value:
        _mapping(item, INTERPRETATION_KEYS)
        rid = _text(item['requirement_id'])
        if rid not in requirement_ids:
            raise ConfigError('settings_interpretation_unknown')
        if _text(item['source_kind']) not in SOURCE_KINDS:
            raise ConfigError('settings_interpretation_source')
        _text(item['locator'])
        _text(item['text'])
        if rid in seen:
            raise ConfigError('settings_interpretation_duplicate')
        seen.add(rid)
    if seen != set(requirement_ids):
        raise ConfigError('settings_interpretation_gap')


def _obligations(value):
    if not isinstance(value, list) or not value:
        raise ConfigError('settings_obligation_missing')
    for item in value:
        _mapping(item, OBLIGATION_KEYS)
        for key in ('obligation_id', 'disposition', 'owner', 'blocking_scope'):
            _text(item[key])


def _proposals(value):
    if not isinstance(value, dict) or set(value) != set(PROPOSAL_KEYS):
        raise ConfigError('settings_proposal_refs')
    for key in PROPOSAL_KEYS:
        resource_policy.read_ref(_file_ref(value[key]))


def validate_settings(document):
    """校验 project-settings/1 闭集与自洽；不解析自然语言、不读 Store。"""
    _mapping(document, SETTINGS_KEYS)
    if document['schema'] != SETTINGS_SCHEMA:
        raise ConfigError('schema_unknown')
    _text(document['project_id'])
    revision = document['revision']
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise ConfigError('type_invalid')
    _sources(document['sources'])
    requirement_ids = document['requirement_ids']
    if not isinstance(requirement_ids, list) or not requirement_ids:
        raise ConfigError('settings_requirements_missing')
    requirement_ids = [_text(item) for item in requirement_ids]
    if len(set(requirement_ids)) != len(requirement_ids):
        raise ConfigError('settings_requirements_duplicate')
    _interpretations(document['interpretations'], requirement_ids)
    _obligations(document['open_obligations'])
    _proposals(document['proposal_refs'])
    bindings = document['work_bindings']
    if not isinstance(bindings, dict) or not bindings:
        raise ConfigError('settings_work_bindings')
    for role, work in bindings.items():
        _text(role)
        if not _text(work).startswith('step:'):
            raise ConfigError('settings_work_binding')
    return document


def _requirements_of(document):
    source = next((item for item in document['sources']
                   if item['kind'] == 'requirements'), None)
    if source is None:
        raise ConfigError('settings_requirements_source')
    body = _read_json(source['ref'])
    requirements = body.get('requirements') if isinstance(body, dict) else None
    if not isinstance(requirements, list) or not requirements:
        raise ConfigError('settings_requirements_source')
    ids = set()
    for item in requirements:
        if not isinstance(item, dict):
            raise ConfigError('settings_requirements_source')
        ids.add(_text(item.get('id')))
    return ids


def _coverage(document):
    proposals = document['proposal_refs']
    global_config = _read_json(proposals['global_config'])
    role_spec = _read_json(proposals['role_spec'])
    assignment = _read_json(proposals['assignment'])
    if assignment.get('global_config_digest') != canonical_digest(global_config):
        raise ConfigError('settings_triad_digest')
    if assignment.get('role_spec_digest') != role_spec.get('digest'):
        raise ConfigError('settings_triad_digest')
    workflow = global_config.get('workflow') if isinstance(global_config, dict) else None
    if not isinstance(workflow, dict):
        raise ConfigError('settings_workflow_invalid')
    coverage = {item.get('coverage_id'): item
                for item in workflow.get('coverage_requirements') or []
                if isinstance(item, dict)}
    for rid in document['requirement_ids']:
        item = coverage.get(rid)
        if item is None or not item.get('required_stage_ids'):
            raise ConfigError('settings_requirement_uncovered')
    roles = {item.get('role_instance_id')
             for item in role_spec.get('role_instances') or []}
    assigned = {item.get('role_instance_id')
                for item in assignment.get('entries') or []}
    for role in (workflow.get('workflow_bindings') or {}).values():
        if role not in roles or role not in assigned:
            raise ConfigError('settings_stage_role_unbound')
        if role not in document['work_bindings']:
            raise ConfigError('settings_work_binding_missing')
    if set(document['requirement_ids']) != _requirements_of(document):
        raise ConfigError('settings_requirement_coverage_gap')


def validate_adoption(document, settings_ref, settings):
    """独立采用：subject 摘要/精确 settings Ref/作者≠接收者/独立意见可读/三元一致。"""
    _mapping(document, ADOPTION_KEYS)
    if (document['schema'] != ADOPTION_SCHEMA
            or document['decision'] != ADOPTION_DECISION):
        raise ConfigError('schema_unknown')
    # 采用项目必须与 settings 项目逐值一致；不能以已核 digest 为由跳过本项。
    if _text(document['project_id']) != settings['project_id']:
        raise ConfigError('settings_adoption_project_mismatch')
    if _file_ref(document['settings_ref']) != _file_ref(settings_ref):
        raise ConfigError('settings_adoption_ref_mismatch')
    if _digest(document['settings_digest']) != canonical_digest(settings):
        raise ConfigError('settings_subject_mismatch')
    author = _text(document['author_id'])
    receiver = _text(document['receiver_id'])
    if author == receiver:
        raise ConfigError('settings_adoption_not_independent')
    refs = document['independent_refs']
    if not isinstance(refs, list) or not refs:
        raise ConfigError('settings_independent_missing')
    for item in refs:
        resource_policy.read_ref(_file_ref(item))
    proposals = document['proposal_refs']
    if not isinstance(proposals, dict) or set(proposals) != set(PROPOSAL_KEYS):
        raise ConfigError('settings_proposal_refs')
    for key in PROPOSAL_KEYS:
        if _file_ref(proposals[key]) != _file_ref(settings['proposal_refs'][key]):
            raise ConfigError('settings_adoption_proposal_mismatch')
    resource_policy.read_ref(_file_ref(document['source_scope_ref']))
    _text(document['activation_condition'])


def _bound(spec, settings):
    if spec.get('execution_kind') != 'model' or spec.get('role_instance_id') is None:
        return
    role = spec['role_instance_id']
    if settings['work_bindings'].get(role) != spec['work_ref']:
        raise ConfigError('settings_work_binding_mismatch')


def require_settings(state, specs):
    """公开写前门：无 config anchor 走旧 API；有锚则整批核同准确 anchor 或拒绝。

    任一 selected WorkSpec 的 input_bundle 缺锚/换 Ref 即拒；adoption/coverage/
    obligations 不变量不符即拒。返回 None，不写 Store、不取 caller PASS。
    """
    config = state.get('config') if isinstance(state, dict) else None
    if not isinstance(config, dict):
        raise ConfigError('type_invalid')
    anchor_settings = config.get('project_settings_ref')
    anchor_adoption = config.get('project_settings_adoption_ref')
    if anchor_settings is None and anchor_adoption is None:
        return None
    if anchor_settings is None or anchor_adoption is None:
        raise ConfigError('settings_anchor_incomplete')
    settings_ref = _file_ref(anchor_settings)
    adoption_ref = _file_ref(anchor_adoption)
    # 显式 successor head 一旦承接即唯一当前；无 head 保持初配旧合法行为。
    from agent_coop import project_settings_successor as successor
    project_id = specs[0]['project_id'] if specs else None
    head = successor.current_settings(state, project_id=project_id)
    if head is not None:
        settings_ref = _file_ref(head['settings_ref'])
        adoption_ref = _file_ref(head['adoption_ref'])
    settings = validate_settings(_read_json(settings_ref))
    _coverage(settings)
    validate_adoption(_read_json(adoption_ref), settings_ref, settings)
    for spec in specs:
        bundle = _read_json(spec['input_bundle_ref'])
        if not isinstance(bundle, dict):
            raise ConfigError('settings_bundle_invalid')
        budget = _file_ref(bundle.get('project_settings_ref')) if isinstance(
            bundle.get('project_settings_ref'), dict) else None
        adopted = _file_ref(bundle.get('project_settings_adoption_ref')) if isinstance(
            bundle.get('project_settings_adoption_ref'), dict) else None
        if budget is None or adopted is None:
            raise ConfigError('settings_anchor_missing')
        if budget != settings_ref or adopted != adoption_ref:
            raise ConfigError('settings_anchor_changed')
        _bound(spec, settings)
    return None


__all__ = ['validate_settings', 'validate_adoption', 'require_settings']
