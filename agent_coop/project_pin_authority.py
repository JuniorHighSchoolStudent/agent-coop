"""project_pin_authority：只读 metadata pin 的 PC authority/adoption/revoke 授权。

范围/边界：observation 闭集、同 Store goal_authority_ref 来源锚、新 PC SourceUse、
adoption/revoke 顺序、grant 预像与 Controller subject-proof 核验，以及纯
latest/current 读出；不写 Store、不造信封/分类/CAS、不签 SourceUse、不 apply_fact。
来源：pipeline-pc-rm-qualified-contract §2 与 project-pin-metadata-qualified-contract。
"""
import copy
import json
from pathlib import Path

from agent_coop.authority_guard import ConfigError
from agent_coop.paths import canonical_absolute
from agent_coop.resource_policy import controller_binding, read_ref
from agent_coop.store import canonical_digest

__all__ = ['AXIS', 'REQUEST_SCHEMA', 'authorize_receipt', 'current_authority',
           'latest_row', 'validate_observation']

AXIS = 'project_pin_authority'
REQUEST_SCHEMA = 'project-pin-authority-request/1'
AUTHORITY_SCHEMA = 'project-pin-authority/1'
SOURCE_USE_SCHEMA = 'Root-project-pin-source-use/1'
SOURCE_USE_DECISION = 'ADMIT_EXACT_PROJECT_PIN_METADATA'
GRANT_SCHEMA = 'Root-project-pin-operation-grant/1'
GRANT_DECISION = 'AUTHORIZE_EXACT_PROJECT_PIN_OPERATION'
PURPOSE = 'readonly_pin_only'
OPERATIONS = frozenset({'adopt', 'revoke'})
ALLOWED_OPERATIONS = frozenset({
    'adopt', 'revoke', 'reserve', 'pin', 'release', 'observe'})

_FILE_KEYS = frozenset({'path', 'sha256'})
_BINDING_KEYS = frozenset({'path', 'sha256', 'code_sha256'})
_AUTHORITY_KEYS = frozenset({
    'schema', 'root', 'project_id', 'binding_digest', 'origin_authority_ref',
    'author_id', 'receiver_id', 'controller_id', 'controller_binding',
    'producer_binding', 'work_refs', 'role_instance_ids', 'purpose'})
_OBSERVATION_KEYS = frozenset({
    'operation', 'authority_ref', 'authority', 'source_use_ref',
    'origin_authority_ref', 'previous_record_digest', 'grant_ref',
    'goal_context'})
_CONTEXT_KEYS = frozenset({
    'goal_id', 'project_id', 'binding_digest', 'work_ref', 'action', 'plan_ref',
    'write_paths', 'acceptance_ref', 'role_resource_ref'})
_SOURCE_USE_KEYS = frozenset({
    'schema', 'decision', 'receiver_id', 'origin_authority_ref', 'authority_ref',
    'source_head', 'source_refs', 'code_reception_ref', 'allowed_operations'})
_GRANT_KEYS = frozenset({
    'schema', 'decision', 'receiver_id', 'origin_authority_ref', 'authority_ref',
    'source_use_ref', 'expected_config_digest', 'expected_revision',
    'request_preimage', 'scope_review_refs'})
_PROOF_KEYS = frozenset({
    'subject_digest', 'controller_id', 'actor_id', 'scope_complete',
    'issuer_authority_ref', 'origin_authority_ref', 'source_use_ref',
    'grant_ref'})
_HEX = frozenset('0123456789abcdef')


# 闭集值形：拒额外/缺键、重复身份；纯 shape 不做 IO。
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


def _mapping(value, keys):
    if not isinstance(value, dict):
        raise ConfigError('type_invalid')
    if set(value) != keys:
        raise ConfigError('missing_field' if keys - set(value) else 'unknown_field')
    return value


def _file_ref(value):
    _mapping(value, _FILE_KEYS)
    return {'path': _text(value['path']), 'sha256': _digest(value['sha256'])}


def _binding(value):
    _mapping(value, _BINDING_KEYS)
    return {'path': _text(value['path']), 'sha256': _digest(value['sha256']),
            'code_sha256': _digest(value['code_sha256'])}


def _unique_text(value):
    if not isinstance(value, list) or not value:
        raise ConfigError('type_invalid')
    items = [_text(item) for item in value]
    if len(set(items)) != len(items):
        raise ConfigError('identity_conflict')
    return items


def _authority(value):
    """project-pin-authority/1 闭合快照；来源/实例真实性留 IO 授权。"""
    _mapping(value, _AUTHORITY_KEYS)
    if value['schema'] != AUTHORITY_SCHEMA or value['purpose'] != PURPOSE:
        raise ConfigError('schema_unknown')
    root = _text(value['root'])
    if not Path(root).is_absolute():
        raise ConfigError('type_invalid')
    author_id, receiver_id = _text(value['author_id']), _text(value['receiver_id'])
    if author_id == receiver_id:
        raise ValueError('project pin authority not independent')
    return {
        'schema': AUTHORITY_SCHEMA, 'root': root,
        'project_id': _text(value['project_id']),
        'binding_digest': _digest(value['binding_digest']),
        'origin_authority_ref': _file_ref(value['origin_authority_ref']),
        'author_id': author_id, 'receiver_id': receiver_id,
        'controller_id': _text(value['controller_id']),
        'controller_binding': _binding(value['controller_binding']),
        'producer_binding': _binding(value['producer_binding']),
        'work_refs': _unique_text(value['work_refs']),
        'role_instance_ids': _unique_text(value['role_instance_ids']),
        'purpose': PURPOSE}


def _goal_context(value):
    _mapping(value, _CONTEXT_KEYS)
    write_paths = value['write_paths']
    if not isinstance(write_paths, list):
        raise ConfigError('type_invalid')
    paths = []
    for item in write_paths:
        path = _text(item)
        if not Path(path).is_absolute():
            raise ConfigError('type_invalid')
        paths.append(path)
    if len(set(paths)) != len(paths):
        raise ConfigError('identity_conflict')
    return {
        'goal_id': _text(value['goal_id']),
        'project_id': _text(value['project_id']),
        'binding_digest': _digest(value['binding_digest']),
        'work_ref': _text(value['work_ref']),
        'action': _text(value['action']),
        'plan_ref': _file_ref(value['plan_ref']),
        'write_paths': paths,
        'acceptance_ref': _file_ref(value['acceptance_ref']),
        'role_resource_ref': _file_ref(value['role_resource_ref'])}


def validate_observation(value):
    """校验并归一化 observation 闭集；状态顺序留 authorize_receipt 用已校验 LC 判。"""
    _mapping(value, _OBSERVATION_KEYS)
    operation = value['operation']
    if not isinstance(operation, str) or operation not in OPERATIONS:
        raise ConfigError('type_invalid')
    previous = value['previous_record_digest']
    if previous is not None:
        _digest(previous)
    context = value['goal_context']
    if operation == 'adopt':
        context = _goal_context(context)
        if context['action'] != 'claim':
            raise ConfigError('type_invalid')
    elif context is not None or previous is None:
        raise ConfigError('type_invalid')
    return {
        'operation': operation,
        'authority_ref': _file_ref(value['authority_ref']),
        'authority': _authority(value['authority']),
        'source_use_ref': _file_ref(value['source_use_ref']),
        'origin_authority_ref': _file_ref(value['origin_authority_ref']),
        'previous_record_digest': previous,
        'grant_ref': _file_ref(value['grant_ref']),
        'goal_context': context}


# 受信文件读取：read_ref 实际字节 + 严格 JSON（拒重复键/NaN/Infinity）。
def _reject_constant(_value):
    raise ValueError('non-finite number rejected')


def _no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key rejected')
        result[key] = value
    return result


def _load_json(ref):
    return json.loads(read_ref(_file_ref(ref)), parse_constant=_reject_constant,
                      object_pairs_hook=_no_duplicates)


def _same_ref(left, right):
    return (_digest(left['sha256']) == _digest(right['sha256'])
            and canonical_absolute(_text(left['path']))
            == canonical_absolute(_text(right['path'])))


def _require_location(ref, directory):
    path = Path(canonical_absolute(_text(ref['path'])))
    if path.parent != Path(directory) or path.suffix != '.json':
        raise ValueError('project pin source outside trusted directory')


def _load_origin(anchor):
    """只取同 Store 初配 goal_authority_ref 作来源域；核 root/receiver/目录。"""
    from agent_coop import goal_authorization
    document = _load_json(anchor)
    _mapping(document, goal_authorization.AUTHORITY_KEYS)
    if document['schema'] != goal_authorization.AUTHORITY_SCHEMA:
        raise ConfigError('schema_unknown')
    for key in ('project_id', 'author_id', 'receiver_id', 'controller_id'):
        _text(document[key])
    root = _text(document['root'])
    if not Path(root).is_absolute():
        raise ConfigError('type_invalid')
    binding = _binding(document['controller_binding'])
    read_ref({'path': binding['path'], 'sha256': binding['sha256']})
    if document['author_id'] == document['receiver_id']:
        raise ValueError('origin authority not independent')
    return {'root': root, 'project_id': document['project_id'],
            'grant_directory': canonical_absolute(
                _text(document['grant_directory']))}


def _load_grant(ref, directory, authority, authority_ref, anchor):
    document = _load_json(ref)
    _mapping(document, _GRANT_KEYS)
    if (document['schema'] != GRANT_SCHEMA
            or document['decision'] != GRANT_DECISION):
        raise ConfigError('schema_unknown')
    if _text(document['receiver_id']) != authority['receiver_id']:
        raise ValueError('project pin grant receiver mismatch')
    if not _same_ref(_file_ref(document['origin_authority_ref']), anchor):
        raise ValueError('project pin grant origin mismatch')
    if not _same_ref(_file_ref(document['authority_ref']), authority_ref):
        raise ValueError('project pin grant authority mismatch')
    _file_ref(document['source_use_ref'])
    _digest(document['expected_config_digest'])
    if isinstance(document['expected_revision'], bool) or type(
            document['expected_revision']) is not int:
        raise ConfigError('type_invalid')
    reviews = document['scope_review_refs']
    if not isinstance(reviews, list):
        raise ConfigError('type_invalid')
    for review in reviews:
        read_ref(_file_ref(review))
    _require_location(ref, directory)
    return document


def _load_source_use(ref, directory, authority, authority_ref, anchor):
    document = _load_json(ref)
    _mapping(document, _SOURCE_USE_KEYS)
    if (document['schema'] != SOURCE_USE_SCHEMA
            or document['decision'] != SOURCE_USE_DECISION):
        raise ConfigError('schema_unknown')
    if _text(document['receiver_id']) != authority['receiver_id']:
        raise ValueError('project pin source use receiver mismatch')
    if not _same_ref(_file_ref(document['origin_authority_ref']), anchor):
        raise ValueError('project pin source use origin mismatch')
    if not _same_ref(_file_ref(document['authority_ref']), authority_ref):
        raise ValueError('project pin source use authority mismatch')
    _text(document['source_head'])
    allowed = document['allowed_operations']
    if (not isinstance(allowed, list) or len(allowed) != len(ALLOWED_OPERATIONS)
            or any(not isinstance(item, str) or item not in ALLOWED_OPERATIONS
                   for item in allowed) or set(allowed) != set(ALLOWED_OPERATIONS)):
        raise ValueError('project pin operation not admitted')
    refs = document['source_refs']
    if not isinstance(refs, list) or not refs:
        raise ValueError('project pin source refs missing')
    seen = set()
    for item in refs:
        file_ref = _file_ref(item)
        read_ref(file_ref)
        identity = canonical_absolute(file_ref['path'])
        if identity in seen:
            raise ValueError('project pin source refs duplicated')
        seen.add(identity)
    read_ref(_file_ref(document['code_reception_ref']))
    _require_location(ref, directory)
    return document


def _producer_binding():
    from agent_coop import project_pin
    function = getattr(project_pin, 'record_original_probe', None)
    if not callable(function):
        raise ValueError('project pin producer binding unavailable')
    return controller_binding(function)


# 纯 latest/current：只读已校验完整 LC 行，不查磁盘、不读新来源。
def _rows(state):
    from agent_coop import store_lifecycle
    _data, rows, _by_key, _by_id = store_lifecycle._load_rows(state)
    return [row for row in rows if row['document']['axis'] == AXIS]


def latest_row(state):
    """最新完整 project_pin_authority 信封行（含 revoke），无则 None。"""
    best = None
    for row in _rows(state):
        if best is None or row['store_revision'] > best['store_revision']:
            best = row
    return copy.deepcopy(best) if best is not None else None


def current_authority(state):
    """当前 active adoption 的完整原行；最新为 revoke 或无记录时 None。"""
    row = latest_row(state)
    if row is None or row['document']['observation']['operation'] != 'adopt':
        return None
    return row


# 状态顺序：用已校验 LC，而非新集合。
def _require_operation_state(state, observation):
    latest = latest_row(state)
    operation = observation['operation']
    previous = observation['previous_record_digest']
    if operation == 'adopt':
        if latest is None:
            if previous is not None:
                raise ValueError('initial adoption requires null predecessor')
        elif latest['document']['observation']['operation'] == 'adopt':
            raise ValueError('project pin adoption already active')
        elif previous != latest['record_digest']:
            raise ValueError('predecessor is not latest record digest')
        return latest
    if latest is None or latest['document']['observation']['operation'] != 'adopt':
        raise ValueError('revoke requires active adoption')
    if previous != latest['record_digest']:
        raise ValueError('predecessor is not latest record digest')
    stored = latest['document']['observation']
    for key in ('authority_ref', 'source_use_ref', 'origin_authority_ref'):
        if not _same_ref(observation[key], stored[key]):
            raise ValueError('revoke differs from stored adoption')
    return latest


def _require_grant_request(grant, request, state):
    if grant['expected_revision'] != state['revision']:
        raise ValueError('project pin grant revision does not match CAS')
    if grant['expected_config_digest'] != state['config_digest']:
        raise ValueError('project pin grant config drift')
    preimage = copy.deepcopy(request)
    inner = preimage.get('observation')
    if not isinstance(inner, dict) or 'grant_ref' not in inner:
        raise ConfigError('type_invalid')
    del inner['grant_ref']
    if grant['request_preimage'] != preimage:
        raise ValueError('project pin grant preimage differs from request')


def _require_work_refs(state, context, authority):
    from agent_coop import goal_scope
    row = goal_scope.latest_row(state, context['goal_id'])
    if row is None:
        raise ValueError('goal_unbound')
    scope = row['document']['observation']['scope']
    names = {work['work_ref'] for work in scope['work_scopes']}
    if not set(authority['work_refs']).issubset(names):
        raise ValueError('authority work refs outside current scope')
    if context['work_ref'] not in authority['work_refs']:
        raise ValueError('goal work ref outside authority')


def _verify_proof(proof, subject, authority, authority_ref, anchor,
                  source_use_ref, grant_ref):
    if not isinstance(proof, dict) or set(proof) != _PROOF_KEYS:
        raise ValueError('project pin controller proof shape invalid')
    if proof['subject_digest'] != canonical_digest(subject):
        raise ValueError('project pin controller subject digest mismatch')
    if proof['controller_id'] != authority['controller_id']:
        raise ValueError('project pin controller identity mismatch')
    if proof['actor_id'] != authority['receiver_id']:
        raise ValueError('project pin controller actor mismatch')
    if proof['scope_complete'] is not True:
        raise ValueError('project pin controller scope incomplete')
    if not _same_ref(proof['issuer_authority_ref'], authority_ref):
        raise ValueError('project pin issuer authority mismatch')
    if not _same_ref(proof['origin_authority_ref'], anchor):
        raise ValueError('project pin origin authority mismatch')
    if not _same_ref(proof['source_use_ref'], source_use_ref):
        raise ValueError('project pin source use proof mismatch')
    if not _same_ref(proof['grant_ref'], grant_ref):
        raise ValueError('project pin grant proof mismatch')


def _require_sources(state, document, request, observation, store):
    """核帧/配置锚/来源域/authority/adoption 快照/grant/SourceUse，返回来源事实。"""
    if (document.get('axis') != AXIS or request.get('axis') != AXIS
            or request.get('schema') != REQUEST_SCHEMA
            or document.get('parent_work_ref') is not None):
        raise ConfigError('type_invalid')
    config = state.get('config') or {}
    anchor = config.get('goal_authority_ref')
    if anchor is None:
        raise ConfigError('goal_authority_unconfigured')
    if canonical_digest(config) != state.get('config_digest'):
        raise ValueError('project pin config digest drift')
    origin = _load_origin(anchor)
    root = canonical_absolute(store.root)
    if canonical_absolute(origin['root']) != root:
        raise ValueError('project pin origin root mismatch')
    directory = origin['grant_directory']
    authority = observation['authority']
    authority_ref = observation['authority_ref']
    if not _same_ref(observation['origin_authority_ref'], anchor):
        raise ValueError('project pin observation origin mismatch')
    if canonical_absolute(authority['root']) != root:
        raise ValueError('project pin authority root mismatch')
    if authority['project_id'] != origin['project_id']:
        raise ValueError('project pin authority project mismatch')
    if document.get('work_ref') != 'project:' + authority['project_id'] + ':pin-authority':
        raise ConfigError('type_invalid')
    if document.get('source') != authority['receiver_id']:
        raise ValueError('project pin source receiver mismatch')
    operation = observation['operation']
    latest = _require_operation_state(state, observation)
    if operation == 'adopt':
        _require_location(authority_ref, directory)
        if _authority(_load_json(authority_ref)) != authority:
            raise ValueError('project pin authority snapshot drift')
    elif latest['document']['observation']['authority'] != authority:
        raise ValueError('revoke authority snapshot differs from adoption')
    grant_ref = observation['grant_ref']
    grant = _load_grant(grant_ref, directory, authority, authority_ref, anchor)
    if not _same_ref(_file_ref(grant['source_use_ref']),
                     observation['source_use_ref']):
        raise ValueError('project pin source use ref mismatch')
    _load_source_use(_file_ref(grant['source_use_ref']), directory, authority,
                     authority_ref, anchor)
    _require_grant_request(grant, request, state)
    return root, anchor, authority, authority_ref, grant_ref, operation


def _authorize(state, document, request, controller_check, store):
    observation = validate_observation(document['observation'])
    root, anchor, authority, authority_ref, grant_ref, operation = (
        _require_sources(state, document, request, observation, store))
    if not callable(controller_check):
        raise ValueError('trusted project pin controller required')
    try:
        actual = controller_binding(controller_check)
    except (ValueError, TypeError) as error:
        raise ValueError('project pin controller binding unavailable') from error
    if actual != authority['controller_binding']:
        raise ValueError('project pin controller code/file binding drift')
    if _producer_binding() != authority['producer_binding']:
        raise ValueError('project pin producer binding drift')
    goal_record_digest = None
    if operation == 'adopt':
        from agent_coop import goal_authorization
        context = observation['goal_context']
        if (context['project_id'] != authority['project_id']
                or context['binding_digest'] != authority['binding_digest']):
            raise ValueError('project pin goal context identity mismatch')
        result = goal_authorization.require_action(store, state, context)
        if result.get('decision') != 'scope_eligible':
            raise ValueError('project pin goal scope not eligible')
        goal_record_digest = result['goal_record_digest']
        _require_work_refs(state, context, authority)
    subject = {
        'axis': AXIS, 'root': root, 'project_id': authority['project_id'],
        'binding_digest': authority['binding_digest'],
        'operation': operation, 'revision': state['revision'],
        'config_digest': state['config_digest'],
        'request_digest': canonical_digest(request),
        'origin_authority_ref': observation['origin_authority_ref'],
        'authority_ref': authority_ref,
        'source_use_ref': observation['source_use_ref'],
        'grant_ref': grant_ref,
        'authority_record_digest': observation['previous_record_digest'],
        'goal_record_digest': goal_record_digest}
    proof = controller_check(AXIS, subject)
    _verify_proof(proof, subject, authority, authority_ref, anchor,
                  observation['source_use_ref'], grant_ref)
    return copy.deepcopy(proof)


def authorize_receipt(state, document, request, controller_check, *, store):
    """LC proceed 后的授权/来源/subject-proof 核验；无 Store 写入副作用。

    same-key 回放与内容冲突已在原 classifier 先行返回，不进入本函数；文件缺失
    或不可读统一关闭为 ``ValueError``（ConfigError 子类），不泄漏 OSError。
    """
    try:
        return _authorize(state, document, request, controller_check, store)
    except OSError as error:
        raise ConfigError('project_pin_source_unavailable') from error
