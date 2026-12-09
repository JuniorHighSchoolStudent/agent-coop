"""历史 revision 纠偏轴：受权、CAS 与可证明的原 append 校验。

范围：只替换 state['history_index'] 目标 stub 的 terminal_revision。
维护：本模块是 history_revision 轴的唯一 owner；Store 仍只用原 lifecycle 门面。
不接收任意历史编辑：每条必须等于可核验原 event 的 append 依据。
"""
import copy
import hashlib

from agent_coop.authority_guard import ConfigError
from agent_coop.resource_policy import authorize, selected_policy
from agent_coop.store import canonical_digest

AXIS = 'history_revision'
REQUEST_SCHEMA = 'history-revision-correction-request/1'
EVENT_SCHEMA = 'stage-event/1'
OBSERVATION_KEYS = frozenset({'owner', 'policy_digest', 'corrections'})
CORRECTION_KEYS = frozenset({
    'work_ref', 'semantic_key', 'old_terminal_revision', 'terminal_revision',
    'target_digest', 'basis_event_revision', 'basis_event_sha256'})
CORRECTION_FIELDS = (
    'work_ref', 'semantic_key', 'old_terminal_revision', 'terminal_revision',
    'target_digest', 'basis_event_revision', 'basis_event_sha256')
PROOF_REQUIRED = frozenset({
    'controller_id', 'subject_digest', 'actor_id', 'owner',
    'policy_digest', 'input_digest', 'scope_complete'})
PROOF_KEYS = PROOF_REQUIRED | {'source'}
SUPPORTED_SEMANTIC = frozenset({'acceptance', 'inventory'})
TARGET_PREFIX = 'resource:'
MAX_BATCH = 16
MAX_CAP = 65536
_HEX = frozenset('0123456789abcdef')


def _text(value):
    if (not isinstance(value, str) or not value or len(value) > 512
            or '\n' in value or '\r' in value):
        raise ConfigError('type_invalid')


def _digest(value):
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in _HEX for char in value)):
        raise ConfigError('type_invalid')


def _int(value):
    if isinstance(value, bool) or type(value) is not int or value < 0:
        raise ConfigError('type_invalid')


def _mapping(value, keys):
    if not isinstance(value, dict):
        raise ConfigError('type_invalid')
    if set(value) != keys:
        raise ConfigError('missing_field' if keys - set(value) else 'unknown_field')


def validate_observation(value):
    """闭集 observation：owner/policy_digest/corrections（1..16，身份不重复）。"""
    _mapping(value, OBSERVATION_KEYS)
    _text(value['owner'])
    _digest(value['policy_digest'])
    return {'owner': value['owner'], 'policy_digest': value['policy_digest'],
            'corrections': _corrections(value['corrections'])}


def _corrections(value):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_BATCH:
        raise ConfigError('type_invalid')
    seen = set()
    return [_correction(item, seen) for item in value]


def _correction(item, seen):
    _mapping(item, CORRECTION_KEYS)
    _text(item['work_ref'])
    _text(item['semantic_key'])
    _int(item['old_terminal_revision'])
    _int(item['terminal_revision'])
    _int(item['basis_event_revision'])
    _digest(item['target_digest'])
    _digest(item['basis_event_sha256'])
    if (not item['work_ref'].startswith(TARGET_PREFIX)
            or item['semantic_key'] not in SUPPORTED_SEMANTIC):
        raise ConfigError('unsupported_target')
    if item['terminal_revision'] != item['basis_event_revision']:
        raise ConfigError('basis_mismatch')
    identity = (item['work_ref'], item['semantic_key'])
    if identity in seen:
        raise ConfigError('identity_conflict')
    seen.add(identity)
    return {key: item[key] for key in CORRECTION_FIELDS}


def subject(document, policy, revision, input_digest):
    """公开、明确的 controller subject；input_digest 是完整原 request 摘要。"""
    _digest(input_digest)
    return {'document': copy.deepcopy(document),
            'authority_ref': copy.deepcopy(policy['authority_ref']),
            'revision': revision,
            'input_digest': input_digest}


def authorize_corrections(state, document, controller_check, expected_revision,
                          request_digest):
    """当前策略 pin + 准确 controller 绑定 + owner/非作者/source/scope 校验。"""
    if not callable(controller_check):
        raise ConfigError('trusted resource controller required')
    _int(expected_revision)
    observation = document['observation']
    value = state.get('data', {}).get('resource_reclaims', {})
    if value.get('active_policy_digest') != observation['policy_digest']:
        raise ConfigError('policy_not_current')
    policy = selected_policy(state, observation['policy_digest'])
    try:
        from agent_coop.resource_evolution import guard_optional
        from agent_coop.resource_policy import read_ref
        guard_optional(state, observation['policy_digest'])
        authority = read_ref(policy['authority_ref'])
    except ValueError as exc:
        raise ConfigError('policy_not_current') from exc
    if not authority:
        raise ConfigError('authority_ref_empty')
    target = subject(document, policy, expected_revision, request_digest)
    proof = authorize(state, controller_check, AXIS, target, selected=policy)
    _validate_proof(proof, observation, document, target, policy)
    return proof


def _validate_proof(proof, observation, document, target, policy):
    if not isinstance(proof, dict):
        raise ConfigError('type_invalid')
    missing = PROOF_REQUIRED - set(proof)
    if missing:
        raise ConfigError('missing_field')
    if set(proof) - PROOF_KEYS:
        raise ConfigError('unknown_field')
    if proof['actor_id'] != observation['owner']:
        raise ConfigError('actor_mismatch')
    if proof['actor_id'] == policy['author_id']:
        raise ConfigError('author_self_review')
    if 'source' in proof and proof['source'] != document['source']:
        raise ConfigError('source_mismatch')
    if proof['owner'] != observation['owner']:
        raise ConfigError('owner_mismatch')
    if proof['policy_digest'] != observation['policy_digest']:
        raise ConfigError('policy_mismatch')
    if proof['input_digest'] != target['input_digest']:
        raise ConfigError('input_mismatch')
    if proof['scope_complete'] is not True:
        raise ConfigError('scope_incomplete')


def apply_corrections(state, store, document, expected_revision):
    """同事务内：当前 stub CAS + 原 event 原文核验后才改 terminal_revision。"""
    _int(expected_revision)
    if state.get('revision') != expected_revision:
        raise ConfigError('revision_conflict')
    history = state.get('history_index')
    if not isinstance(history, list):
        raise ConfigError('history_index_invalid')
    for correction in document['observation']['corrections']:
        _apply_one(state, store, history, correction)


def _apply_one(state, store, history, correction):
    if store is None:
        raise ConfigError('store_required')
    identity = (correction['work_ref'], correction['semantic_key'])
    matches = [stub for stub in history
               if isinstance(stub, dict)
               and (stub.get('work_ref'), stub.get('semantic_key')) == identity]
    if len(matches) != 1:
        raise ConfigError('history_target_invalid')
    stub = matches[0]
    if stub.get('terminal_revision') != correction['old_terminal_revision']:
        raise ConfigError('target_drift')
    if canonical_digest(stub) != correction['target_digest']:
        raise ConfigError('target_digest_mismatch')
    _validate_target(state, correction, stub)
    _verify_basis(store, correction, stub)
    stub['terminal_revision'] = correction['terminal_revision']


def _resource_row(state, work_ref):
    resource_id = work_ref[len(TARGET_PREFIX):]
    rows = state.get('data', {}).get('resource_reclaims', {}).get('rows', {})
    return rows.get(resource_id) if isinstance(rows, dict) else None


def _validate_target(state, correction, stub):
    """首切片仅 completed acceptance/inventory 目标；acceptance 绑定实际接收。"""
    if (stub.get('disposition') != 'completed'
            or stub.get('terminal_basis') != 'completed'):
        raise ConfigError('target_not_completed')
    if correction['semantic_key'] == 'acceptance':
        row = _resource_row(state, correction['work_ref'])
        if not isinstance(row, dict) or row.get('accepted') is not True:
            raise ConfigError('target_not_accepted')
        latest = row.get('latest_acceptance')
        if (not isinstance(latest, dict)
                or latest.get('store_revision') != correction['basis_event_revision']):
            raise ConfigError('target_acceptance_mismatch')


def _verify_basis(store, correction, stub):
    revision = correction['basis_event_revision']
    text = _event_text(store, revision)
    if hashlib.sha256(text.encode('utf-8')).hexdigest() != correction['basis_event_sha256']:
        raise ConfigError('basis_event_digest_mismatch')
    event, duplicate = _parse_event(text)
    if duplicate:
        raise ConfigError('basis_event_duplicate')
    if not isinstance(event, dict) or event.get('schema') != EVENT_SCHEMA:
        raise ConfigError('basis_event_schema')
    header = event.get('revision')
    if isinstance(header, bool) or type(header) is not int or header != revision:
        raise ConfigError('basis_event_revision')
    if set(event) != {'schema', 'revision', 'before_digest', 'after_digest', 'changes'}:
        raise ConfigError('basis_event_shape')
    _digest(event['after_digest'])
    if event['before_digest'] is not None:
        _digest(event['before_digest'])
    changes = event.get('changes')
    if not isinstance(changes, list):
        raise ConfigError('basis_event_shape')
    if not _contains_append(changes, stub):
        raise ConfigError('basis_event_append_missing')


def _contains_append(changes, stub):
    identity = (stub.get('work_ref'), stub.get('semantic_key'))
    matched = 0
    for change in changes:
        if not isinstance(change, dict):
            continue
        if change.get('op') != 'append' or change.get('path') != ['history_index']:
            continue
        value = change.get('value')
        if not isinstance(value, list) or set(change) != {'op', 'path', 'value'}:
            continue
        for item in value:
            if not isinstance(item, dict):
                continue
            if (item.get('work_ref'), item.get('semantic_key')) != identity:
                continue
            matched += 1
            if item != stub:
                return False
    if matched > 1:
        raise ConfigError('basis_event_ambiguous')
    return matched == 1


def _event_text(store, revision):
    # 写事务已持 BEGIN IMMEDIATE；独立只读连接看到的是同一已提交 event 快照。
    conn = store._connect(create=False)
    try:
        row = conn.execute(
            'SELECT snapshot FROM events WHERE revision=?', (revision,)).fetchone()
    finally:
        conn.close()
    if row is None or not isinstance(row[0], str):
        raise ConfigError('basis_event_missing')
    return row[0]


def _parse_event(text):
    from agent_coop.event_codec import _parse_event as parse
    try:
        return parse(text)
    except ValueError as exc:
        raise ConfigError('basis_event_invalid') from exc


def budget_event(state, document, request_digest):
    """供 Store lifecycle 预算包装使用的准确 request；本切片必须显式 opt-in。"""
    from agent_coop.resource_runtime_budget import _active
    _digest(request_digest)
    budget = _active(state)
    if budget is None:
        raise ConfigError('runtime_budget_required')
    if AXIS not in budget.get('allowed_actions', ()):
        raise ConfigError('runtime_budget_action_disabled')
    caps = budget.get('event_byte_caps')
    cap = caps.get(AXIS) if isinstance(caps, dict) else None
    if type(cap) is not int or not 0 < cap <= MAX_CAP:
        raise ConfigError('runtime_budget_cap_invalid')
    observation = document['observation']
    return {'action': AXIS, 'resource_id': document['work_ref'],
            'payload': {'work_ref': document['work_ref'],
                        'owner': observation['owner'],
                        'policy_digest': observation['policy_digest'],
                        'input_digest': request_digest,
                        'corrections': copy.deepcopy(observation['corrections'])}}
