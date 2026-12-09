"""Prestart 证明单一 owner：proof/review/supervision 闭集、原件 Ref、历史 producer 与运行时组合。

范围：``project-prestart-evidence/1`` 正文与 subject_digest、两独立内容票与 SUP 原文、
逐 FileRef 字节、历史 producer 来源（含旧 ``argv-runtime-composition-use`` 追溯）、
以及 recovery 运行时组合的 Root 域/CODE 接收/Runner 绑定核验。纯读、不 execute 不可信
Python、不写 Store、不自签 Root 票。LC DTO/归约/Runner 上下文仍归 recovery owner。

本模块持有全部闭集常量、共享原语（``read``/``verified_ref``/``_signed_row``/
``_validate_reviews``）、基础 body 身份/Ref 核验与三个公共入口；partial 承接分支在
``project_prestart_partial``，review_control、历史 producer 链与运行时组合在
``project_prestart_composition``；末尾 re-export 保持原符号解析与 patch 目标不变。
"""
import copy

from agent_coop.authority_guard import ConfigError

PROOF_SCHEMA = 'project-prestart-evidence/1'
PROOF_KINDS = frozenset({'bounded_legacy_control_flow_attestation',
                         'original_prestart_capture'})
REVIEW_SCHEMA = 'project-prestart-review-opinion/1'
REVIEW_DECISION = 'ACCEPT_LEGACY_SUBJECT'
SUPERVISION_SCHEMA = 'project-prestart-supervision/1'
SUPERVISION_DECISION = 'SUPPORT'
COMPOSITION_SCHEMA = 'project-recovery-runtime-composition/1'
RECEPTION_SCHEMA = 'Root-exact-joint-pipeline-code-reception/1'
RECEPTION_DECISION = 'ACCEPT_EXACT_CODE_ONLY'
RECEPTION_PROJECTION = frozenset({'decision', 'receiver_id', 'source_head'})
LEGACY_SOURCE_USE_SCHEMA = 'Root-exact-version-composition-source-use/1'
COMPOSITION_KEYS = frozenset({
    'schema', 'source_head', 'runner_binding', 'code_reception_ref'})
PROOF_KEYS = frozenset({
    'schema', 'proof_kind', 'root', 'store_identity', 'config_digest',
    'project_id', 'binding_digest', 'work_ref', 'attempt_id', 'claim_id',
    'epoch', 'registration_record_digest', 'reservation_record_digest',
    'permit_record_digest', 'start_record_digest', 'failed_revision',
    'unknown_record_digest', 'manifest_ref', 'composition_ref',
    'producer_binding', 'attestor_id', 'original_result_ref', 'subject_digest',
    'source_refs', 'input_refs', 'boundary', 'conclusion', 'review_refs',
    'supervision_ref'})
REVIEW_KEYS = frozenset({'schema', 'decision', 'subject_digest', 'reviewer_id', 'role'})
SUPERVISION_KEYS = frozenset({'schema', 'decision', 'subject_digest', 'supervisor_id'})
# 新 review_control_reserved 分支：显式 trust 正文与新内容票 decision（不可用旧票代此 case）。
REVIEW_PROOF_KIND = 'bounded_legacy_review_control_reserved_attestation'
REVIEW_BOUNDARY = 'before_review_child_permit'
REVIEW_CONTROL_DECISION = 'ACCEPT_REVIEW_CONTROL_RESERVED_SUBJECT'
HOST_ATTESTATION_SCHEMA = 'Root-review-prepermit-control-flow-attestation/1'
STORE_BASIS_SCHEMA = 'review-prepermit-complete-original-store-basis/1'
MODE_SOURCE_USE_SCHEMA = 'Root-project-execution-source-use/1'
REVIEW_CONTROL_KEYS = frozenset({
    'schema', 'proof_kind', 'root', 'store_identity', 'config_digest',
    'project_id', 'binding_digest', 'work_ref', 'child_work_ref',
    'child_work_spec_ref', 'attempt_id', 'claim_id', 'epoch',
    'registration_record_digest', 'reservation_record_digest',
    'failed_revision', 'unknown_record_digest', 'host_attestation_ref',
    'original_result_ref', 'store_basis_ref', 'composition_ref',
    'producer_binding', 'attestor_id', 'source_refs', 'input_refs',
    'boundary', 'conclusion', 'subject_digest', 'review_refs',
    'supervision_ref'})
# partial：真实 S/Q 已 spawn 停；显式承接旧 consume 100，选择 S 复用/Q2 后继/SUP 新提案。
PARTIAL_PROOF_KIND = 'bounded_legacy_review_control_partial_stopped_attestation'
PARTIAL_DECISION = 'ACCEPT_PARTIAL_REVIEW_SUBJECT'
PARTIAL_BOUNDARY = 'partial_review_spawned_children_stopped'
PARTIAL_CONCLUSION = 'spawned_and_stopped'
PARTIAL_KEYS = frozenset({
    'schema', 'proof_kind', 'root', 'store_identity', 'config_digest',
    'project_id', 'binding_digest', 'work_ref', 'registration_record_digest',
    'failed_revision', 'unknown_record_digest',
    'previous_consumed_recovery_digest', 'selections', 'successor',
    'supervision_plan', 'original_result_ref', 'composition_ref',
    'producer_binding', 'attestor_id', 'source_refs', 'input_refs', 'boundary',
    'conclusion', 'subject_digest', 'review_refs', 'supervision_ref'})
PARTIAL_SELECTION_KEYS = frozenset({
    'work_ref', 'role_instance_id', 'seat_kind', 'mode', 'attempt_id',
    'claim_id', 'epoch', 'permit_record_digest', 'start_record_digest',
    'stop_record_digest', 'release_record_digest', 'terminal_record_digest',
    'opinion_record_digest'})
PARTIAL_SUCCESSOR_KEYS = frozenset({
    'work_ref', 'role_instance_id', 'attempt_id', 'session_id', 'log_dir',
    'cwd', 'profile_target', 'manifest_construction_source_ref',
    'delivery_record_digest', 'verification_refs'})
PARTIAL_SUPERVISION_KEYS = frozenset({
    'work_ref', 'role_instance_id', 'attempt_id', 'session_id', 'log_dir',
    'cwd', 'manifest_construction_source_ref'})
# mode=successor 的既有 selection 两键语义（不扩键）：native registry stop + 已释放 claim。
PARTIAL_SUCCESSOR_STOP_SEMANTICS = 'native_registry_stop_and_released_claim'


def read(ref):
    from agent_coop import work_dispatch
    return work_dispatch._read_json(ref)


def verified_ref(ref):
    from agent_coop import project_execution_contracts as contracts, resource_policy
    value = contracts._ref(ref)
    try:
        resource_policy.read_ref(value)
    except (OSError, ValueError, TypeError) as error:
        raise ConfigError('recovery_evidence_unreadable') from error
    return value


def _signed_row(row, code):
    from agent_coop.store import canonical_digest
    if (not isinstance(row, dict) or row.get('record_digest')
            != canonical_digest({key: value for key, value in row.items()
                                 if key != 'record_digest'})):
        raise ConfigError(code)


def _validate_reviews(proof, decision=REVIEW_DECISION):
    """两独立内容票（精确 decision+subject）+独立SUP；拒同人/自审/缺SUP。"""
    from agent_coop import project_execution_contracts as contracts
    refs = proof['review_refs']
    if not isinstance(refs, list) or len(refs) != 2:
        raise ConfigError('recovery_review_count')
    subject = proof['subject_digest']
    attestor = contracts._text(proof['attestor_id'])
    seen = set()
    for ref in refs:
        verified_ref(ref)
        opinion = read(ref)
        contracts._mapping(opinion, REVIEW_KEYS)
        if (opinion['schema'] != REVIEW_SCHEMA
                or opinion['decision'] != decision
                or opinion['role'] != 'content'
                or contracts._digest(opinion['subject_digest']) != subject):
            raise ConfigError('recovery_review_opinion')
        reviewer = contracts._text(opinion['reviewer_id'])
        if reviewer == attestor or reviewer in seen:
            raise ConfigError('recovery_review_independence')
        seen.add(reviewer)
    verified_ref(proof['supervision_ref'])
    supervision = read(proof['supervision_ref'])
    contracts._mapping(supervision, SUPERVISION_KEYS)
    if (supervision['schema'] != SUPERVISION_SCHEMA
            or supervision['decision'] != SUPERVISION_DECISION
            or contracts._digest(supervision['subject_digest']) != subject):
        raise ConfigError('recovery_supervision')
    supervisor = contracts._text(supervision['supervisor_id'])
    if supervisor == attestor or supervisor in seen:
        raise ConfigError('recovery_supervision_independence')


def _validate_identity(store, state, request, observation, proof, work_spec,
                       permit_obs, reserved):
    """原身份/链/未知 exitNone 与同 root/config/project/binding/claim/permit/start。"""
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_execution_read as reader
    from agent_coop.paths import canonical_absolute
    config = state.get('config') or {}
    if canonical_absolute(contracts._text(proof['root'])) != canonical_absolute(store.root):
        raise ConfigError('recovery_proof_root')
    if (proof['store_identity'] != config.get('store_identity')
            or proof['config_digest'] != state.get('config_digest')):
        raise ConfigError('recovery_proof_config')
    if (proof['project_id'] != work_spec['project_id']
            or proof['binding_digest'] != work_spec['execution_root_ref']['binding_digest']):
        raise ConfigError('recovery_proof_binding')
    if (proof['work_ref'] != request['work_ref']
            or proof['attempt_id'] != observation['attempt_id']
            or proof['claim_id'] != observation['claim_id']
            or contracts._revision(proof['epoch']) != observation['epoch']):
        raise ConfigError('recovery_proof_identity')
    if (proof['registration_record_digest'] != reserved['registration_record_digest']
            or proof['reservation_record_digest'] != permit_obs['reservation_record_digest']
            or proof['permit_record_digest'] != observation['permit_record_digest']
            or proof['start_record_digest'] != observation['start_record_digest']):
        raise ConfigError('recovery_proof_chain')
    if (contracts._revision(proof['failed_revision']) != observation['failed_revision']
            or proof['unknown_record_digest'] != observation['unknown_record_digest']):
        raise ConfigError('recovery_proof_failure')
    if contracts._ref(proof['manifest_ref']) != contracts._ref(
            permit_obs['launch_manifest_ref']):
        raise ConfigError('recovery_proof_manifest')
    unknown = reader.document(
        reader.by_digest(state, observation['unknown_record_digest']))
    if (unknown.get('axis') != 'process'
            or (unknown.get('observation') or {}).get('exit_code') is not None
            or unknown.get('work_ref') != request['work_ref']):
        raise ConfigError('recovery_proof_unknown')


def _validate_refs(proof):
    """逐 Ref 原件 SHA：manifest/composition/original_result/source/input/producer。"""
    from agent_coop import project_execution_contracts as contracts
    for ref in (proof['manifest_ref'], proof['composition_ref'],
                proof['original_result_ref']):
        verified_ref(ref)
    for group in (proof['source_refs'], proof['input_refs']):
        if not isinstance(group, list) or not group:
            raise ConfigError('recovery_proof_refs')
        for item in group:
            verified_ref(item)
    producer = contracts._code(proof['producer_binding'])
    verified_ref({'path': producer['path'], 'sha256': producer['sha256']})
    contracts._text(proof['attestor_id'])


def validate_proof(store, state, request, observation):
    """authorize/consume 共用的完整证据闭集；返回已核 proof 正文。"""
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_execution_read as reader
    from agent_coop import project_prestart_composition as composition
    from agent_coop import project_prestart_partial as partial
    from agent_coop.store import canonical_digest
    proof = read(observation['evidence_ref'])
    if isinstance(proof, dict) and proof.get('proof_kind') == PARTIAL_PROOF_KIND:
        return partial._validate_partial_proof(
            store, state, request, observation, proof)
    if isinstance(proof, dict) and proof.get('proof_kind') == REVIEW_PROOF_KIND:
        return composition._validate_review_control_proof(
            store, state, request, observation, proof)
    contracts._mapping(proof, PROOF_KEYS)
    if proof['schema'] != PROOF_SCHEMA or proof['proof_kind'] not in PROOF_KINDS:
        raise ConfigError('recovery_proof_kind')
    if proof['boundary'] != 'before_popen_call' or proof['conclusion'] != 'not_started':
        raise ConfigError('recovery_proof_boundary')
    body = {key: value for key, value in proof.items()
            if key not in ('subject_digest', 'review_refs', 'supervision_ref')}
    if contracts._digest(proof['subject_digest']) != canonical_digest(body):
        raise ConfigError('recovery_proof_subject')
    context = reader.permit_context(
        store, state, observation['permit_record_digest'], False)
    permit_obs = reader.document(context['permit_record'])['observation']
    reserve = reader.execution_op(
        state, permit_obs['reservation_record_digest'], 'reserve')
    reserved = reader.document(reserve)['observation']
    _validate_identity(store, state, request, observation, proof,
                       context['work_spec'], permit_obs, reserved)
    _validate_refs(proof)
    if proof['proof_kind'] == 'bounded_legacy_control_flow_attestation':
        composition._legacy_producer(proof)
    _validate_reviews(proof)
    return proof


def validate_code_reception(ref, receiver, source_head):
    """按实际 owner 闭集核 CODE 接收 ACCEPT；拒 REJECT/PASS/错 receiver/head/假 schema。"""
    from agent_coop import project_execution_contracts as contracts
    document = read(ref)
    if not isinstance(document, dict):
        raise ConfigError('recovery_code_reception')
    if document.get('schema') == RECEPTION_SCHEMA:
        if document.get('decision') != RECEPTION_DECISION:
            raise ConfigError('recovery_code_reception')
    elif set(document) == RECEPTION_PROJECTION:
        if document.get('decision') != 'ACCEPT':
            raise ConfigError('recovery_code_reception')
    else:
        raise ConfigError('recovery_code_reception')
    if (contracts._text(document.get('receiver_id')) != contracts._text(receiver)
            or contracts._text(document.get('source_head'))
            != contracts._text(source_head)):
        raise ConfigError('recovery_code_reception')


# 兼容 re-export：原模块全部常量与 `_` helper 仍绑定在本模块，外部 import/patch 目标不变。
from .project_prestart_composition import (  # noqa: E402
    _legacy_binding, _legacy_producer, _review_source_layer,
    _validate_review_composition, _validate_review_control_proof,
    _validate_review_identity, _validate_review_refs, validate_composition)
from .project_prestart_partial import (  # noqa: E402
    _partial_children, _partial_fresh, _partial_identity, _partial_refs,
    _partial_reuse, _partial_successor, _validate_partial_proof)

__all__ = [
    'PROOF_SCHEMA', 'PROOF_KINDS', 'REVIEW_SCHEMA', 'REVIEW_DECISION',
    'SUPERVISION_SCHEMA', 'SUPERVISION_DECISION', 'COMPOSITION_SCHEMA',
    'RECEPTION_SCHEMA', 'RECEPTION_DECISION', 'validate_proof',
    'validate_composition', 'validate_code_reception', 'read', 'verified_ref',
    'REVIEW_PROOF_KIND', 'REVIEW_BOUNDARY', 'REVIEW_CONTROL_DECISION',
    'REVIEW_CONTROL_KEYS', 'PARTIAL_PROOF_KIND', 'PARTIAL_DECISION',
    'PARTIAL_BOUNDARY', 'PARTIAL_CONCLUSION', 'PARTIAL_KEYS',
    'PARTIAL_SELECTION_KEYS', 'PARTIAL_SUCCESSOR_KEYS',
    'PARTIAL_SUPERVISION_KEYS', 'PARTIAL_SUCCESSOR_STOP_SEMANTICS']
