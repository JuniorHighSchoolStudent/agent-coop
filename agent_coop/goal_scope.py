"""G 纯 scope 判定：封闭类型、scope 摘要与动作前纯选择。

范围：goal-scope/1 与 Goal observation 的值形校验、scope 规范摘要、
按已提交 Goal 信封的纯选择，以及 require_action 的纯 scope 判定。
边界：只读 loaded state 里不可变的 Goal 信封，不做文件/授权 IO、不调用 controller、
不生成或声称 C1 证明、不写 Store；真实授权与动作当前性归 goal_authorization。
维护：G scope 封闭 schema 与纯选择的单一 owner；信封/分类/CAS/追加仍归
store_lifecycle，本模块不复制新信封、不手改 Store。
状态：候选实现，等待共享 LC 接线与独立审核。
来源：state-continuity-pipeline-chain-contract-20261204 §2、goal-authorization-qualified
合同、两份冻结测试。
"""
import copy
from pathlib import Path

from agent_coop.authority_guard import ConfigError
from agent_coop.store import canonical_digest

AXIS = 'goal_authorization'
REQUEST_SCHEMA = 'goal-authorization-request/1'
SCOPE_SCHEMA = 'goal-scope/1'

SCOPE_KEYS = frozenset({
    'schema', 'goal_id', 'project_id', 'binding_digest', 'user_intent_ref',
    'plan_ref', 'work_scopes', 'scope_digest'})
WORK_SCOPE_KEYS = frozenset({
    'work_ref', 'write_paths', 'acceptance_ref', 'role_resource_ref', 'actions'})
OBSERVATION_KEYS = frozenset({
    'operation', 'goal_id', 'previous_record_digest', 'scope_ref', 'scope',
    'grant_ref'})
CONTEXT_KEYS = frozenset({
    'goal_id', 'project_id', 'binding_digest', 'work_ref', 'action', 'plan_ref',
    'write_paths', 'acceptance_ref', 'role_resource_ref'})

OPERATIONS = frozenset({'grant', 'supersede', 'revoke'})
ACTIONS = frozenset({'claim', 'permit', 'dispatch', 'accept', 'advance'})
MAX_WORK_SCOPES = 128
_HEX = frozenset('0123456789abcdef')


def _text(value):
    if (not isinstance(value, str) or not value or len(value) > 512
            or '\n' in value or '\r' in value):
        raise ConfigError('type_invalid')
    return value


def _digest(value):
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in _HEX for char in value)):
        raise ConfigError('type_invalid')
    return value


def _file_ref(value):
    """FileRef 仅值形检查 path/sha256；canonical/reparse 活体读回留 IO 授权。"""
    if not isinstance(value, dict) or set(value) != {'path', 'sha256'}:
        raise ConfigError('type_invalid')
    return {'path': _text(value['path']), 'sha256': _digest(value['sha256'])}


def _absolute(value):
    """写集路径仅值形要求绝对路径；规范化与 reparse 检查留 IO。"""
    path = _text(value)
    if not Path(path).is_absolute():
        raise ConfigError('type_invalid')
    return path


def _write_paths(value):
    if not isinstance(value, list):
        raise ConfigError('type_invalid')
    paths = [_absolute(item) for item in value]
    if len(set(paths)) != len(paths):
        raise ConfigError('identity_conflict')
    return paths


def _actions(value):
    """动作闭集且有序去重：保留原顺序，拒绝闭集外与重复项。"""
    if not isinstance(value, list):
        raise ConfigError('type_invalid')
    actions = []
    for item in value:
        if not isinstance(item, str) or item not in ACTIONS:
            raise ConfigError('type_invalid')
        if item in actions:
            raise ConfigError('identity_conflict')
        actions.append(item)
    return actions


def _work_scope(value):
    if not isinstance(value, dict) or set(value) != WORK_SCOPE_KEYS:
        raise ConfigError('type_invalid')
    return {
        'work_ref': _text(value['work_ref']),
        'write_paths': _write_paths(value['write_paths']),
        'acceptance_ref': _file_ref(value['acceptance_ref']),
        'role_resource_ref': _file_ref(value['role_resource_ref']),
        'actions': _actions(value['actions'])}


def _work_scopes(value):
    if not isinstance(value, list) or len(value) > MAX_WORK_SCOPES:
        raise ConfigError('type_invalid')
    scopes = [_work_scope(item) for item in value]
    refs = [item['work_ref'] for item in scopes]
    if len(set(refs)) != len(refs):
        raise ConfigError('identity_conflict')
    return scopes


def validate_scope(value):
    """校验并归一化 goal-scope/1 闭集，复算不含 scope_digest 的正文摘要。"""
    if not isinstance(value, dict) or set(value) != SCOPE_KEYS:
        raise ConfigError('type_invalid')
    if value['schema'] != SCOPE_SCHEMA:
        raise ConfigError('schema_unknown')
    scope = {
        'schema': SCOPE_SCHEMA,
        'goal_id': _text(value['goal_id']),
        'project_id': _text(value['project_id']),
        'binding_digest': _digest(value['binding_digest']),
        'user_intent_ref': _file_ref(value['user_intent_ref']),
        'plan_ref': _file_ref(value['plan_ref']),
        'work_scopes': _work_scopes(value['work_scopes']),
        'scope_digest': _digest(value['scope_digest'])}
    body = {key: item for key, item in scope.items() if key != 'scope_digest'}
    if scope['scope_digest'] != canonical_digest(body):
        raise ConfigError('digest_invalid')
    return copy.deepcopy(scope)


def validate_observation(value):
    """校验 Goal observation 闭集与操作形状；状态顺序合法性留 IO authorizer。

    grant：初次 previous=null；supersede/revoke：previous 为前驱摘要值；
    revoke：scope_ref/scope 均为 null。scope.goal_id 须等 observation.goal_id。
    """
    if not isinstance(value, dict) or set(value) != OBSERVATION_KEYS:
        raise ConfigError('type_invalid')
    operation = value['operation']
    if not isinstance(operation, str) or operation not in OPERATIONS:
        raise ConfigError('type_invalid')
    goal_id = _text(value['goal_id'])
    previous = value['previous_record_digest']
    scope_ref = value['scope_ref']
    scope = value['scope']
    grant_ref = _file_ref(value['grant_ref'])
    if operation == 'grant':
        if previous is not None:
            raise ConfigError('type_invalid')
        scope_ref = _file_ref(scope_ref)
        scope = validate_scope(scope)
    elif operation == 'supersede':
        previous = _digest(previous)
        scope_ref = _file_ref(scope_ref)
        scope = validate_scope(scope)
    else:  # revoke
        previous = _digest(previous)
        if scope_ref is not None or scope is not None:
            raise ConfigError('type_invalid')
    if scope is not None and scope['goal_id'] != goal_id:
        raise ConfigError('identity_conflict')
    return {
        'operation': operation, 'goal_id': goal_id,
        'previous_record_digest': previous, 'scope_ref': scope_ref,
        'scope': copy.deepcopy(scope), 'grant_ref': grant_ref}


def goal_rows(state):
    """复用原 LC ``_load_rows`` 的完整有效 Goal 信封行；不复制信封、不改 Store。

    共享 LC 尚未接线 goal_authorization 轴前，旧 loader 会拒绝该轴；此边界留共享
    接线，本函数不绕过原 loader、不自造信封。
    """
    from agent_coop import store_lifecycle
    _data, rows, _by_key, _by_id = store_lifecycle._load_rows(state)
    return [row for row in rows if row['document']['axis'] == AXIS]


def latest_row(state, goal_id):
    """指定 Goal 按 store_revision 最新的完整信封行；无则 None。"""
    goal_id = _text(goal_id)
    best = None
    for row in goal_rows(state):
        if row['document']['observation']['goal_id'] != goal_id:
            continue
        if best is None or row['store_revision'] > best['store_revision']:
            best = row
    return best


def _context(value):
    if not isinstance(value, dict) or set(value) != CONTEXT_KEYS:
        raise ConfigError('type_invalid')
    return {
        'goal_id': _text(value['goal_id']),
        'project_id': _text(value['project_id']),
        'binding_digest': _digest(value['binding_digest']),
        'work_ref': _text(value['work_ref']),
        'action': _text(value['action']),
        'plan_ref': _file_ref(value['plan_ref']),
        'write_paths': _write_paths(value['write_paths']),
        'acceptance_ref': _file_ref(value['acceptance_ref']),
        'role_resource_ref': _file_ref(value['role_resource_ref'])}


def _require_scope(context, scope):
    """核 context 与当前有效 scope 的身份、WorkRef、动作、复审引用与写集子集。"""
    if (context['project_id'] != scope['project_id']
            or context['binding_digest'] != scope['binding_digest']
            or context['plan_ref'] != scope['plan_ref']):
        raise ValueError('goal_scope_identity_mismatch')
    work = next((item for item in scope['work_scopes']
                 if item['work_ref'] == context['work_ref']), None)
    if work is None:
        raise ValueError('goal_work_ref_outside_scope')
    if context['action'] not in work['actions']:
        raise ValueError('goal_action_outside_scope')
    if (context['acceptance_ref'] != work['acceptance_ref']
            or context['role_resource_ref'] != work['role_resource_ref']):
        raise ValueError('goal_review_ref_mismatch')
    if not set(context['write_paths']).issubset(set(work['write_paths'])):
        raise ValueError('goal_write_set_outside_scope')


def require_action(state, context):
    """纯 scope 判定：核九键 context 与当前有效 scope，返回精确行/scope 摘要。

    结果仅 ``scope_eligible``，不是 claim/permit/dispatch 许可，也不生成 C1 证明；
    真实授权/当前性、计划与绑定读回由 goal_authorization 负责。最新行为 revoke
    或 scope 缺失时拒绝，不退回旧 begin。
    """
    context = _context(context)
    if context['action'] not in ACTIONS:
        raise ConfigError('type_invalid')
    row = latest_row(state, context['goal_id'])
    if row is None:
        raise ValueError('goal_unbound')
    observation = row['document']['observation']
    scope = observation['scope']
    if observation['operation'] == 'revoke' or scope is None:
        raise ValueError('goal_revoked')
    _require_scope(context, scope)
    return {
        'decision': 'scope_eligible',
        'goal_record_digest': row['record_digest'],
        'scope_digest': scope['scope_digest']}
