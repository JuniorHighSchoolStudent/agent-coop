"""PC authority 产品 Gate：真实 Root 来源/authority/SourceUse/grant 核验与 proof。

范围：作 Core 实际 ``controller_check``，仅凭本实例冻结的 PC authority_ref 与
SourceUse_ref 复核真实 Root 文件域、当前 Store 的 config/revision、所选 adoption
及本次 subject 的 Root 派生身份，然后返回八键 proof。不写 Store、不造 Root
grant/SourceUse/台账/新 CodeReception schema、不复制 Controller 协议、不做进程
启动/C4/permit。构造期不做 IO（供先冻结 codebinding 再形成无环 Root 文档），
运行期完整核。来源：pipeline-pc-rm §2、project-pin-metadata 合同。
状态：候选实现；本作者未执行测试，不自报 PASS/SourceUse。
"""
import copy

from agent_coop import project_pin_authority as _authority
from agent_coop.authority_guard import ConfigError
from agent_coop.paths import canonical_absolute
from agent_coop.resource_policy import controller_binding
from agent_coop.store import Store, canonical_digest

__all__ = ['ProjectPinGate', 'controller_for', 'current_gate']

_PC_AXES = ('project_pin_authority', 'project_pin_reservation')
_ACTIONS = frozenset({'project_pin_authority', 'project_pin_reservation',
                      'project_pin', 'project_pin_probe'})
_DELEGATED = {'project_pin_reservation': 'reserve', 'project_pin': 'pin',
              'project_pin_probe': 'observe'}
_AUTHORITY_OPERATIONS = frozenset({'adopt', 'revoke'})
_SUBJECT_KEYS = frozenset({
    'axis', 'root', 'project_id', 'binding_digest', 'operation', 'revision',
    'config_digest', 'request_digest', 'origin_authority_ref', 'authority_ref',
    'source_use_ref', 'grant_ref', 'authority_record_digest',
    'goal_record_digest'})
_PIN_ONLY = 'readonly_pin_only'


def _same(left, right):
    return _authority._same_ref(left, right)


def _state(root):
    """只读 Store：不创建/不写；缺库/未初始化关闭为 ValueError。"""
    try:
        state = Store(root).read()
    except (OSError, RuntimeError) as error:
        raise ValueError('project pin gate store unavailable') from error
    if canonical_digest(state.get('config') or {}) != state.get('config_digest'):
        raise ValueError('project pin gate config digest drift')
    return state


def _check_state(subject, state, origin):
    if state.get('revision') != subject['revision']:
        raise ValueError('project pin gate revision drift')
    if state.get('config_digest') != subject['config_digest']:
        raise ValueError('project pin gate config drift')
    if canonical_absolute(subject['root']) != canonical_absolute(origin['root']):
        raise ValueError('project pin gate root mismatch')


def _check_base(subject, authority, authority_ref, source_use_ref, anchor):
    if subject['project_id'] != authority['project_id']:
        raise ValueError('project pin gate project mismatch')
    if subject['binding_digest'] != authority['binding_digest']:
        raise ValueError('project pin gate binding mismatch')
    if not _same(subject['origin_authority_ref'], anchor):
        raise ValueError('project pin gate origin mismatch')
    if not _same(subject['authority_ref'], authority_ref):
        raise ValueError('project pin gate authority instance mismatch')
    if not _same(subject['source_use_ref'], source_use_ref):
        raise ValueError('project pin gate source use instance mismatch')


def _check_goal(subject, context, authority, state):
    from agent_coop import goal_scope
    if subject['operation'] == 'revoke':
        if context is not None or subject['goal_record_digest'] is not None:
            raise ValueError('project pin gate revoke goal mismatch')
        return
    if (not isinstance(context, dict) or context.get('action') != 'claim'
            or context.get('project_id') != authority['project_id']
            or context.get('binding_digest') != authority['binding_digest']
            or context.get('work_ref') not in authority['work_refs']):
        raise ValueError('project pin gate goal context invalid')
    row = goal_scope.latest_row(state, context['goal_id'])
    if row is None or row['record_digest'] != subject['goal_record_digest']:
        raise ValueError('project pin gate goal record mismatch')


def _check_authority_order(subject, state):
    latest = _authority.latest_row(state)
    previous = subject['authority_record_digest']
    if subject['operation'] == 'adopt':
        if latest is None:
            if previous is not None:
                raise ValueError('project pin gate initial adoption predecessor')
        elif latest['record_digest'] != previous:
            raise ValueError('project pin gate adoption predecessor mismatch')
        return
    if (latest is None or latest['record_digest'] != previous
            or latest['document']['observation']['operation'] != 'adopt'):
        raise ValueError('project pin gate revoke predecessor mismatch')


def _check_authority(subject, grant, authority, anchor, state):
    preimage = grant['request_preimage']
    if not isinstance(preimage, dict):
        raise ValueError('project pin gate grant preimage invalid')
    rebuilt = copy.deepcopy(preimage)
    observation = rebuilt.get('observation')
    if not isinstance(observation, dict) or 'grant_ref' in observation:
        raise ValueError('project pin gate grant preimage invalid')
    observation['grant_ref'] = copy.deepcopy(subject['grant_ref'])
    if canonical_digest(rebuilt) != subject['request_digest']:
        raise ValueError('project pin gate request digest mismatch')
    if grant['expected_revision'] != subject['revision']:
        raise ValueError('project pin gate grant revision mismatch')
    if grant['expected_config_digest'] != subject['config_digest']:
        raise ValueError('project pin gate grant config mismatch')
    if observation.get('operation') != subject['operation']:
        raise ValueError('project pin gate operation mismatch')
    if observation.get('previous_record_digest') != subject['authority_record_digest']:
        raise ValueError('project pin gate predecessor mismatch')
    if not _same(observation['authority_ref'], subject['authority_ref']):
        raise ValueError('project pin gate authority ref mismatch')
    if not _same(observation['source_use_ref'], subject['source_use_ref']):
        raise ValueError('project pin gate source use ref mismatch')
    if not _same(observation['origin_authority_ref'], anchor):
        raise ValueError('project pin gate origin ref mismatch')
    if _authority._authority(observation['authority']) != authority:
        raise ValueError('project pin gate authority snapshot mismatch')
    if (rebuilt.get('axis') != 'project_pin_authority'
            or rebuilt.get('work_ref')
            != 'project:' + authority['project_id'] + ':pin-authority'
            or rebuilt.get('source') != authority['receiver_id']):
        raise ValueError('project pin gate authority envelope mismatch')
    _check_goal(subject, observation.get('goal_context'), authority, state)
    _check_authority_order(subject, state)


def _check_delegated(subject, authority, anchor, state):
    from agent_coop import goal_scope
    if _DELEGATED.get(subject['axis']) != subject['operation']:
        raise ValueError('project pin gate delegated operation mismatch')
    row = _authority.current_authority(state)
    if row is None:
        raise ValueError('project pin gate adoption inactive')
    observation = row['document']['observation']
    if row['record_digest'] != subject['authority_record_digest']:
        raise ValueError('project pin gate adoption mismatch')
    if observation.get('operation') != 'adopt':
        raise ValueError('project pin gate adoption inactive')
    if observation.get('authority') != authority:
        raise ValueError('project pin gate adoption authority mismatch')
    if observation['authority'].get('purpose') != _PIN_ONLY:
        raise ValueError('project pin gate adoption not pin-only')
    for key in ('authority_ref', 'source_use_ref', 'origin_authority_ref',
                'grant_ref'):
        target = subject[key]
        if not _same(observation[key], target):
            raise ValueError('project pin gate adoption ref mismatch')
    rows = goal_scope.goal_rows(state)
    if not any(row['record_digest'] == subject['goal_record_digest']
               for row in rows):
        raise ValueError('project pin gate goal record unproven')


def _proof(subject, authority, authority_ref, anchor, source_use_ref, grant_ref):
    return {
        'subject_digest': canonical_digest(subject),
        'controller_id': authority['controller_id'],
        'actor_id': authority['receiver_id'],
        'scope_complete': True,
        'issuer_authority_ref': copy.deepcopy(authority_ref),
        'origin_authority_ref': copy.deepcopy(anchor),
        'source_use_ref': copy.deepcopy(source_use_ref),
        'grant_ref': copy.deepcopy(grant_ref)}


class ProjectPinGate:
    """真实 PC authority Gate；同一 code 的错实例/错捕获在运行期拒绝。"""

    def __init__(self, authority_ref, source_use_ref):
        # 只冻结 shape，不读未生成文档。
        self._authority_ref = _authority._file_ref(authority_ref)
        self._source_use_ref = _authority._file_ref(source_use_ref)

    def _load_origin(self):
        authority = _authority._authority(
            _authority._load_json(self._authority_ref))
        anchor = authority['origin_authority_ref']
        origin = _authority._load_origin(anchor)
        if (canonical_absolute(authority['root'])
                != canonical_absolute(origin['root'])
                or authority['project_id'] != origin['project_id']):
            raise ValueError('project pin gate authority origin mismatch')
        _authority._require_location(
            self._authority_ref, origin['grant_directory'])
        return authority, anchor, origin

    def __call__(self, action, subject):
        try:
            return self._verify(action, subject)
        except OSError as error:
            raise ConfigError('project_pin_gate_source_unavailable') from error
        except (KeyError, TypeError) as error:
            raise ConfigError('project_pin_gate_input_invalid') from error

    def _verify(self, action, subject):
        if (not isinstance(subject, dict) or set(subject) != _SUBJECT_KEYS
                or action not in _ACTIONS or subject['axis'] != action
                or isinstance(subject['revision'], bool)
                or type(subject['revision']) is not int):
            raise ValueError('project pin gate subject shape invalid')
        authority, anchor, origin = self._load_origin()
        if controller_binding(self.__call__) != authority['controller_binding']:
            raise ValueError('project pin gate controller binding drift')
        grant_ref = _authority._file_ref(subject['grant_ref'])
        grant = _authority._load_grant(
            grant_ref, origin['grant_directory'], authority,
            self._authority_ref, anchor)
        if not _same(grant['source_use_ref'], self._source_use_ref):
            raise ValueError('project pin gate grant source use mismatch')
        source_use = _authority._load_source_use(
            self._source_use_ref, origin['grant_directory'], authority,
            self._authority_ref, anchor)
        if subject['operation'] not in source_use['allowed_operations']:
            raise ValueError('project pin gate operation not admitted')
        _check_base(subject, authority, self._authority_ref,
                    self._source_use_ref, anchor)
        state = _state(origin['root'])
        _check_state(subject, state, origin)
        if subject['operation'] in _AUTHORITY_OPERATIONS:
            _check_authority(subject, grant, authority, anchor, state)
        else:
            _check_delegated(subject, authority, anchor, state)
        return _proof(subject, authority, self._authority_ref, anchor,
                      self._source_use_ref, grant_ref)


def _managed(state):
    """纯扫描 loaded state：是否曾有 PC authority/reservation 管理，不做 IO。"""
    data = state.get('data') if isinstance(state, dict) else None
    if not isinstance(data, dict):
        return True
    rows = data.get('lifecycle_receipts')
    if rows is None:
        return False
    if not isinstance(rows, list):
        return True
    return any(isinstance(row, dict) and isinstance(row.get('document'), dict)
               and row['document'].get('axis') in _PC_AXES for row in rows)


def current_gate(state):
    """未曾 PC 管理返回 None；曾管理则只从当前 adoption 构造 Gate，否则拒。"""
    if not _managed(state):
        return None
    row = _authority.current_authority(state)
    if row is None:
        raise ValueError('project pin gate authority unavailable')
    observation = row['document']['observation']
    if not isinstance(observation, dict):
        raise ValueError('project pin gate authority unavailable')
    return ProjectPinGate(observation['authority_ref'],
                          observation['source_use_ref'])


def controller_for(state, explicit=None):
    """返回 (managed_pc, callback)；显式 controller 精确使用，不静默改 kind。"""
    if explicit is not None:
        return True, explicit
    gate = current_gate(state)
    return (gate is not None), gate
