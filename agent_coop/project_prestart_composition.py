"""review_control 分支、历史 producer 链与运行时组合 owner。

覆盖 review_control_reserved 父身份/child group/原件/组合/新内容票、旧 63 shape 的
producer 追溯与必填绑定，以及 Root 域 composition 的 grant_directory/CODE 接收/
Runner 绑定核验。闭集常量与共享原语在 ``project_prestart_evidence``，调用期按
owner 模块动态取用，避免与 re-export 形成早期绑定。
"""
from agent_coop.authority_guard import ConfigError


def _legacy_producer(proof):
    """历史 producer：仅真实旧63 shape（无 schema、有 source_use_ref/revision）走 owner 链。

    无 producer_binding 捷径；producer 仅按 effective_source_refs 文件归属，不要求其等于
    当前 active binding 的 code_sha，也不执行不可信 Python。
    """
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_prestart_evidence as evidence
    from agent_coop.paths import canonical_absolute
    composition = evidence.read(proof['composition_ref'])
    if not isinstance(composition, dict):
        raise ConfigError('recovery_proof_composition')
    if 'producer_binding' in composition or 'source_use_ref' not in composition:
        raise ConfigError('recovery_proof_composition')
    revision = composition.get('revision')
    if isinstance(revision, bool) or type(revision) is not int:
        raise ConfigError('recovery_proof_composition')
    source_use = evidence.read(composition['source_use_ref'])
    if (not isinstance(source_use, dict)
            or source_use.get('schema') != evidence.LEGACY_SOURCE_USE_SCHEMA):
        raise ConfigError('recovery_proof_composition')
    refs = source_use.get('effective_source_refs')
    if not isinstance(refs, list) or not refs:
        raise ConfigError('recovery_proof_composition')
    producer = contracts._code(proof['producer_binding'])
    member = False
    for item in refs:
        value = evidence.verified_ref(item)
        if (canonical_absolute(value['path']) == canonical_absolute(producer['path'])
                and value['sha256'] == producer['sha256']):
            member = True
    if not member:
        raise ConfigError('recovery_proof_composition')
    _legacy_binding(composition, source_use, proof, revision)


def _legacy_binding(composition, source_use, proof, revision):
    """旧 owner 已收必填绑定：沿精确 validator 排除 bool/float 后逐值匹配。"""
    from agent_coop import project_execution_contracts as contracts
    required = ('original_attempt_id', 'claim_id', 'claim_epoch',
                'expected_revision', 'expected_config_digest', 'receiver_id')
    if any(key not in source_use for key in required):
        raise ConfigError('recovery_proof_composition')
    attempt = contracts._text(source_use['original_attempt_id'])
    claim = contracts._text(source_use['claim_id'])
    epoch = contracts._revision(source_use['claim_epoch'])
    expected_revision = contracts._revision(source_use['expected_revision'])
    config_digest = contracts._digest(source_use['expected_config_digest'])
    receiver = contracts._text(source_use['receiver_id'])
    if (attempt != proof['attempt_id']
            or claim != proof['claim_id']
            or epoch != proof['epoch']
            or config_digest != proof['config_digest']
            or receiver != proof['attestor_id']):
        raise ConfigError('recovery_proof_composition')
    if expected_revision != revision or revision >= proof['failed_revision']:
        raise ConfigError('recovery_proof_composition')
    if 'claim_id' in composition and contracts._text(
            composition['claim_id']) != claim:
        raise ConfigError('recovery_proof_composition')


def _validate_review_identity(store, state, request, observation, proof):
    """review_control 父身份/链：原 registered review_control、child group、未知 exitNone。"""
    from agent_coop import lifecycle_axes, project_execution_contracts as contracts
    from agent_coop import project_execution_read as reader, work_dispatch
    from agent_coop.paths import canonical_absolute
    config = state.get('config') or {}
    if canonical_absolute(contracts._text(proof['root'])) != canonical_absolute(
            store.root):
        raise ConfigError('recovery_proof_root')
    if (proof['store_identity'] != config.get('store_identity')
            or proof['config_digest'] != state.get('config_digest')):
        raise ConfigError('recovery_proof_config')
    registered = work_dispatch.read_registered_work(
        store, state, proof['work_ref'])
    parent = registered['work_spec']
    if parent.get('execution_kind') != 'review_control':
        raise ConfigError('recovery_proof_identity')
    if (proof['project_id'] != parent['project_id']
            or proof['binding_digest']
            != parent['execution_root_ref']['binding_digest']):
        raise ConfigError('recovery_proof_binding')
    if (proof['work_ref'] != request['work_ref']
            or proof['attempt_id'] != observation['attempt_id']
            or proof['claim_id'] != observation['claim_id']
            or contracts._revision(proof['epoch']) != observation['epoch']):
        raise ConfigError('recovery_proof_identity')
    if (proof['registration_record_digest']
            != observation['registration_record_digest']
            or proof['reservation_record_digest']
            != observation['reservation_record_digest']):
        raise ConfigError('recovery_proof_chain')
    if (contracts._revision(proof['failed_revision'])
            != observation['failed_revision']
            or proof['unknown_record_digest']
            != observation['unknown_record_digest']):
        raise ConfigError('recovery_proof_failure')
    group = lifecycle_axes.review_group(state, proof['child_work_ref'])
    if group is None or group.get('parent') != proof['work_ref']:
        raise ConfigError('recovery_proof_child')
    unknown = reader.document(
        reader.by_digest(state, observation['unknown_record_digest']))
    if (unknown.get('axis') != 'process'
            or (unknown.get('observation') or {}).get('exit_code') is not None
            or unknown.get('work_ref') != request['work_ref']):
        raise ConfigError('recovery_proof_unknown')


def _validate_review_refs(proof):
    """逐 Ref 原件 SHA：host/original/basis/composition/child spec/source/input/producer。"""
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_prestart_evidence as evidence
    for ref in (proof['host_attestation_ref'], proof['original_result_ref'],
                proof['store_basis_ref'], proof['composition_ref'],
                proof['child_work_spec_ref']):
        evidence.verified_ref(ref)
    for group in (proof['source_refs'], proof['input_refs']):
        if not isinstance(group, list) or not group:
            raise ConfigError('recovery_proof_refs')
        for item in group:
            evidence.verified_ref(item)
    producer = contracts._code(proof['producer_binding'])
    evidence.verified_ref({'path': producer['path'], 'sha256': producer['sha256']})
    contracts._text(proof['attestor_id'])


def _review_source_layer(composition):
    """按真实 schema 取原 mode source_refs 或 rc2 组合 effective_source_refs 单层来源。

    mode SourceUse（afb）直接携 source_refs；rc2 组合携 effective_source_refs 且指 source_use_ref。
    不泛字典扫键、不按文件名猜；两层都保留 producer 成员校验。
    """
    from agent_coop import project_prestart_evidence as evidence
    if 'effective_source_refs' in composition:
        if (composition.get('schema') != evidence.LEGACY_SOURCE_USE_SCHEMA
                or 'source_use_ref' not in composition):
            raise ConfigError('recovery_proof_composition')
        evidence.verified_ref(composition['source_use_ref'])
        refs = composition.get('effective_source_refs')
    elif 'source_refs' in composition:
        if composition.get('schema') != evidence.MODE_SOURCE_USE_SCHEMA:
            raise ConfigError('recovery_proof_composition')
        refs = composition.get('source_refs')
    else:
        raise ConfigError('recovery_proof_composition')
    if not isinstance(refs, list) or not refs:
        raise ConfigError('recovery_proof_composition')
    return refs


def _validate_review_composition(proof):
    """原组合 sourceUse（effective_source_refs 或 mode source_refs）+host+basis。"""
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_prestart_evidence as evidence
    composition = evidence.read(proof['composition_ref'])
    if not isinstance(composition, dict):
        raise ConfigError('recovery_proof_composition')
    refs = _review_source_layer(composition)
    producer = contracts._code(proof['producer_binding'])
    member = False
    for item in refs:
        value = evidence.verified_ref(item)
        if (value['path'] == producer['path']
                and value['sha256'] == producer['sha256']):
            member = True
    if not member:
        raise ConfigError('recovery_proof_composition')
    host = evidence.read(proof['host_attestation_ref'])
    if (not isinstance(host, dict)
            or host.get('schema') != evidence.HOST_ATTESTATION_SCHEMA
            or contracts._code(host.get('review_handler_binding')) != producer):
        raise ConfigError('recovery_proof_host')
    basis = evidence.read(proof['store_basis_ref'])
    if not isinstance(basis, dict) or basis.get('schema') != evidence.STORE_BASIS_SCHEMA:
        raise ConfigError('recovery_proof_basis')
    if (basis.get('source_snapshot_ref')
            != contracts._ref(proof['original_result_ref'])
            or basis.get('host_attestation_ref')
            != contracts._ref(proof['host_attestation_ref'])):
        raise ConfigError('recovery_proof_basis')
    if (basis.get('original_reserve') or {}).get('record_digest') \
            != proof['reservation_record_digest']:
        raise ConfigError('recovery_proof_basis')
    for key in ('complete_group_native_registry', 'complete_group_pins',
                'complete_group_typed'):
        if basis.get(key) != []:
            raise ConfigError('recovery_proof_basis')


def _validate_review_control_proof(store, state, request, observation, proof):
    """review_control_reserved 30 键 trust 正文：边界/主体/身份/Ref/组合/新内容票。"""
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_prestart_evidence as evidence
    from agent_coop.store import canonical_digest
    contracts._mapping(proof, evidence.REVIEW_CONTROL_KEYS)
    if (proof['schema'] != evidence.PROOF_SCHEMA
            or proof['proof_kind'] != evidence.REVIEW_PROOF_KIND):
        raise ConfigError('recovery_proof_kind')
    if (proof['boundary'] != evidence.REVIEW_BOUNDARY
            or proof['conclusion'] != 'not_started'):
        raise ConfigError('recovery_proof_boundary')
    body = {key: value for key, value in proof.items()
            if key not in ('subject_digest', 'review_refs', 'supervision_ref')}
    if contracts._digest(proof['subject_digest']) != canonical_digest(body):
        raise ConfigError('recovery_proof_subject')
    _validate_review_identity(store, state, request, observation, proof)
    _validate_review_refs(proof)
    _validate_review_composition(proof)
    evidence._validate_reviews(proof, evidence.REVIEW_CONTROL_DECISION)
    return proof


def validate_composition(store, state, source_use_ref, runner_callable):
    """唯一 Root 域 composition：真实 grant_directory 普通 .json、CODE 接收、Runner 绑定。"""
    from pathlib import Path
    from agent_coop import goal_authorization, project_execution_contracts as contracts
    from agent_coop import project_prestart_evidence as evidence
    from agent_coop import resource_policy, work_dispatch
    from agent_coop.paths import canonical_absolute
    if not callable(runner_callable):
        raise ConfigError('runner_binding_required')
    authority_ref = (state.get('config') or {}).get('goal_authority_ref')
    if authority_ref is None:
        raise ConfigError('recovery_root_domain_unproven')
    authority = goal_authorization._load_authority(authority_ref)
    if canonical_absolute(authority['root']) != canonical_absolute(store.root):
        raise ConfigError('recovery_root_domain_unproven')
    grant_dir = Path(authority['grant_directory']).resolve()
    if not grant_dir.is_dir() or grant_dir.is_symlink():
        raise ConfigError('recovery_root_domain_unproven')
    source_use = work_dispatch._read_json(source_use_ref)
    refs = source_use.get('source_refs') if isinstance(source_use, dict) else None
    if not isinstance(refs, list):
        raise ConfigError('recovery_composition_unproven')
    matches = []
    for item in refs:
        try:
            value = work_dispatch._read_json(item)
        except (ConfigError, ValueError, TypeError):
            continue
        if isinstance(value, dict) and value.get('schema') == evidence.COMPOSITION_SCHEMA:
            matches.append((contracts._ref(item), value))
    if len(matches) != 1:
        raise ConfigError('recovery_composition_unproven')
    ref, document = matches[0]
    path = Path(ref['path'])
    if (path.parent.resolve() != grant_dir or path.suffix != '.json'
            or path.is_symlink() or not path.is_file()):
        raise ConfigError('recovery_composition_root_domain')
    contracts._mapping(document, evidence.COMPOSITION_KEYS)
    source_head = contracts._text(document['source_head'])
    if source_head != contracts._text(source_use.get('source_head')):
        raise ConfigError('recovery_composition_head_mismatch')
    evidence.validate_code_reception(document['code_reception_ref'],
                                     source_use.get('receiver_id'), source_head)
    binding = contracts._code(document['runner_binding'])
    resource_policy.read_ref({'path': binding['path'], 'sha256': binding['sha256']})
    if resource_policy.controller_binding(runner_callable) != binding:
        raise ConfigError('recovery_runner_binding_mismatch')
