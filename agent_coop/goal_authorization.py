"""Goal 授权：初配锚、Root 来源、授权收据、永久 activation 与动作前门。

范围：仅 ``goal_authorization`` 轴的受权记录核验、当前性判定与 begin 门；不写
Store/SQL、不调用 model、不另建台账。收据仍唯一经原 classify/事务追加，纯
scope 选择与 eligible 判定由 ``goal_scope`` 提供。P/C/R/M 与真实业务接受、
claim/permit 均不在本模块。

来源：G 合同（state-continuity-pipeline-chain-contract-20261204）§2 与
goal-authorization-qualified-contract-20261204 的启用谓词；其余 schema/来源/
proof/consumer 范围逐字沿前驱。
"""
import copy
import json
from pathlib import Path

from agent_coop import resource_policy
from agent_coop.authority_guard import ConfigError
from agent_coop.lifecycle_axes import (
    digest as _digest, mapping as _mapping, revision as _revision, text as _text)
from agent_coop.paths import canonical_absolute
from agent_coop.store import canonical_digest

__all__ = [
    'AXIS', 'REQUEST_SCHEMA', 'authorize_receipt', 'ever_enforced',
    'require_begin', 'require_action', 'currentness', 'summary']

AXIS = 'goal_authorization'
REQUEST_SCHEMA = 'goal-authorization-request/1'
AUTHORITY_SCHEMA = 'goal-authority/1'
SOURCE_USE_SCHEMA = 'Root-goal-source-use-grant/1'
SOURCE_USE_DECISION = 'ADMIT_EXACT_GOAL_AUTHORITY'
GRANT_SCHEMA = 'Root-goal-operation-grant/1'
GRANT_DECISION = 'AUTHORIZE_EXACT_GOAL_OPERATION'
OPERATIONS = ('grant', 'supersede', 'revoke')

AUTHORITY_KEYS = frozenset({
    'schema', 'root', 'project_id', 'author_id', 'receiver_id', 'controller_id',
    'controller_binding', 'grant_directory'})
CONTROLLER_KEYS = frozenset({'path', 'sha256', 'code_sha256'})
SOURCE_USE_KEYS = frozenset({
    'schema', 'decision', 'receiver_id', 'source_head', 'source_refs',
    'code_reception_ref', 'authority_ref', 'allowed_operations'})
GRANT_KEYS = frozenset({
    'schema', 'decision', 'receiver_id', 'authority_ref', 'source_use_ref',
    'expected_config_digest', 'expected_revision', 'request_preimage',
    'scope_review_refs'})
PROOF_KEYS = frozenset({
    'subject_digest', 'controller_id', 'actor_id', 'scope_complete',
    'issuer_authority_ref', 'source_use_ref', 'grant_ref'})
_FILE_KEYS = frozenset({'path', 'sha256'})


# --------------------------------------------------------------------------- #
# 严格闭集读取：拒重复 JSON 键 / NaN / Infinity；read_ref 逐件核真实字节。
# --------------------------------------------------------------------------- #
def _reject_constant(value):
    raise ValueError('non-finite number rejected')


def _no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key rejected')
        result[key] = value
    return result


def _loads(data):
    return json.loads(data, parse_constant=_reject_constant,
                      object_pairs_hook=_no_duplicates)


def _file_ref(value):
    _mapping(value, _FILE_KEYS)
    _text(value['path'])
    _digest(value['sha256'])
    return {'path': value['path'], 'sha256': value['sha256']}


def _controller_binding(value):
    _mapping(value, CONTROLLER_KEYS)
    _text(value['path'])
    _digest(value['sha256'])
    _digest(value['code_sha256'])
    return {'path': value['path'], 'sha256': value['sha256'],
            'code_sha256': value['code_sha256']}


def _read_json(ref):
    return _loads(resource_policy.read_ref(_file_ref(ref)))


def _load_authority(ref):
    document = _read_json(ref)
    _mapping(document, AUTHORITY_KEYS)
    if document['schema'] != AUTHORITY_SCHEMA:
        raise ConfigError('schema_unknown')
    _text(document['root'])
    for key in ('project_id', 'author_id', 'receiver_id', 'controller_id'):
        _text(document[key])
    controller = _controller_binding(document['controller_binding'])
    # 严格核 controller 文件原字节仍与声明一致（code_sha256 由调用方复算）。
    resource_policy.read_ref({'path': controller['path'],
                              'sha256': controller['sha256']})
    return {
        'root': document['root'], 'project_id': document['project_id'],
        'author_id': document['author_id'], 'receiver_id': document['receiver_id'],
        'controller_id': document['controller_id'],
        'controller_binding': controller,
        'grant_directory': canonical_absolute(_text(document['grant_directory']))}


def _load_source_use(ref, authority, anchor, operation):
    document = _read_json(ref)
    _mapping(document, SOURCE_USE_KEYS)
    if (document['schema'] != SOURCE_USE_SCHEMA
            or document['decision'] != SOURCE_USE_DECISION):
        raise ConfigError('schema_unknown')
    _text(document['receiver_id'])
    _text(document['source_head'])
    if document['receiver_id'] != authority['receiver_id']:
        raise ValueError('goal source use receiver mismatch')
    if _file_ref(document['authority_ref']) != _file_ref(anchor):
        raise ValueError('goal source use authority mismatch')
    allowed = document['allowed_operations']
    if (not isinstance(allowed, list) or len(allowed) != len(OPERATIONS)
            or any(not isinstance(op, str) or op not in OPERATIONS
                   for op in allowed)
            or sorted(allowed) != sorted(OPERATIONS)):
        raise ValueError('goal operation not admitted')
    if operation not in allowed:
        raise ValueError('goal operation not admitted')
    source_refs = document['source_refs']
    if not isinstance(source_refs, list) or not source_refs:
        raise ValueError('goal source refs missing')
    seen, normalized = set(), []
    for item in source_refs:
        file_ref = _file_ref(item)
        resource_policy.read_ref(file_ref)
        identity = canonical_absolute(file_ref['path'])
        if identity in seen:
            raise ValueError('goal source refs duplicated')
        seen.add(identity)
        normalized.append(file_ref)
    reception = _file_ref(document['code_reception_ref'])
    resource_policy.read_ref(reception)
    return {'source_use_ref': _file_ref(ref), 'source_refs': normalized,
            'code_reception_ref': reception}


def _require_grant_location(ref, directory):
    path = Path(canonical_absolute(ref['path']))
    if path.parent != Path(directory) or path.suffix != '.json':
        raise ValueError('goal grant outside trusted directory')
    if path.is_symlink():
        raise ValueError('goal grant reparse rejected')


def _load_grant(ref, authority, anchor):
    document = _read_json(ref)
    _mapping(document, GRANT_KEYS)
    if (document['schema'] != GRANT_SCHEMA
            or document['decision'] != GRANT_DECISION):
        raise ConfigError('schema_unknown')
    _text(document['receiver_id'])
    _digest(document['expected_config_digest'])
    _revision(document['expected_revision'])
    if document['receiver_id'] != authority['receiver_id']:
        raise ValueError('goal grant receiver mismatch')
    if _file_ref(document['authority_ref']) != _file_ref(anchor):
        raise ValueError('goal grant authority mismatch')
    _file_ref(document['source_use_ref'])
    reviews = document['scope_review_refs']
    if not isinstance(reviews, list) or not reviews:
        raise ValueError('goal scope reviews missing')
    for review in reviews:
        resource_policy.read_ref(_file_ref(review))
    _require_grant_location(ref, authority['grant_directory'])
    return document


# --------------------------------------------------------------------------- #
# 请求/状态合法性
# --------------------------------------------------------------------------- #
def _require_frame(document, observation, request):
    if document.get('axis') != AXIS or request.get('axis') != AXIS:
        raise ConfigError('type_invalid')
    if request.get('schema') != REQUEST_SCHEMA:
        raise ConfigError('schema_unknown')
    if document.get('parent_work_ref') is not None:
        raise ConfigError('type_invalid')
    if document.get('work_ref') != 'goal:' + observation['goal_id']:
        raise ConfigError('type_invalid')


def _require_operation_state(state, observation):
    """每 Goal 最新完整 row.record_digest 为前驱；不以 document 摘要当 prev。"""
    from agent_coop import goal_scope
    latest = goal_scope.latest_row(state, observation['goal_id'])
    operation = observation['operation']
    previous = observation['previous_record_digest']
    scope = observation['scope']
    if operation == 'grant':
        if not isinstance(scope, dict):
            raise ConfigError('type_invalid')
        if latest is not None:
            raise ValueError('goal already has authorization history')
        if previous is not None:
            raise ValueError('goal initial grant requires null predecessor')
        return
    if operation not in ('supersede', 'revoke'):
        raise ConfigError('type_invalid')
    if operation == 'revoke' and scope is not None:
        raise ConfigError('type_invalid')
    if operation == 'supersede' and not isinstance(scope, dict):
        raise ConfigError('type_invalid')
    if latest is None:
        raise ValueError('goal successor requires prior record')
    if previous != latest['record_digest']:
        raise ValueError('goal predecessor is not latest record digest')


def _require_grant_request(grant, request, state):
    if grant['expected_revision'] != state['revision']:
        raise ValueError('goal grant revision does not match CAS')
    if grant['expected_config_digest'] != state['config_digest']:
        raise ValueError('goal grant config drift')
    preimage = copy.deepcopy(request)
    inner = preimage.get('observation')
    if not isinstance(inner, dict) or 'grant_ref' not in inner:
        raise ConfigError('type_invalid')
    del inner['grant_ref']
    if grant['request_preimage'] != preimage:
        raise ValueError('goal grant preimage differs from request')


def _subject(root, authority, anchor, observation, request, grant, grant_ref):
    scope = observation['scope']
    return {
        'axis': AXIS, 'root': root, 'project_id': authority['project_id'],
        'goal_id': observation['goal_id'], 'operation': observation['operation'],
        'revision': grant['expected_revision'],
        'config_digest': grant['expected_config_digest'],
        'request_digest': canonical_digest(request),
        'authority_ref': _file_ref(anchor), 'grant_ref': grant_ref,
        'previous_record_digest': observation['previous_record_digest'],
        'scope_digest': None if scope is None else scope['scope_digest']}


def _verify_proof(proof, subject, authority, anchor, source_use_ref, grant_ref):
    if not isinstance(proof, dict) or set(proof) != PROOF_KEYS:
        raise ValueError('goal controller proof shape invalid')
    if proof['subject_digest'] != canonical_digest(subject):
        raise ValueError('goal controller subject digest mismatch')
    if proof['controller_id'] != authority['controller_id']:
        raise ValueError('goal controller identity mismatch')
    if proof['actor_id'] != authority['receiver_id']:
        raise ValueError('goal controller actor mismatch')
    if proof['scope_complete'] is not True:
        raise ValueError('goal controller scope incomplete')
    if _file_ref(proof['issuer_authority_ref']) != _file_ref(anchor):
        raise ValueError('goal controller issuer authority mismatch')
    if _file_ref(proof['source_use_ref']) != source_use_ref:
        raise ValueError('goal controller source use mismatch')
    if _file_ref(proof['grant_ref']) != grant_ref:
        raise ValueError('goal controller grant ref mismatch')


def _authorize(state, document, request, controller_check, store):
    observation = document['observation']
    _require_frame(document, observation, request)
    config = state.get('config') or {}
    anchor = config.get('goal_authority_ref')
    if anchor is None:
        raise ConfigError('goal_authority_unconfigured')
    if canonical_digest(config) != state.get('config_digest'):
        raise ValueError('goal config digest drift')
    authority = _load_authority(anchor)
    root = canonical_absolute(store.root)
    if canonical_absolute(authority['root']) != root:
        raise ValueError('goal authority root mismatch')
    if authority['author_id'] == authority['receiver_id']:
        raise ValueError('goal authority not independent')
    if not callable(controller_check):
        raise ValueError('trusted goal controller required')
    try:
        actual = resource_policy.controller_binding(controller_check)
    except (ValueError, TypeError) as error:
        raise ValueError('goal controller binding unavailable') from error
    if actual != authority['controller_binding']:
        raise ValueError('goal controller code/file binding drift')
    grant_ref = _file_ref(observation['grant_ref'])
    grant = _load_grant(grant_ref, authority, anchor)
    source_use_ref = _file_ref(grant['source_use_ref'])
    _load_source_use(source_use_ref, authority, anchor, observation['operation'])
    _require_operation_state(state, observation)
    _require_grant_request(grant, request, state)
    scope = observation['scope']
    if scope is not None and (
            scope['project_id'] != authority['project_id']
            or scope['goal_id'] != observation['goal_id']):
        raise ValueError('goal scope identity mismatch')
    subject = _subject(root, authority, anchor, observation, request, grant,
                       grant_ref)
    proof = controller_check(AXIS, subject)
    _verify_proof(proof, subject, authority, anchor, source_use_ref, grant_ref)
    return copy.deepcopy(proof)


def authorize_receipt(state, document, request, controller_check, *, store):
    """proceed 后的收据授权：核初配锚/SourceUse/Root grant 并由受信 Controller 证明。

    无事实/预算副作用；same-key 回放与冲突已在原分类先行返回，不进入本函数。
    文件缺失/不可读统一关闭为 ``ValueError``，不向宿主泄漏 ``OSError``。
    """
    try:
        return _authorize(state, document, request, controller_check, store)
    except OSError as error:
        raise ConfigError('goal_source_unavailable') from error


# --------------------------------------------------------------------------- #
# 永久 activation 谓词（纯，仅用 loaded state 内不可变行）
# --------------------------------------------------------------------------- #
def ever_enforced(state):
    """同 Store 已提交过完整受权 grant 行即永久为真；行损坏失败关闭。

    不查文件可读性、目录 latest、当前授权是否仍有效或 active 字段。损坏行
    经原信封复算抛错，绝不吞成 False。
    """
    from agent_coop import goal_scope
    for row in goal_scope.goal_rows(state):
        document = row['document']
        if document.get('axis') != AXIS:
            continue
        if document['observation']['operation'] == 'grant':
            return True
    return False


# --------------------------------------------------------------------------- #
# 当前性：只读所选 Goal 的已核快照与来源，不扫描目录、不全局读无关 Goal。
# --------------------------------------------------------------------------- #
def _verify_scope_current(observation, authority, anchor, state):
    scope = observation['scope']
    if not isinstance(scope, dict) or observation['scope_ref'] is None:
        raise ValueError('goal scope snapshot missing')
    if _read_json(observation['scope_ref']) != scope:
        raise ValueError('goal scope snapshot drift')
    if scope.get('project_id') != authority['project_id']:
        raise ValueError('goal scope project mismatch')
    resource_policy.read_ref(_file_ref(scope['user_intent_ref']))
    resource_policy.read_ref(_file_ref(scope['plan_ref']))
    for work in scope['work_scopes']:
        resource_policy.read_ref(_file_ref(work['acceptance_ref']))
        resource_policy.read_ref(_file_ref(work['role_resource_ref']))
    grant = _load_grant(_file_ref(observation['grant_ref']), authority, anchor)
    if grant['expected_config_digest'] != state['config_digest']:
        raise ValueError('goal grant config drift')
    _load_source_use(_file_ref(grant['source_use_ref']), authority, anchor,
                     observation['operation'])


def currentness(state, root, goal_id):
    """返回 unconfigured/unbound/ok/revoked/stale/unknown，不做写。"""
    config = state.get('config') or {}
    anchor = config.get('goal_authority_ref')
    if anchor is None:
        return 'unconfigured'
    try:
        authority = _load_authority(anchor)
    except OSError:
        return 'unknown'
    except (ValueError, ConfigError, KeyError, TypeError):
        return 'stale'
    try:
        if canonical_absolute(authority['root']) != canonical_absolute(root):
            return 'stale'
    except (ValueError, OSError):
        return 'stale'
    if authority['author_id'] == authority['receiver_id']:
        return 'stale'
    try:
        if canonical_digest(config) != state.get('config_digest'):
            return 'stale'
        from agent_coop import goal_scope
        row = goal_scope.latest_row(state, goal_id)
    except (ValueError, ConfigError, KeyError, TypeError):
        return 'stale'
    if row is None:
        return 'unbound'
    observation = row['document']['observation']
    if observation['operation'] == 'revoke':
        return 'revoked'
    try:
        _verify_scope_current(observation, authority, anchor, state)
    except OSError:
        return 'unknown'
    except (ValueError, ConfigError, KeyError, TypeError):
        return 'stale'
    return 'ok'


def _require_binding(store, state, context):
    try:
        readback = store.read_admitted_binding_bundle(
            project_id=context['project_id'],
            binding_digest=context['binding_digest'])
    except (ValueError, ConfigError, OSError, RuntimeError) as error:
        raise ValueError('goal_binding_unproven; C1 readback unavailable') from error
    if (readback.get('observed_revision') != state['revision']
            or readback.get('project_id') != context['project_id']
            or readback.get('binding_digest') != context['binding_digest']):
        raise ValueError('goal_binding_unproven; C1 readback mismatch')


def require_action(store, state, context):
    """IO 当前性 + 真实 C1 读回门；结果仅 scope_eligible，不是 claim/permit。"""
    from agent_coop import goal_scope
    result = goal_scope.require_action(state, context)
    status = currentness(state, store.root, context['goal_id'])
    if status != 'ok':
        raise ValueError('goal_source_' + status + '; action withheld')
    _require_binding(store, state, context)
    return result


def require_begin(store, state, step, goal_context=None):
    """后继 Store.begin 薄门：先永久 activation，再 step/action 交叉核与 IO 门。"""
    try:
        enforced = ever_enforced(state)
    except (ValueError, ConfigError) as error:
        raise ValueError('goal_witness_corrupt; begin withheld') from error
    if not enforced:
        if goal_context is not None:
            raise ValueError('goal_unbound; explicit goal context unproven')
        return None
    if goal_context is None:
        raise ValueError('goal_context_required; authorization enforced')
    work_ref = goal_context.get('work_ref') if isinstance(goal_context, dict) else None
    action = goal_context.get('action') if isinstance(goal_context, dict) else None
    if work_ref != 'step:' + step or action != 'dispatch':
        raise ValueError('goal_context_mismatch; begin withheld')
    return require_action(store, state, goal_context)


def summary(state, root):
    """读端派生视图：逐 Goal 最新操作与当前性；不持久化、不新增台账。"""
    from agent_coop import goal_scope
    goal_ids = []
    for row in goal_scope.goal_rows(state):
        goal_id = row['document']['observation']['goal_id']
        if goal_id not in goal_ids:
            goal_ids.append(goal_id)
    goals = []
    for goal_id in goal_ids:
        row = goal_scope.latest_row(state, goal_id)
        goals.append({
            'goal_id': goal_id,
            'operation': row['document']['observation']['operation'],
            'record_digest': row['record_digest'],
            'store_revision': row['store_revision'],
            'currentness': currentness(state, root, goal_id)})
    return {'revision': state['revision'], 'goals': goals}
