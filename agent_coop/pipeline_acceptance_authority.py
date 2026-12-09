"""R 真实来源/授权/捕获实例门：PipelineAcceptanceGate 受信 Controller。

范围：仅 adopt/revoke/accept 的 Root 来源域、准确 authority/SourceUse/mode grant
与捕获实例核验，并返回固定八键 Controller proof；只读同一 Store 及其初配
``config.goal_authority_ref`` 指向的 Goal 原始域，不写 Store/root、不签 Root、
不生成 adoption/accept 票、不代 Core 判交付/意见/验证/quorum。

来源域：同 Store 初配 Goal authority 的 root/receiver/grant_directory；新 R
authority 的 ``origin_authority_ref`` 必须等此锚，issuer（新 R authority）必须
不同于 origin；authority/SourceUse/mode grant 必须为该受信目录下的普通
``.json``；Controller 的 code/file 绑定必须等于当次真实实例，另一同代码捕获
实例不等价。adopt 经 ``goal_authorization.require_action`` 核 G 当前性与 C1
loaded revision；revoke 只安全撤回；accept 沿所选 active adoption 的
SourceUse/grant 委托，不另请 Root 搬票。

维护：本模块是 R 捕获实例 Controller 的单一 owner；DTO 闭集复用
``pipeline_acceptance_contracts``，当前 adoption 链复用
``pipeline_acceptance.select_current_adoption``。来源：pipeline-acceptance
qualified contract 2dd9025d、作者补正 b44dca06、lifecycle supplement 4fc44ccd。
"""
import copy
import json
from pathlib import Path

from agent_coop import goal_authorization
from agent_coop.authority_guard import ConfigError
from agent_coop.paths import canonical_absolute
from agent_coop.pipeline_acceptance import select_current_adoption
from agent_coop.pipeline_acceptance_contracts import (
    AXIS, AUTHORITY_KEYS, AUTHORITY_SCHEMA, OPERATIONS, validate_observation)
from agent_coop.resource_policy import controller_binding, read_ref
from agent_coop.store import Store, canonical_digest

__all__ = ['PipelineAcceptanceGate']

REQUEST_SCHEMA = 'pipeline-acceptance-request/1'
PURPOSE = 'linear_review_gated_only'
SOURCE_USE_SCHEMA = 'Root-pipeline-source-use/1'
SOURCE_USE_DECISION = 'ADMIT_EXACT_PIPELINE_ACCEPTANCE'
GRANT_SCHEMA = 'Root-pipeline-mode-grant/1'
GRANT_DECISION = 'AUTHORIZE_EXACT_PIPELINE_MODE'
ALLOWED_OPERATIONS = frozenset({'adopt', 'revoke', 'accept', 'advance'})
SUBJECT_KEYS = frozenset({
    'axis', 'root', 'project_id', 'binding_digest', 'policy_digest', 'operation',
    'revision', 'config_digest', 'request_digest', 'origin_authority_ref',
    'authority_ref', 'source_use_ref', 'grant_ref', 'authority_record_digest',
    'goal_record_digest'})
SOURCE_USE_KEYS = frozenset({
    'schema', 'decision', 'receiver_id', 'origin_authority_ref', 'authority_ref',
    'source_head', 'source_refs', 'code_reception_ref', 'allowed_operations'})
GRANT_KEYS = frozenset({
    'schema', 'decision', 'receiver_id', 'origin_authority_ref', 'authority_ref',
    'source_use_ref', 'expected_config_digest', 'expected_revision',
    'request_preimage', 'scope_review_refs'})
CODE_KEYS = frozenset({'decision', 'receiver_id', 'source_head'})
_FILE_KEYS = frozenset({'path', 'sha256'})
_BINDING_KEYS = frozenset({'path', 'sha256', 'code_sha256'})
_HEX = frozenset('0123456789abcdef')


# --------------------------------------------------------------------------- #
# 严格闭集：拒额外/缺键、重复 JSON 键、NaN/Infinity；read_ref 逐件核真实字节。
# --------------------------------------------------------------------------- #
def _reject_constant(_value):
    raise ValueError('non-finite number rejected')


def _no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key rejected')
        result[key] = value
    return result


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


def _same_ref(left, right):
    return (canonical_absolute(_text(left['path']))
            == canonical_absolute(_text(right['path']))
            and _digest(left['sha256']) == _digest(right['sha256']))


def _read(ref):
    return json.loads(read_ref(_file_ref(ref)),
                      parse_constant=_reject_constant,
                      object_pairs_hook=_no_duplicates)


def _location(ref, directory):
    path = Path(canonical_absolute(_text(ref['path'])))
    if path.parent != Path(directory) or path.suffix != '.json':
        raise ValueError('pipeline acceptance source outside trusted directory')
    if path.is_symlink():
        raise ValueError('pipeline acceptance source reparse rejected')


# --------------------------------------------------------------------------- #
# Root 域与原件：仅沿同 Store 初配 Goal authority 的 root/receiver/grant_directory。
# --------------------------------------------------------------------------- #
def _origin(anchor):
    document = _read(anchor)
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
            'receiver_id': document['receiver_id'],
            'grant_directory': canonical_absolute(_text(document['grant_directory']))}


def _authority(ref):
    document = _read(ref)
    _mapping(document, AUTHORITY_KEYS)
    if (document['schema'] != AUTHORITY_SCHEMA
            or document['purpose'] != PURPOSE):
        raise ConfigError('schema_unknown')
    root = _text(document['root'])
    if not Path(root).is_absolute():
        raise ConfigError('type_invalid')
    for key in ('project_id', 'author_id', 'receiver_id', 'controller_id'):
        _text(document[key])
    _digest(document['binding_digest'])
    _digest(document['policy_digest'])
    _file_ref(document['origin_authority_ref'])
    binding = _binding(document['controller_binding'])
    read_ref({'path': binding['path'], 'sha256': binding['sha256']})
    if document['author_id'] == document['receiver_id']:
        raise ValueError('pipeline acceptance authority not independent')
    return document


def _source_use(ref, directory, authority, authority_ref, anchor, operation):
    document = _read(ref)
    _mapping(document, SOURCE_USE_KEYS)
    if (document['schema'] != SOURCE_USE_SCHEMA
            or document['decision'] != SOURCE_USE_DECISION):
        raise ConfigError('schema_unknown')
    if _text(document['receiver_id']) != authority['receiver_id']:
        raise ValueError('pipeline acceptance source use receiver mismatch')
    if not _same_ref(_file_ref(document['origin_authority_ref']), anchor):
        raise ValueError('pipeline acceptance source use origin mismatch')
    if not _same_ref(_file_ref(document['authority_ref']), authority_ref):
        raise ValueError('pipeline acceptance source use authority mismatch')
    _text(document['source_head'])
    allowed = document['allowed_operations']
    if (not isinstance(allowed, list) or len(allowed) != len(ALLOWED_OPERATIONS)
            or any(not isinstance(op, str) or op not in ALLOWED_OPERATIONS
                   for op in allowed)
            or set(allowed) != ALLOWED_OPERATIONS or operation not in allowed):
        raise ValueError('pipeline acceptance operation not admitted')
    refs = document['source_refs']
    if not isinstance(refs, list) or not refs:
        raise ValueError('pipeline acceptance source refs missing')
    seed = canonical_absolute(__file__)
    seen, covered = set(), False
    for item in refs:
        file_ref = _file_ref(item)
        read_ref(file_ref)
        identity = canonical_absolute(file_ref['path'])
        if identity in seen:
            raise ValueError('pipeline acceptance source refs duplicated')
        seen.add(identity)
        if identity == seed:
            covered = True
    if not covered:
        raise ValueError('pipeline acceptance source refs do not cover code')
    reception = _file_ref(document['code_reception_ref'])
    code = _read(reception)
    _mapping(code, CODE_KEYS)
    if (code['decision'] != 'ACCEPT'
            or code['receiver_id'] != authority['receiver_id']
            or code['source_head'] != document['source_head']):
        raise ValueError('pipeline acceptance code reception mismatch')
    _location(ref, directory)
    return document


def _grant(ref, directory, authority, authority_ref, anchor):
    document = _read(ref)
    _mapping(document, GRANT_KEYS)
    if (document['schema'] != GRANT_SCHEMA
            or document['decision'] != GRANT_DECISION):
        raise ConfigError('schema_unknown')
    if _text(document['receiver_id']) != authority['receiver_id']:
        raise ValueError('pipeline acceptance grant receiver mismatch')
    if not _same_ref(_file_ref(document['origin_authority_ref']), anchor):
        raise ValueError('pipeline acceptance grant origin mismatch')
    if not _same_ref(_file_ref(document['authority_ref']), authority_ref):
        raise ValueError('pipeline acceptance grant authority mismatch')
    _file_ref(document['source_use_ref'])
    _digest(document['expected_config_digest'])
    if (isinstance(document['expected_revision'], bool)
            or type(document['expected_revision']) is not int):
        raise ConfigError('type_invalid')
    reviews = document['scope_review_refs']
    if not isinstance(reviews, list) or not reviews:
        raise ValueError('pipeline acceptance grant scope reviews missing')
    for review in reviews:
        read_ref(_file_ref(review))
    if not isinstance(document['request_preimage'], dict):
        raise ConfigError('type_invalid')
    _location(ref, directory)
    return document


# --------------------------------------------------------------------------- #
# 请求重建与 subject/observation 交叉校验
# --------------------------------------------------------------------------- #
def _request(grant, subject):
    request = copy.deepcopy(grant['request_preimage'])
    if (request.get('schema') != REQUEST_SCHEMA
            or request.get('axis') != AXIS
            or request.get('parent_work_ref') is not None
            or not isinstance(request.get('work_ref'), str)):
        raise ConfigError('type_invalid')
    observation = request.get('observation')
    if not isinstance(observation, dict) or 'grant_ref' in observation:
        raise ConfigError('type_invalid')
    observation['grant_ref'] = copy.deepcopy(subject['grant_ref'])
    if canonical_digest(request) != subject['request_digest']:
        raise ValueError('pipeline acceptance request digest mismatch')
    return request, validate_observation(observation, request['work_ref'])


def _cross(observation, authority, subject):
    if observation['operation'] != subject['operation']:
        raise ValueError('pipeline acceptance operation mismatch')
    if not _same_ref(observation['authority_ref'], subject['authority_ref']):
        raise ValueError('pipeline acceptance observation authority mismatch')
    if not _same_ref(observation['source_use_ref'], subject['source_use_ref']):
        raise ValueError('pipeline acceptance observation source use mismatch')
    if not _same_ref(observation['grant_ref'], subject['grant_ref']):
        raise ValueError('pipeline acceptance observation grant mismatch')
    if observation['previous_record_digest'] != subject['authority_record_digest']:
        raise ValueError('pipeline acceptance previous adoption mismatch')
    if observation['policy']['policy_digest'] != subject['policy_digest']:
        raise ValueError('pipeline acceptance policy mismatch')
    if not _same_ref(observation['authority']['origin_authority_ref'],
                     subject['origin_authority_ref']):
        raise ValueError('pipeline acceptance observation origin mismatch')
    if observation['authority'] != authority:
        raise ValueError('pipeline acceptance authority snapshot drift')


def _grant_binds(grant, subject, state):
    if grant['expected_config_digest'] != state['config_digest']:
        raise ValueError('pipeline acceptance grant config drift')
    if grant['expected_revision'] != state['revision']:
        raise ValueError('pipeline acceptance grant revision does not match CAS')
    if not _same_ref(_file_ref(grant['authority_ref']), subject['authority_ref']):
        raise ValueError('pipeline acceptance grant authority ref mismatch')
    if not _same_ref(_file_ref(grant['source_use_ref']), subject['source_use_ref']):
        raise ValueError('pipeline acceptance grant source use ref mismatch')
    if not _same_ref(_file_ref(grant['origin_authority_ref']),
                     subject['origin_authority_ref']):
        raise ValueError('pipeline acceptance grant origin ref mismatch')


# --------------------------------------------------------------------------- #
# 操作：adopt 经 G require_action；revoke/accept 沿所选 active adoption 委托。
# --------------------------------------------------------------------------- #
def _row(state, digest):
    data = state.get('data') if isinstance(state, dict) else None
    rows = data.get('lifecycle_receipts') if isinstance(data, dict) else None
    for row in rows or []:
        document = row.get('document') if isinstance(row, dict) else None
        if (isinstance(document, dict) and document.get('axis') == AXIS
                and row.get('record_digest') == digest):
            return row
    return None


def _active(state, policy, subject):
    selection = select_current_adoption(state, policy)
    if selection['status'] != 'active' or selection['adoption'] is None:
        raise ValueError('pipeline acceptance has no active adoption')
    if selection['adoption']['record_digest'] != subject['authority_record_digest']:
        raise ValueError('pipeline acceptance predecessor is not active adoption')
    return selection['adoption']


def _adopt(store, state, observation, authority, subject):
    previous = subject['authority_record_digest']
    selection = select_current_adoption(state, observation['policy'])
    if selection['status'] == 'none':
        if previous is not None:
            raise ValueError('pipeline acceptance initial adopt requires null predecessor')
    elif selection['status'] == 'revoked':
        rows = [row for row in (state.get('data') or {}).get('lifecycle_receipts') or []
                if isinstance(row, dict) and isinstance(row.get('document'), dict)
                and row['document'].get('axis') == AXIS]
        latest = max(rows, key=lambda row: row.get('store_revision', -1),
                     default=None)
        if (latest is None
                or latest['document'].get('observation', {}).get('operation') != 'revoke'
                or previous is None or latest.get('record_digest') != previous):
            raise ValueError('pipeline acceptance re-adopt must follow latest revoke')
    else:
        raise ValueError('pipeline acceptance adopt requires none/revoked chain')
    context = observation['goal_context']
    if (context['project_id'] != authority['project_id']
            or context['binding_digest'] != authority['binding_digest']):
        raise ValueError('pipeline acceptance goal context identity mismatch')
    result = goal_authorization.require_action(store, state, context)
    if result.get('decision') != 'scope_eligible':
        raise ValueError('pipeline acceptance goal scope not eligible')
    if result['goal_record_digest'] != subject['goal_record_digest']:
        raise ValueError('pipeline acceptance goal record mismatch')
    return result['goal_record_digest']


def _revoke(state, observation, subject):
    if subject['goal_record_digest'] is not None:
        raise ValueError('pipeline acceptance revoke requires null goal record')
    adoption = _active(state, observation['policy'], subject)
    stored = adoption['document']['observation']
    if not _same_ref(stored['authority_ref'], subject['authority_ref']):
        raise ValueError('pipeline acceptance revoke authority differs from adoption')
    if not _same_ref(stored['source_use_ref'], subject['source_use_ref']):
        raise ValueError('pipeline acceptance revoke source use differs from adoption')
    return None


def _accept(state, subject):
    _digest(subject['goal_record_digest'])
    row = _row(state, subject['authority_record_digest'])
    if row is None:
        raise ValueError('pipeline acceptance adoption row missing')
    policy = row['document']['observation']['policy']
    adoption = _active(state, policy, subject)
    stored = adoption['document']['observation']
    for key in ('authority_ref', 'source_use_ref', 'grant_ref'):
        if not _same_ref(stored[key], subject[key]):
            raise ValueError('pipeline acceptance accept differs from adoption')
    return subject['goal_record_digest']


# --------------------------------------------------------------------------- #
# subject 闭集与 Root 域绑定：只沿同 Store 初配锚，核真实实例与 CAS 当前性。
# --------------------------------------------------------------------------- #
def _subject(subject, authority_ref, source_use_ref):
    _mapping(subject, SUBJECT_KEYS)
    if subject['axis'] != AXIS or subject['operation'] not in OPERATIONS:
        raise ConfigError('type_invalid')
    root_text = _text(subject['root'])
    if not Path(root_text).is_absolute():
        raise ConfigError('type_invalid')
    _text(subject['project_id'])
    for key in ('binding_digest', 'policy_digest', 'config_digest',
                'request_digest'):
        _digest(subject[key])
    if (isinstance(subject['revision'], bool)
            or type(subject['revision']) is not int):
        raise ConfigError('type_invalid')
    for key in ('origin_authority_ref', 'authority_ref', 'source_use_ref',
                'grant_ref'):
        _file_ref(subject[key])
    if subject['authority_record_digest'] is not None:
        _digest(subject['authority_record_digest'])
    if subject['goal_record_digest'] is not None:
        _digest(subject['goal_record_digest'])
    if not _same_ref(authority_ref, subject['authority_ref']):
        raise ValueError('pipeline acceptance captured authority differs from subject')
    if not _same_ref(source_use_ref, subject['source_use_ref']):
        raise ValueError('pipeline acceptance captured source use differs from subject')
    return root_text


def _domain(state, root, subject):
    config = state.get('config') or {}
    anchor = config.get('goal_authority_ref')
    if anchor is None:
        raise ConfigError('goal_authority_unconfigured')
    if canonical_digest(config) != state.get('config_digest'):
        raise ValueError('pipeline acceptance config digest drift')
    origin = _origin(anchor)
    if canonical_absolute(origin['root']) != root:
        raise ValueError('pipeline acceptance origin root mismatch')
    if not _same_ref(subject['origin_authority_ref'], anchor):
        raise ValueError('pipeline acceptance subject origin mismatch')
    if _same_ref(subject['authority_ref'], anchor):
        raise ValueError('pipeline acceptance issuer equals origin')
    authority = _authority(subject['authority_ref'])
    if canonical_absolute(authority['root']) != root:
        raise ValueError('pipeline acceptance authority root mismatch')
    if (authority['project_id'] != origin['project_id']
            or authority['project_id'] != subject['project_id']
            or authority['binding_digest'] != subject['binding_digest']
            or authority['policy_digest'] != subject['policy_digest']):
        raise ValueError('pipeline acceptance authority identity mismatch')
    if authority['receiver_id'] != origin['receiver_id']:
        raise ValueError('pipeline acceptance authority receiver mismatch')
    if not _same_ref(authority['origin_authority_ref'], anchor):
        raise ValueError('pipeline acceptance authority origin mismatch')
    if subject['revision'] != state['revision']:
        raise ValueError('pipeline acceptance subject revision does not match CAS')
    if subject['config_digest'] != state.get('config_digest'):
        raise ValueError('pipeline acceptance subject config drift')
    return anchor, origin, authority


# --------------------------------------------------------------------------- #
# 公开捕获实例 Controller
# --------------------------------------------------------------------------- #
class PipelineAcceptanceGate:
    """捕获准确 R authority/SourceUse 的受信 Controller；构造不做 IO/写。"""

    def __init__(self, authority_ref, source_use_ref):
        self._authority_ref = _file_ref(authority_ref)
        self._source_use_ref = _file_ref(source_use_ref)

    def __call__(self, action, subject):
        if action != AXIS:
            raise ValueError('pipeline acceptance gate action mismatch')
        try:
            return self._run(action, subject)
        except (OSError, RuntimeError) as error:
            raise ValueError('pipeline acceptance source unavailable') from error

    def _run(self, action, subject):
        root_text = _subject(subject, self._authority_ref, self._source_use_ref)
        store = Store(root_text)
        state = store.read()
        root = canonical_absolute(store.root)
        if canonical_absolute(root_text) != root:
            raise ValueError('pipeline acceptance subject root is not store root')
        anchor, origin, authority = _domain(state, root, subject)
        if controller_binding(self) != authority['controller_binding']:
            raise ValueError('pipeline acceptance controller code/file binding drift')
        _source_use(subject['source_use_ref'], origin['grant_directory'],
                    authority, subject['authority_ref'], anchor,
                    subject['operation'])
        if subject['operation'] in ('adopt', 'revoke'):
            grant = _grant(subject['grant_ref'], origin['grant_directory'],
                           authority, subject['authority_ref'], anchor)
            _grant_binds(grant, subject, state)
            _, observation = _request(grant, subject)
            _cross(observation, authority, subject)
            if subject['operation'] == 'adopt':
                _adopt(store, state, observation, authority, subject)
            else:
                _revoke(state, observation, subject)
        else:
            _grant(subject['grant_ref'], origin['grant_directory'], authority,
                   subject['authority_ref'], anchor)
            _accept(state, subject)

        return {
            'subject_digest': canonical_digest(subject),
            'controller_id': authority['controller_id'],
            'actor_id': authority['receiver_id'],
            'scope_complete': True,
            'issuer_authority_ref': subject['authority_ref'],
            'origin_authority_ref': subject['origin_authority_ref'],
            'source_use_ref': subject['source_use_ref'],
            'grant_ref': subject['grant_ref']}
