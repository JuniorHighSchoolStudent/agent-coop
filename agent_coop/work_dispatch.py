"""PC2/C4 work_dispatch：模式 WorkSpec 登记、登记读回与受信 Controller 证明。

范围：work_dispatch 轴 register 的 proceed 归约（同 LC/CAS 内加 pending step）、
已登记工作的读回，以及 ProjectExecutionGate 对 Root 域/预像/实例/当前来源的真实
核验。不做第二事务、不复制分类器/信封、不写 SQL、不调用模型、不取 caller True。
跨包接口固定：validate_work_spec / apply_registration / read_registered_work /
ProjectExecutionGate。来源：project-execution-qualified-contract §2/§3/§6。
"""
import copy
import json

from agent_coop.authority_guard import ConfigError
from agent_coop.store import canonical_digest
from agent_coop.paths import canonical_absolute
from agent_coop import project_execution_contracts as contracts
from agent_coop.work_dispatch_authority import (
    AUTHORITY_SCHEMA, SOURCE_USE_SCHEMA, SOURCE_USE_DECISION, GRANT_SCHEMA,
    GRANT_DECISION, OPERATIONS, AUTHORITY_KEYS, SOURCE_USE_KEYS, GRANT_KEYS,
    PROOF_KEYS, SUBJECT_KEYS, _reject_constant, _no_duplicates, _loads,
    _read_json, _read_verified, _load_authority, _load_source_use, _load_grant,
    _verify_proof, _require_goal, _registration_preimage, _read_spec,
    _validated_batch, _child_map)
from agent_coop.work_dispatch_proofs import (
    _EFFECT_KEYS, _LIVE_OPERATIONS, _CARRIER_IDENTITY_KEYS, _claim_rows,
    _typed_rows, _carrier_identities, _carrier_rows, _effect_receipts,
    _review_descendants, _aborted_claim_ids, _work_claims, _amend_effects,
    _effect_carriers, _validate_effect_issuance, _bind_effect_attempt,
    _effect_owners, _effect_work, _validate_effect_pins, _exact_effect_claim,
    _effect_matches)
from agent_coop.work_dispatch_registration import (
    _check_child_binding, _wd_rows, _validated_wd_rows, _chain_leaves,
    _amendment_preimage, _policy_target_key, _policy_cohort, _retry_read,
    _same_anchor, _require_consumed_match, _guard_amend_item,
    _require_policy_target)

AXIS = 'work_dispatch'
REQUEST_SCHEMA = contracts.REGISTRATION_SCHEMA
ENVELOPE_SCHEMA = 'lifecycle-receipt-store-record/1'
ENVELOPE_KEYS = frozenset({
    'schema', 'record_digest', 'idempotency_key', 'request_digest',
    'store_revision', 'document'})

# 兼容导出：WorkSpec 闭集 owner 仍在 project_execution_contracts。
validate_work_spec = contracts.validate_work_spec


class ProjectExecutionGate:
    """受信 Controller：真实核 Root 域/预像/实例/当前来源后签发闭集 proof。"""

    def __init__(self, authority_ref, source_use_ref):
        self.authority_ref = contracts._ref(authority_ref)
        self.source_use_ref = contracts._ref(source_use_ref)

    def verify(self, subject):
        if not isinstance(subject, dict) or set(subject) != SUBJECT_KEYS:
            raise ConfigError('controller_subject_shape')
        from agent_coop import resource_policy
        authority = _load_authority(self.authority_ref)
        if canonical_absolute(subject['root']) != canonical_absolute(
                authority['root']):
            raise ConfigError('authority_root_mismatch')
        if subject['project_id'] != authority['project_id']:
            raise ConfigError('authority_project_mismatch')
        if subject['binding_digest'] != authority['binding_digest']:
            raise ConfigError('authority_binding_mismatch')
        if contracts._ref(subject['authority_ref']) != self.authority_ref:
            raise ConfigError('subject_authority_mismatch')
        if contracts._ref(subject['source_use_ref']) != self.source_use_ref:
            raise ConfigError('subject_source_use_mismatch')
        if contracts._ref(subject['origin_authority_ref']) != authority['origin_authority_ref']:
            raise ConfigError('subject_origin_mismatch')
        if resource_policy.controller_binding(self) != authority['controller_binding']:
            raise ConfigError('gate_controller_binding_drift')
        _load_source_use(self.source_use_ref, self.authority_ref, authority,
                         subject['operation'])
        grant = _load_grant(subject['grant_ref'], self.authority_ref,
                            self.source_use_ref, authority)
        if grant['expected_config_digest'] != subject['config_digest']:
            raise ConfigError('grant_config_drift')
        if grant['expected_revision'] != subject['revision']:
            raise ConfigError('grant_revision_mismatch')
        if grant['request_preimage'] != subject['request_preimage']:
            raise ConfigError('grant_preimage_mismatch')
        return {'subject_digest': canonical_digest(subject),
                'controller_id': authority['controller_id'],
                'actor_id': authority['receiver_id'], 'scope_complete': True,
                'issuer_authority_ref': self.authority_ref,
                'origin_authority_ref': authority['origin_authority_ref'],
                'source_use_ref': self.source_use_ref,
                'grant_ref': subject['grant_ref']}

    def __call__(self, axis, subject):
        if axis != AXIS:
            raise ConfigError('type_invalid')
        return self.verify(subject)


def _retired_pin_carriers(state, receipts, relevant, *, checked_lifecycle_rows=None):
    """只消费已签完整退出见证，保留原 pin/issuance 字节，不信 released 标签。"""
    from agent_coop import formal_pin_exit, project_execution_read as reader
    retired = set()
    for release in receipts:
        document = release['document']
        if (document.get('axis') != 'project_execution'
                or document.get('work_ref') not in relevant):
            continue
        observation = document['observation']
        if (observation.get('operation') != contracts.ABORT_OPERATION
                or observation.get('reason') != formal_pin_exit.REASON):
            continue
        request = {'schema': contracts.EXECUTION_SCHEMA,
                   'idempotency_key': release['idempotency_key'], **document}
        claim = reader.claim(state, observation['claim_id'])
        retired.update(formal_pin_exit.require_retired(
            state, claim, release, request,
            checked_lifecycle_rows=checked_lifecycle_rows))
    return retired


def _require_no_execution_effects(data, receipts, relevant, code, *,
                                  exact_subject=None, state=None,
                                  checked_lifecycle_rows=None):
    attempt_claims = {} if exact_subject is not None else None
    retired = frozenset()
    if state is not None:
        from agent_coop import verification_prestart_successor as prestart
        retired = prestart.retired_claims(
            state, relevant, checked_lifecycle_rows=checked_lifecycle_rows)
    owners, attempts = _effect_owners(data, receipts, attempt_claims=attempt_claims)
    exact_claim = (_exact_effect_claim(exact_subject, relevant, owners, attempts,
                                       attempt_claims)
                   if exact_subject is not None else None)
    pins, carriers = _effect_carriers(data)
    _validate_effect_pins(pins, owners, attempts)
    retired = _retired_pin_carriers(
        state, receipts, relevant, checked_lifecycle_rows=checked_lifecycle_rows)
    for row in carriers:
        if (canonical_digest(row) not in retired
                and _effect_matches(row, relevant, owners, attempts,
                                    exact_claim, attempt_claims)):
            raise ConfigError(code)
    for row in receipts:
        document = row['document']
        observation = document['observation']
        if (document.get('axis') == 'project_execution'
                and observation.get('operation') in ('permit', 'start')
                and observation.get('claim_id') in retired):
            continue  # 仅准确已签退役 tuple 的旧 permit/start；不豁免整 work。
        if (document.get('axis') == 'project_execution'
                and document['observation'].get('operation') in _LIVE_OPERATIONS
                and _effect_matches(row, relevant, owners, attempts,
                                    exact_claim, attempt_claims)):
            raise ConfigError(code)


def _require_amendable(state, work_ref):
    data = state.get('data') if isinstance(state, dict) else None
    if not isinstance(data, dict):
        raise ConfigError('type_invalid')
    receipts = _effect_receipts(data)
    relevant = {work_ref} | _review_descendants(state, work_ref)
    work_claims = _work_claims(data, receipts, relevant)
    claim_ids = {row['claim_id'] for row in work_claims
                 if isinstance(row.get('claim_id'), str)}
    _amend_effects(data, receipts, relevant, claim_ids, state=state)


def _validated_envelope(row):
    """复算原 work_dispatch LC envelope 的形状/request_digest/record_digest。"""
    if not isinstance(row, dict) or set(row) != ENVELOPE_KEYS:
        raise ConfigError('lifecycle_record_invalid')
    if row['schema'] != ENVELOPE_SCHEMA:
        raise ConfigError('schema_unknown')
    if isinstance(row['store_revision'], bool) or type(row['store_revision']) is not int:
        raise ConfigError('type_invalid')
    body = {key: value for key, value in row.items() if key != 'record_digest'}
    if row['record_digest'] != canonical_digest(body):
        raise ConfigError('record_digest_invalid')
    document = row['document']
    if not isinstance(document, dict):
        raise ConfigError('type_invalid')
    request = {'schema': contracts.REGISTRATION_SCHEMA,
               'idempotency_key': row['idempotency_key'], **document}
    normalized = contracts.validate_registration_request(request)
    if canonical_digest(normalized) != row['request_digest']:
        raise ConfigError('request_digest_invalid')
    return normalized


def _matched_spec(document, work_ref):
    observation = document['observation']
    match, seen, project = None, set(), None
    for ref in observation['work_spec_refs']:
        spec = _read_spec(ref)
        if spec['work_ref'] in seen:
            raise ConfigError('duplicate_work_ref')
        seen.add(spec['work_ref'])
        if project is None:
            project = spec['project_id']
        elif spec['project_id'] != project:
            raise ConfigError('project_mismatch')
        if spec['work_ref'] == work_ref:
            match = (ref, spec)
    if match is None:
        return None
    if document['work_ref'] != 'project:' + match[1]['project_id'] + ':execution':
        raise ConfigError('work_ref_mismatch')
    return match


def read_registered_work(store, state, work_ref):
    """沿唯一有效末叶返回原兼容四字段；无修订时就是原 register 行。"""
    if not isinstance(work_ref, str) or not work_ref.startswith('step:'):
        raise ConfigError('type_invalid')
    leaf = _chain_leaves(state).get(work_ref)
    if leaf is None:
        raise ConfigError('work_not_registered')
    return {'registration_record': copy.deepcopy(leaf['row']),
            'work_spec_ref': copy.deepcopy(leaf['spec_ref']),
            'work_spec': _read_spec(leaf['spec_ref']),
            'pipeline_policy_ref': copy.deepcopy(leaf['policy_ref'])}


def _apply_amendment(store, state, next_revision, document, request,
                     controller_check):
    raise NotImplementedError('Amendment extraction is incomplete')


def apply_registration(store, state, next_revision, request, controller_check):
    raise NotImplementedError('Registration extraction is incomplete')


__all__ = [
    'AXIS', 'REQUEST_SCHEMA', 'ProjectExecutionGate', 'apply_registration',
    'read_registered_work', 'validate_work_spec']
