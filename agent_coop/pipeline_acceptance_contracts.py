"""R 接受 DTO 的闭集 owner：policy、authority 与 observation 值形校验。

范围：仅纯 shape/闭集/摘要复算；不读文件、不核 Root/SourceUse 真实性、不写
Store、不生成 adoption/accept 票。前驱是否等于当前 LC 行由 pipeline_acceptance
的纯选链与后续 LC 事务核对；本模块只保证摘要值形（合法非零 SHA256）。

维护：本模块是 pipeline-acceptance-policy/authority/observation 的唯一 DTO
owner；私有 helper 与常量保留原名，供后续 authority/LC 薄接复用。原
validate_policy/validate_observation 由 pipeline_acceptance 兼容导出。
来源：pipeline-acceptance-qualified-contract 2dd9025d 与作者补正 b44dca06。
"""
import copy

from agent_coop import goal_scope
from agent_coop.authority_guard import ConfigError
from agent_coop.lifecycle_axes import digest, mapping, revision, text
from agent_coop.store import canonical_digest
from agent_coop.store_opinion import (
    KINDS as REVIEW_KINDS, POLICY_KEYS as REVIEW_POLICY_KEYS,
    SLOT_KEYS as REVIEW_SLOT_KEYS)

AXIS = 'pipeline_acceptance'
POLICY_SCHEMA = 'pipeline-acceptance-policy/1'
POLICY_MODE = 'linear-review-gated/1'
AUTHORITY_SCHEMA = 'pipeline-acceptance-authority/1'
REVIEW_POLICY_SCHEMA = 'stage-review-policy-pin/1'
VERIFICATION_SCHEMA = 'pipeline-verification-result/1'
REQUIRED_READ_CATEGORIES = (
    'candidate_source', 'input_bundle', 'delivery', 'verification')
OPERATIONS = ('adopt', 'revoke', 'accept')
POLICY_KEYS = frozenset({
    'schema', 'mode', 'policy_id', 'revision', 'project_id', 'binding_digest',
    'goal_id', 'plan_ref', 'author_work_ref', 'review_work_refs',
    'successor_work_ref', 'review_policy_ref', 'review_policy',
    'required_read_categories', 'verification_checks', 'blocker_policy_ref',
    'policy_digest'})
AUTHORITY_KEYS = frozenset({
    'schema', 'root', 'project_id', 'binding_digest', 'origin_authority_ref',
    'author_id', 'receiver_id', 'controller_id', 'controller_binding',
    'policy_digest', 'purpose'})
OBSERVATION_KEYS = frozenset({
    'operation', 'policy_ref', 'policy', 'authority_ref', 'authority',
    'source_use_ref', 'previous_record_digest', 'grant_ref',
    'delivery_record_digest', 'opinion_record_digests', 'verification_refs',
    'goal_context'})
CONTROLLER_KEYS = frozenset({'path', 'sha256', 'code_sha256'})
CHECK_KEYS = frozenset({'check_id', 'command_digest', 'producer_binding'})
VERIFICATION_KEYS = frozenset({
    'schema', 'check_id', 'delivery_record_digest', 'subject_sha256',
    'input_digest', 'source_refs', 'command_digest', 'process_receipt_digest',
    'exit_code', 'artifact_refs', 'producer_binding'})


def _file_ref(value):
    mapping(value, {'path', 'sha256'})
    return {'path': text(value['path']), 'sha256': digest(value['sha256'])}


def _binding(value):
    mapping(value, CONTROLLER_KEYS)
    text(value['path'])
    digest(value['sha256'])
    digest(value['code_sha256'])
    return copy.deepcopy(value)


def _review_refs(review_policy):
    mapping(review_policy, REVIEW_POLICY_KEYS)
    if review_policy['schema'] != REVIEW_POLICY_SCHEMA:
        raise ConfigError('schema_unknown')
    text(review_policy['policy_id'])
    if revision(review_policy['revision']) <= 0:
        raise ConfigError('type_invalid')
    slots = review_policy['slots']
    if not isinstance(slots, list) or len(slots) < 4:
        raise ConfigError('type_invalid')
    kinds = []
    for slot in slots:
        mapping(slot, REVIEW_SLOT_KEYS)
        for key in ('slot_id', 'kind', 'profile_role'):
            text(slot[key])
        if slot['kind'] not in REVIEW_KINDS:
            raise ConfigError('type_invalid')
        kinds.append(slot['kind'])
    if (kinds.count('author') != 1 or kinds.count('supervision') != 1
            or kinds.count('content') < 2):
        raise ConfigError('type_invalid')
    roles = [slot['profile_role'] for slot in slots]
    if len(set(roles)) != len(roles):
        raise ConfigError('identity_conflict')
    return [slot for slot in slots if slot['kind'] != 'author']


def validate_policy(policy):
    """校验 policy 闭集、固定值、评审席覆盖与 policy_digest；纯函数。"""
    if not isinstance(policy, dict):
        raise ConfigError('type_invalid')
    mapping(policy, POLICY_KEYS)
    if policy['schema'] != POLICY_SCHEMA:
        raise ConfigError('schema_unknown')
    if policy['mode'] != POLICY_MODE:
        raise ConfigError('type_invalid')
    text(policy['policy_id'])
    if revision(policy['revision']) <= 0:
        raise ConfigError('type_invalid')
    text(policy['project_id'])
    digest(policy['binding_digest'])
    text(policy['goal_id'])
    _file_ref(policy['plan_ref'])
    _file_ref(policy['review_policy_ref'])
    _file_ref(policy['blocker_policy_ref'])
    author = text(policy['author_work_ref'])
    successor = text(policy['successor_work_ref'])
    for work_ref in (author, successor):
        if not work_ref.startswith('step:') or len(work_ref) == 5:
            raise ConfigError('type_invalid')
    refs = _review_refs(policy['review_policy'])
    given = policy['review_work_refs']
    if not isinstance(given, list):
        raise ConfigError('type_invalid')
    given = [text(item) for item in given]
    for work_ref in given:
        if not work_ref.startswith('step:') or len(work_ref) == 5:
            raise ConfigError('type_invalid')
    if len(given) != len(refs) or len(set(given)) != len(given):
        raise ConfigError('review_seat_mismatch')
    if author == successor or author in given or successor in given:
        raise ConfigError('identity_conflict')
    categories = policy['required_read_categories']
    if (not isinstance(categories, list)
            or tuple(categories) != REQUIRED_READ_CATEGORIES):
        raise ConfigError('type_invalid')
    checks = policy['verification_checks']
    if not isinstance(checks, list) or not checks:
        raise ConfigError('type_invalid')
    seen = set()
    for check in checks:
        mapping(check, CHECK_KEYS)
        check_id = text(check['check_id'])
        if check_id in seen:
            raise ConfigError('identity_conflict')
        seen.add(check_id)
        digest(check['command_digest'])
        _binding(check['producer_binding'])
    digest(policy['policy_digest'])
    body = {key: value for key, value in policy.items() if key != 'policy_digest'}
    if policy['policy_digest'] != canonical_digest(body):
        raise ConfigError('digest_invalid')
    return copy.deepcopy(policy)


_POLICY_SUCCESSOR_FREE = frozenset({
    'revision', 'verification_checks', 'policy_digest'})
_CHECK_SUCCESSOR_FREE = frozenset({'command_digest', 'producer_binding'})


def validate_policy_successor(previous, successor):
    """仅 verification-only 后继：两份先各自 validate_policy（含 digest 复算）。

    revision 恰为旧值 +1；POLICY_KEYS 除 revision/verification_checks/policy_digest
    外逐值相同；verification_checks 条数、顺序与 check_id 一致，逐 check 只允许
    command_digest 与 producer_binding 改变。纯值判定，不读 Store/文件，不改原
    validate_policy 单文行为。返回 normalised successor 的 deepcopy。
    """
    previous = validate_policy(previous)
    successor = validate_policy(successor)
    if successor['revision'] != previous['revision'] + 1:
        raise ConfigError('policy_revision_not_successor')
    for key in POLICY_KEYS - _POLICY_SUCCESSOR_FREE:
        if previous[key] != successor[key]:
            raise ConfigError('policy_field_change')
    old_checks = previous['verification_checks']
    new_checks = successor['verification_checks']
    if len(old_checks) != len(new_checks):
        raise ConfigError('policy_check_count_change')
    for old, new in zip(old_checks, new_checks):
        if old['check_id'] != new['check_id']:
            raise ConfigError('policy_check_order_change')
        for field in CHECK_KEYS - _CHECK_SUCCESSOR_FREE:
            if old[field] != new[field]:
                raise ConfigError('policy_check_field_change')
    return copy.deepcopy(successor)


def review_slots_by_work_ref(policy):
    """Validated policy -> 精确 WorkRef -> 完整 slot（含 author，非 author 按声明次序）。"""
    policy = validate_policy(policy)
    slots = policy['review_policy']['slots']
    author = next(slot for slot in slots if slot['kind'] == 'author')
    non_author = [slot for slot in slots if slot['kind'] != 'author']
    result = {policy['author_work_ref']: copy.deepcopy(author)}
    for work_ref, slot in zip(policy['review_work_refs'], non_author):
        result[work_ref] = copy.deepcopy(slot)
    return result


def legacy_seat_for_work_ref(slots, work_ref):
    """旧 v1 纯 seat/author_ref 推导：保持原检查顺序与原错误码，不读 Store。"""
    if (not isinstance(work_ref, str) or not work_ref.startswith('step:')
            or len(work_ref) == 5):
        return None, None, 'seat_role_unbound'
    role = work_ref[5:]
    matches = [slot for slot in slots if slot['profile_role'] == role]
    if len(matches) != 1:
        return None, None, 'seat_role_unbound'
    seat = matches[0]
    if seat['kind'] == 'author':
        return None, None, 'author_cannot_opine'
    author_slot = next(slot for slot in slots if slot['kind'] == 'author')
    return seat, 'step:' + author_slot['profile_role'], None


def _authority(value, policy):
    mapping(value, AUTHORITY_KEYS)
    if value['schema'] != AUTHORITY_SCHEMA:
        raise ConfigError('schema_unknown')
    text(value['root'])
    if (value['project_id'] != policy['project_id']
            or value['binding_digest'] != policy['binding_digest']
            or value['policy_digest'] != policy['policy_digest']):
        raise ConfigError('identity_conflict')
    if value['purpose'] != 'linear_review_gated_only':
        raise ConfigError('type_invalid')
    text(value['author_id'])
    text(value['receiver_id'])
    text(value['controller_id'])
    if value['author_id'] == value['receiver_id']:
        raise ConfigError('identity_conflict')
    _file_ref(value['origin_authority_ref'])
    _binding(value['controller_binding'])
    return copy.deepcopy(value)


def _previous(value, allow_none):
    """前驱仅核值形：首次 adopt 为 None，其余为合法非零 SHA256。"""
    if value is None:
        if allow_none:
            return None
        raise ConfigError('type_invalid')
    digest(value)
    if value == '0' * 64:
        raise ConfigError('digest_invalid')
    return value


def validate_observation(value, work_ref):
    """按 §3 十二键校验 observation；adopt 首次 None 或撤回后非零摘要均合法。"""
    mapping(value, OBSERVATION_KEYS)
    operation = value['operation']
    if operation not in OPERATIONS:
        raise ConfigError('type_invalid')
    policy = validate_policy(value['policy'])
    _file_ref(value['policy_ref'])
    _file_ref(value['authority_ref'])
    authority = _authority(value['authority'], policy)
    _file_ref(value['source_use_ref'])
    previous = _previous(value['previous_record_digest'], operation == 'adopt')
    grant_ref = _file_ref(value['grant_ref'])
    delivery = value['delivery_record_digest']
    if delivery is not None:
        digest(delivery)
    opinions = value['opinion_record_digests']
    if not isinstance(opinions, list):
        raise ConfigError('type_invalid')
    for item in opinions:
        digest(item)
    if len(set(opinions)) != len(opinions):
        raise ConfigError('identity_conflict')
    verifications = value['verification_refs']
    if not isinstance(verifications, list):
        raise ConfigError('type_invalid')
    verifications = [_file_ref(item) for item in verifications]
    context = value['goal_context']
    if context is not None:
        context = goal_scope._context(context)
    expected = (f"project:{policy['project_id']}:pipeline:{policy['policy_id']}"
                if operation != 'accept' else policy['author_work_ref'])
    if work_ref != expected:
        raise ConfigError('work_ref_mismatch')
    if operation == 'adopt':
        if delivery is not None or opinions or verifications:
            raise ConfigError('type_invalid')
        if (not isinstance(context, dict) or context.get('action') != 'advance'
                or context.get('work_ref') != policy['author_work_ref']):
            raise ConfigError('goal_context_mismatch')
    elif operation == 'revoke':
        if context is not None:
            raise ConfigError('type_invalid')
        if delivery is not None or opinions or verifications:
            raise ConfigError('type_invalid')
    else:
        if delivery is None:
            raise ConfigError('type_invalid')
        if not opinions or not verifications:
            raise ConfigError('type_invalid')
        if (not isinstance(context, dict) or context.get('action') != 'accept'
                or context.get('work_ref') != policy['author_work_ref']):
            raise ConfigError('goal_context_mismatch')
    return {
        'operation': operation, 'policy_ref': _file_ref(value['policy_ref']),
        'policy': policy, 'authority_ref': _file_ref(value['authority_ref']),
        'authority': authority,
        'source_use_ref': _file_ref(value['source_use_ref']),
        'previous_record_digest': previous, 'grant_ref': grant_ref,
        'delivery_record_digest': delivery,
        'opinion_record_digests': list(opinions),
        'verification_refs': verifications, 'goal_context': context}
