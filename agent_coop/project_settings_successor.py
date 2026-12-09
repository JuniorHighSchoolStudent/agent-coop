"""同 Store project settings/binding 后继：显式 LC head 选择与同 CAS 追加。

范围：沿既有 work_dispatch 轴与 REGISTRATION_SCHEMA 新增 operation='settings_successor'
的闭集观察；`current_settings` 纯选唯一有效 head，`apply_successor` 是原 LC proceed 的
axis 钩子，只在同一受管事务内追加 LC 信封，不另开事务/台账/集合、不改初配 config、
不重建 root、不新建 scheduler/tree/branch。来源/采用/覆盖/角色/Goal/C1 当前性逐项核，
任一不符整条零写；新请求/来源/grant/Controller Proof 复用既有 ProjectExecutionGate。
"""
import copy

from agent_coop import project_settings
from agent_coop import project_execution_contracts as contracts
from agent_coop.authority_guard import ConfigError
from agent_coop.paths import canonical_absolute
from agent_coop.store import canonical_digest

AXIS = 'work_dispatch'
OPERATION = contracts.SETTINGS_SUCCESSOR_OPERATION
OBSERVATION_KEYS = contracts.SETTINGS_SUCCESSOR_OBS_KEYS
ENVELOPE_SCHEMA = 'lifecycle-receipt-store-record/1'
ENVELOPE_KEYS = frozenset({
    'schema', 'record_digest', 'idempotency_key', 'request_digest',
    'store_revision', 'document'})


def _settings_work_ref(project_id):
    return 'project:' + project_id + ':settings'


def _goal_context(value):
    """settings 后继的 goal context：work_ref 为 settings 轴，允许非 step。"""
    return contracts._goal_context(value, require_step=False)


def validate_observation(value):
    """settings_successor 十键闭集；previous 可空（首次承接种子）或摘要（严格后继）。"""
    contracts._mapping(value, OBSERVATION_KEYS)
    if value['operation'] != OPERATION:
        raise ConfigError('type_invalid')
    previous = value['previous_record_digest']
    if previous is not None:
        previous = contracts._digest(previous)
    return {
        'operation': OPERATION,
        'project_id': contracts._text(value['project_id']),
        'previous_record_digest': previous,
        'settings_ref': contracts._ref(value['settings_ref']),
        'adoption_ref': contracts._ref(value['adoption_ref']),
        'binding_digest': contracts._digest(value['binding_digest']),
        'goal_context': _goal_context(value['goal_context']),
        'authority_ref': contracts._ref(value['authority_ref']),
        'source_use_ref': contracts._ref(value['source_use_ref']),
        'grant_ref': contracts._ref(value['grant_ref'])}


def _raw_rows(state):
    data = state.get('data') if isinstance(state, dict) else None
    if data is None:
        return []
    if not isinstance(data, dict):
        raise ConfigError('type_invalid')
    rows = data.get('lifecycle_receipts')
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise ConfigError('type_invalid')
    result = []
    for row in rows:
        if not isinstance(row, dict):
            raise ConfigError('type_invalid')
        document = row.get('document')
        if not isinstance(document, dict) or document.get('axis') != AXIS:
            continue
        observation = document.get('observation')
        if not isinstance(observation, dict):
            continue
        if observation.get('operation') != OPERATION:
            continue
        result.append(row)
    return result


def _validated_row(row):
    """复算 settings_successor 信封的 record_digest/request_digest/闭集观察。"""
    if set(row) != ENVELOPE_KEYS or row.get('schema') != ENVELOPE_SCHEMA:
        raise ConfigError('settings_successor_record_invalid')
    if isinstance(row['store_revision'], bool) or type(row['store_revision']) is not int:
        raise ConfigError('type_invalid')
    body = {key: value for key, value in row.items() if key != 'record_digest'}
    if row['record_digest'] != canonical_digest(body):
        raise ConfigError('settings_successor_record_invalid')
    document = row['document']
    if not isinstance(document, dict):
        raise ConfigError('type_invalid')
    request = {'schema': contracts.REGISTRATION_SCHEMA,
               'idempotency_key': row['idempotency_key'], **document}
    normalized = contracts.validate_registration_request(request)
    if canonical_digest(normalized) != row['request_digest']:
        raise ConfigError('settings_successor_record_invalid')
    return normalized


def _chain(rows):
    """线性唯一链：根 previous=null；fork/orphan/cycle/重复摘要一律 failclosed。"""
    by_digest = {}
    for row, observation in rows:
        if row['record_digest'] in by_digest:
            raise ConfigError('settings_successor_fork')
        by_digest[row['record_digest']] = (row, observation)
    roots = [item for item in rows if item[1]['previous_record_digest'] is None]
    if len(roots) != 1:
        raise ConfigError('settings_successor_fork')
    next_of = {}
    for row, observation in rows:
        previous = observation['previous_record_digest']
        if previous is None:
            continue
        if previous not in by_digest:
            raise ConfigError('settings_successor_orphan')
        if previous in next_of:
            raise ConfigError('settings_successor_fork')
        next_of[previous] = (row, observation)
    chain, seen = [roots[0]], {roots[0][0]['record_digest']}
    while chain[-1][0]['record_digest'] in next_of:
        nxt = next_of[chain[-1][0]['record_digest']]
        if nxt[0]['record_digest'] in seen:
            raise ConfigError('settings_successor_cycle')
        seen.add(nxt[0]['record_digest'])
        chain.append(nxt)
    if len(chain) != len(rows):
        raise ConfigError('settings_successor_orphan')
    return chain


def current_settings(state, *, project_id=None, view='current'):
    """纯选唯一有效 head；无行返回 None，链损坏/分叉/环 failclosed 抛错。"""
    if view != 'current':
        raise ConfigError('type_invalid')
    if project_id is not None:
        project_id = contracts._text(project_id)
    rows = []
    for row in _raw_rows(state):
        observation = _validated_row(row)['observation']
        if project_id is not None and observation['project_id'] != project_id:
            continue
        rows.append((row, observation))
    if not rows:
        return None
    projects = {observation['project_id'] for _row, observation in rows}
    if project_id is None:
        if len(projects) != 1:
            return None
        project_id = next(iter(projects))
    row, observation = _chain(rows)[-1]
    return {
        'project_id': observation['project_id'],
        'binding_digest': observation['binding_digest'],
        'settings_ref': copy.deepcopy(observation['settings_ref']),
        'adoption_ref': copy.deepcopy(observation['adoption_ref']),
        'record_digest': row['record_digest'],
        'store_revision': row['store_revision']}


def _require_frame(store, state, next_revision, document, observation,
                   controller_check):
    config = state.get('config') or {}
    if config.get('authority_scope') != 'stage_store' or 'runtime_policy' in config:
        raise ConfigError('project_execution_root_unsupported')
    if isinstance(next_revision, bool) or type(next_revision) is not int:
        raise ConfigError('type_invalid')
    if not callable(controller_check):
        raise ConfigError('controller_required')
    if document['work_ref'] != _settings_work_ref(observation['project_id']):
        raise ConfigError('work_ref_mismatch')


def _require_authority(store, authority, observation, controller_check):
    from agent_coop import resource_policy
    if canonical_absolute(store.root) != canonical_absolute(authority['root']):
        raise ConfigError('authority_root_mismatch')
    if resource_policy.controller_binding(controller_check) != authority['controller_binding']:
        raise ConfigError('controller_binding_drift')
    if observation['project_id'] != authority['project_id']:
        raise ConfigError('project_mismatch')
    if observation['binding_digest'] != authority['binding_digest']:
        raise ConfigError('binding_digest_mismatch')


def _validated_settings(observation):
    settings_ref = observation['settings_ref']
    adoption_ref = observation['adoption_ref']
    settings = project_settings.validate_settings(
        project_settings._read_json(settings_ref))
    project_settings._coverage(settings)
    project_settings.validate_adoption(
        project_settings._read_json(adoption_ref), settings_ref, settings)
    if settings['project_id'] != observation['project_id']:
        raise ConfigError('project_mismatch')
    return settings


def _validated_seed(config, observation):
    """受保护初配+已核旧 adoption 作为首后继真实前驱，必须真实验证而非空放。"""
    seed_settings_ref = config.get('project_settings_ref')
    seed_adoption_ref = config.get('project_settings_adoption_ref')
    if seed_settings_ref is None or seed_adoption_ref is None:
        raise ConfigError('settings_anchor_incomplete')
    seed_settings_ref = contracts._ref(seed_settings_ref)
    seed_adoption_ref = contracts._ref(seed_adoption_ref)
    seed_settings = project_settings.validate_settings(
        project_settings._read_json(seed_settings_ref))
    project_settings._coverage(seed_settings)
    project_settings.validate_adoption(
        project_settings._read_json(seed_adoption_ref),
        seed_settings_ref, seed_settings)
    if seed_settings['project_id'] != observation['project_id']:
        raise ConfigError('project_mismatch')
    return seed_settings_ref, seed_adoption_ref, seed_settings


def _require_predecessor(state, observation, settings, adoption_ref):
    config = state.get('config') or {}
    head = current_settings(state, project_id=observation['project_id'])
    previous = observation['previous_record_digest']
    if head is None:
        if previous is not None:
            raise ConfigError('settings_predecessor_unproven')
        seed_settings_ref, seed_adoption_ref, seed_settings = _validated_seed(
            config, observation)
        if (observation['settings_ref'] == seed_settings_ref
                and adoption_ref == seed_adoption_ref):
            return
        if (observation['settings_ref'] == seed_settings_ref
                or adoption_ref == seed_adoption_ref):
            raise ConfigError('settings_successor_not_new')
        if settings['revision'] <= seed_settings['revision']:
            raise ConfigError('settings_revision_not_successor')
        return
    if previous != head['record_digest']:
        raise ConfigError('settings_predecessor_stale')
    if (observation['settings_ref'] == head['settings_ref']
            or adoption_ref == head['adoption_ref']):
        raise ConfigError('settings_successor_not_new')
    if head['project_id'] != observation['project_id']:
        raise ConfigError('project_mismatch')
    previous_settings = project_settings.validate_settings(
        project_settings._read_json(head['settings_ref']))
    if settings['revision'] <= previous_settings['revision']:
        raise ConfigError('settings_revision_not_successor')


def _require_current_binding(store, state, observation, settings):
    readback = store.read_admitted_binding_bundle(
        project_id=observation['project_id'],
        binding_digest=observation['binding_digest'])
    if (readback.get('observed_revision') != state['revision']
            or readback.get('project_id') != observation['project_id']
            or readback.get('binding_digest') != observation['binding_digest']):
        raise ConfigError('binding_not_current')
    bundle = readback['bundle']
    for kind in project_settings.PROPOSAL_KEYS:
        proposal = project_settings._read_json(settings['proposal_refs'][kind])
        if canonical_digest(proposal) != canonical_digest(bundle[kind]):
            raise ConfigError('settings_current_triad_mismatch')
    roles = {item.get('role_instance_id')
             for item in bundle['role_spec'].get('role_instances', [])}
    assigned = {item.get('role_instance_id')
                for item in bundle['assignment'].get('entries', [])}
    for role in settings['work_bindings']:
        if role not in roles or role not in assigned:
            raise ConfigError('settings_role_unbound')


def _require_goal(store, state, observation):
    from agent_coop import goal_authorization
    context = observation['goal_context']
    if (context['project_id'] != observation['project_id']
            or context['binding_digest'] != observation['binding_digest']
            or context['action'] != 'dispatch'
            or context['work_ref'] != _settings_work_ref(observation['project_id'])):
        raise ConfigError('goal_context_mismatch')
    # 该新操作必须真实过 Goal scope/currentness/C1 门；不看 ever_enforced 才放权。
    goal_authorization.require_action(store, state, context)


def _preimage(request):
    preimage = copy.deepcopy(request)
    preimage['observation'].pop('grant_ref', None)
    return preimage


def apply_successor(store, state, next_revision, request, controller_check):
    """原 LC proceed 的 settings successor 钩子；成功返回 None，冲突码由分类器先行。"""
    document = contracts.validate_registration_request(request)
    observation = document['observation']
    _require_frame(store, state, next_revision, document, observation,
                   controller_check)
    from agent_coop import work_dispatch
    authority = work_dispatch._load_authority(observation['authority_ref'])
    _require_authority(store, authority, observation, controller_check)
    work_dispatch._load_source_use(
        observation['source_use_ref'], observation['authority_ref'], authority,
        OPERATION)
    settings = _validated_settings(observation)
    _require_predecessor(state, observation, settings, observation['adoption_ref'])
    _require_current_binding(store, state, observation, settings)
    _require_goal(store, state, observation)
    subject = {
        'axis': AXIS, 'root': canonical_absolute(store.root),
        'project_id': observation['project_id'],
        'binding_digest': observation['binding_digest'],
        'operation': OPERATION,
        'revision': state['revision'], 'config_digest': state['config_digest'],
        'request_digest': canonical_digest(request),
        'origin_authority_ref': authority['origin_authority_ref'],
        'authority_ref': observation['authority_ref'],
        'source_use_ref': observation['source_use_ref'],
        'grant_ref': observation['grant_ref'],
        'request_preimage': _preimage(request)}
    proof = controller_check(AXIS, subject)
    work_dispatch._verify_proof(
        proof, subject, authority, observation['source_use_ref'],
        observation['grant_ref'])
    return None


__all__ = ['AXIS', 'OPERATION', 'validate_observation', 'current_settings',
           'apply_successor']
