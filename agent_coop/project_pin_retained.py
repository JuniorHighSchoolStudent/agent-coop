"""PC 保留原件关联：把既有受信原件关联到新 WorkRef/C1，不改旧票、不续期。

范围：复用原 adopt/observe RootGate、Goal、current bundle、严格 capture 与签 LC 链；
只新增一条最小 ``project_pin_retained`` 审计行，并为仍有效的原 PC 观察补一条新
WorkRef 的 ``project_pin_probe`` 关联行（证据仍指向原 carrier/原件字节）。
不重建 Popen/ActualCapture、不把 owned JSON 当可信捕获、不造 availability、
不建平行 ledger/调度/品牌路由。关联需新 Root 授权全前像、新 Goal/new binding、
current PC authority 与 controller proof。状态：候选；Codex 临补幂等与授权留存。
"""
import copy
import re
from datetime import datetime, timezone

from agent_coop.lifecycle_axes import digest as _digest, mapping as _mapping, text as _text
from agent_coop.project_pin import _binding, _file_ref
from agent_coop.store import canonical_digest

AXIS = 'project_pin_retained'
REQUEST_SCHEMA = 'project-pin-retained-request/1'
OBSERVATION_SCHEMA = 'project-pin-retained-observation/1'
SOURCE_CLASSES = frozenset({'pc_observation'})
_STAMP_RE = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z')

_REQUEST_KEYS = frozenset({
    'schema', 'idempotency_key', 'work_ref', 'axis', 'source',
    'parent_work_ref', 'evidence_refs', 'observation', 'grant_ref'})
_OBSERVATION_KEYS = frozenset({
    'schema', 'source_class', 'original_work_ref', 'original_record_digest',
    'original_observed_at', 'original_expires_at', 'evidence_record_digest',
    'observation_record_digest', 'capture_ref', 'capture_sha256',
    'producer_binding', 'goal_context', 'authority_record_digest'})

__all__ = ['AXIS', 'REQUEST_SCHEMA', 'OBSERVATION_SCHEMA', 'SOURCE_CLASSES',
           'validate_observation', 'associate', 'retained_snapshot']


def _stamp(value):
    if not isinstance(value, str) or _STAMP_RE.fullmatch(value) is None:
        raise ValueError('retained_timestamp_invalid')
    return value


def _goal_context(context):
    from agent_coop import project_pin as pc
    if not isinstance(context, dict) or pc._GOAL_KEYS - set(context):
        raise ValueError('goal_context_invalid')
    if context['action'] != 'claim':
        raise ValueError('goal_context_invalid')
    for key in ('goal_id', 'project_id', 'work_ref'):
        _text(context[key])
    _digest(context['binding_digest'])
    return copy.deepcopy(context)


def validate_observation(value):
    """闭合保留观察：类/身份/原时间/捕获/新授权门；未知类显式 unsupported。"""
    _mapping(value, _OBSERVATION_KEYS)
    if value['schema'] != OBSERVATION_SCHEMA:
        raise ValueError('retained_observation_schema_invalid')
    source_class = value['source_class']
    if source_class not in SOURCE_CLASSES:
        raise ValueError('retained_source_class_unsupported')
    _text(value['original_work_ref'])
    _digest(value['original_record_digest'])
    _stamp(value['original_observed_at'])
    if value['original_expires_at'] is not None:
        _stamp(value['original_expires_at'])
    if source_class == 'pc_observation':
        if value['original_expires_at'] is None:
            raise ValueError('retained_expiry_required')
        _digest(value['evidence_record_digest'])
        _digest(value['observation_record_digest'])
    _file_ref(value['capture_ref'])
    _digest(value['capture_sha256'])
    _binding(value['producer_binding'])
    _goal_context(value['goal_context'])
    _digest(value['authority_record_digest'])
    return copy.deepcopy(value)


def _validate_request(request):
    _mapping(request, _REQUEST_KEYS)
    if request['schema'] != REQUEST_SCHEMA or request['axis'] != AXIS:
        raise ValueError('retained_request_schema_invalid')
    if request['parent_work_ref'] is not None or request['evidence_refs'] != []:
        raise ValueError('retained_request_shape_invalid')
    _text(request['idempotency_key'])
    _text(request['work_ref'])
    _text(request['source'])
    _file_ref(request['grant_ref'])
    return validate_observation(request['observation'])


def _require_bundle(store, state, goal_context):
    from agent_coop import project_pin as pc
    request = {'project_id': goal_context['project_id'],
               'binding_digest': goal_context['binding_digest']}
    return pc._read_bundle(store, state, request)


def _require_grant(store, state, request, authority, auth_observation):
    """新 Root 授权全前像：request 去掉 grant_ref 必须等于已签 grant.request_preimage。"""
    from agent_coop import project_pin_authority as pa
    anchor = (state.get('config') or {}).get('goal_authority_ref')
    if anchor is None:
        raise ValueError('retained_origin_unconfigured')
    origin = pa._load_origin(anchor)
    grant = pa._load_grant(_file_ref(request['grant_ref']), origin['grant_directory'],
                           authority, auth_observation['authority_ref'], anchor)
    if grant['source_use_ref'] != auth_observation['source_use_ref']:
        raise ValueError('retained_grant_source_use_mismatch')
    if grant['expected_revision'] != state['revision']:
        raise ValueError('retained_grant_revision_mismatch')
    if grant['expected_config_digest'] != state['config_digest']:
        raise ValueError('retained_grant_config_mismatch')
    preimage = copy.deepcopy(request)
    preimage.pop('grant_ref', None)
    if grant['request_preimage'] != preimage:
        raise ValueError('retained_grant_preimage_mismatch')


def _retained_receipt(request):
    """LC 使用 caller key/source；grant 原件含完整前像，可重构原请求。"""
    identity = 'project-pin-retained:' + canonical_digest(request['idempotency_key'])
    return {'schema': REQUEST_SCHEMA, 'idempotency_key': request['idempotency_key'],
            'receipt_id': identity, 'work_ref': request['work_ref'], 'axis': AXIS,
            'source': request['source'], 'parent_work_ref': None,
            'evidence_refs': [copy.deepcopy(request['grant_ref'])],
            'observation': copy.deepcopy(request['observation'])}


def _classify(state, request, expected_revision):
    """复用 LC 的闭集读回与原 classifier；历史重放不重新签发授权或续期。"""
    from agent_coop import store_lifecycle as lc
    from agent_coop.store_transactions import classify_managed_write
    _, _, by_key, by_id = lc._load_rows(state)
    document = {key: request[key] for key in lc.DOCUMENT_KEYS}
    idem = by_key.get(request['idempotency_key'])
    identity = by_id.get(document['receipt_id'])
    proposed = None if identity is None else lc._proposed(identity, document)
    kind = classify_managed_write(
        idempotency_match=idem, identity_match=identity,
        request_digest=canonical_digest(request), proposed_record_digest=proposed,
        expected_revision=expected_revision, loaded_revision=state['revision'])
    if kind['outcome'] == 'proceed':
        return None
    result = lc._project(kind, idem, identity, canonical_digest(request), state)
    if result['decision'] == 'conflict':
        raise ValueError(result['code'])
    result.update(code='project_pin_retained_linked',
                  source_class=request['observation']['source_class'],
                  pin_capable=True)
    return result


def _apply(store, state, next_revision, request, goal_context, controller_check):
    from agent_coop import goal_authorization
    from agent_coop import project_pin as pc
    from agent_coop import project_pin_retained_read as retained_read
    observation = request['observation']
    authority, auth_observation, auth_row = pc._authority(state)
    if observation['authority_record_digest'] != auth_row['record_digest']:
        raise ValueError('retained_authority_stale')
    pc._check_authority(authority, auth_observation, goal_context['project_id'],
                        goal_context['binding_digest'], request.get('role_instance_id'),
                        request['work_ref'], 'observe')
    action = goal_authorization.require_action(store, state, goal_context)
    _require_bundle(store, state, goal_context)
    _require_grant(store, state, request, authority, auth_observation)
    facts = retained_read.verify_retained(store, state, observation)
    pc._controller_proof(store, state, request, goal_context, authority,
                         auth_observation, action['goal_record_digest'],
                         controller_check, 'observe')
    rows = state.setdefault('data', {}).setdefault('lifecycle_receipts', [])
    before = len(rows)
    retained = pc._append_receipt(state, next_revision, _retained_receipt(request))
    dirty = len(rows) > before
    return dirty, {
        'schema': 'store-managed-write-result/1',
        'decision': 'appended' if dirty else 'idempotent',
        'code': 'project_pin_retained_linked',
        'collection': 'lifecycle_receipts', 'source_class': facts['source_class'],
        'pin_capable': facts['pin_capable'],
        'item_digest': retained['record_digest'],
        'request_digest': canonical_digest(request),
        'store_revision': next_revision if dirty else state['revision']}


def retained_snapshot(state, work_ref, authority_row, goal_context, authority):
    """resolve_context 窄具名回退：取新 WorkRef 的受信保留关联，按原时间组快照。

    仅在无 fresh probe 行时使用；关联须由 current authority 授权、Goal 一致且
    原 PC 观察仍有效（pin_capable）。native_stop/过期/无关联均诚实拒绝。
    快照 ``recorded_at`` 取查询此刻真实 UTC 时钟；原 observations/evidence 的
    ``recorded_at``/``expires_at`` 逐值保留，过期仍按 now 拒绝、不续期。
    """
    from agent_coop import profile_launch_evidence, store_probe
    from agent_coop import project_pin as pc
    from agent_coop import project_pin_retained_read as retained_read
    rows = (state.get('data') or {}).get('lifecycle_receipts', [])
    matches = [row for row in rows if isinstance(row, dict)
               and isinstance(row.get('document'), dict)
               and row['document'].get('axis') == AXIS
               and row['document'].get('work_ref') == work_ref]
    if not matches:
        raise ValueError('project_pin_probe_unavailable')
    row = max(matches, key=lambda item: item.get('store_revision') or 0)
    observation = row['document']['observation']
    if observation.get('authority_record_digest') != authority_row['record_digest']:
        raise ValueError('project_pin_probe_authority_stale')
    if observation.get('goal_context') != goal_context:
        raise ValueError('retained_goal_context_mismatch')
    facts = retained_read.verify_retained(None, state, observation)
    if not facts.get('pin_capable'):
        raise ValueError('retained_class_not_available_for_pin')
    capabilities, observations = store_probe._load_carriers(state)
    evidence = pc._by_digest(capabilities, facts['evidence_record_digest'])
    observed = pc._by_digest(observations, facts['observation_record_digest'])
    if evidence is None or observed is None:
        raise ValueError('project_pin_probe_record_unavailable')
    now = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    snapshot = {
        'recorded_at': now, 'trigger_kind': 'probe',
        'trigger_digest': row['record_digest'],
        'observations': [copy.deepcopy(observed['document'])],
        'capability_evidence_records': [copy.deepcopy(evidence['document'])]}
    if profile_launch_evidence.snapshot_integrity_code(snapshot) is not None:
        raise ValueError('trusted_observation_set_invalid')
    return snapshot


def associate(store, request, *, expected_revision, goal_context, controller_check):
    """经原 LC 链把受信保留原件关联到新 WorkRef；失败零写、过期诚实 HOLD。"""
    observation = _validate_request(request)
    goal_context = _goal_context(goal_context)
    if (request['work_ref'] != goal_context['work_ref']
            or observation['goal_context'] != goal_context):
        raise ValueError('retained_goal_context_mismatch')
    if isinstance(expected_revision, bool) or type(expected_revision) is not int \
            or expected_revision < 0:
        raise ValueError('retained_revision_invalid')
    if not callable(controller_check):
        raise ValueError('trusted project pin controller required')

    def apply(state, next_revision):
        replay = _classify(state, _retained_receipt(request), expected_revision)
        if replay is not None:
            replay['request_digest'] = canonical_digest(request)
            return False, replay
        return _apply(store, state, next_revision, request, goal_context,
                      controller_check)

    return copy.deepcopy(store._mutate_managed(apply))
