"""PC 保留原件只读核验：仅 pc_observation 一类原件的合同边界。

只读原 Store 的 LC/carrier 与原 capture/seal 字节；不重建 Popen/ActualCapture、
不改旧票、不续期。pc_observation 可产出可用性快照（pin_capable=True）；
native_stop/owned_json/其它类（含裸 owned JSON、None-store 调用）均显式
unsupported。状态：候选实现；本作者未执行测试或真实进程。
"""
import copy
import hashlib
import re
from datetime import datetime, timezone

from agent_coop.project_pin import _by_digest, _file_ref, _loads

AXIS = 'project_pin_retained'
PROBE_AXIS = 'project_pin_probe'
SOURCE_CLASSES = frozenset({'pc_observation'})
_STAMP = '%Y-%m-%dT%H:%M:%SZ'
_STAMP_RE = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z')

__all__ = ['AXIS', 'PROBE_AXIS', 'SOURCE_CLASSES', 'verify_retained',
           'verify_pc_observation']


def _stamp(value):
    if not isinstance(value, str) or _STAMP_RE.fullmatch(value) is None:
        raise ValueError('retained_timestamp_invalid')
    return value


def _require_unexpired(recorded_at, expires_at, now):
    """原时间诚实：记录不晚于现在，过期即 HOLD，绝不拿 now 续期。"""
    _stamp(recorded_at)
    _stamp(expires_at)
    if recorded_at > now:
        raise ValueError('retained_observed_clock_reversed')
    if not (expires_at > now):
        raise ValueError('retained_observation_expired')


def _verify_capture(value):
    """核原 seal 字节、stdout 摘要与 work_ref；owned JSON 无此 seal 必失败。"""
    from agent_coop import runtime
    from agent_coop.resource_policy import read_ref
    ref = _file_ref(value['capture_ref'])
    data = read_ref(ref)
    if hashlib.sha256(data).hexdigest() != ref['sha256']:
        raise ValueError('retained_capture_bytes_unproven')
    seal = _loads(data)
    if (not isinstance(seal, dict) or seal.get('schema') != runtime.SEAL_SCHEMA
            or seal.get('stdout_sha256') != value['capture_sha256']
            or seal.get('work_ref') != value['original_work_ref']):
        raise ValueError('retained_seal_unproven')
    return seal


def _probe_row_by_digest(state, digest):
    rows = (state.get('data') or {}).get('lifecycle_receipts', [])
    matches = [row for row in rows if isinstance(row, dict)
               and isinstance(row.get('document'), dict)
               and row['document'].get('axis') == PROBE_AXIS
               and row.get('record_digest') == digest]
    if len(matches) != 1:
        raise ValueError('retained_original_probe_unproven')
    return matches[0]


def _verify_historical_authority(state, probe):
    """核原 producer_binding 由旧 PC authority 当时受准；不比当前 producer。"""
    from agent_coop import project_pin_authority as pa
    from agent_coop import store_lifecycle as lc
    from agent_coop.store import canonical_digest
    config = state.get('config') or {}
    anchor = config.get('goal_authority_ref')
    if anchor is None:
        raise ValueError('retained_origin_unconfigured')
    matches = [row for row in pa._rows(state)
               if row.get('record_digest') == probe['authority_record_digest']]
    if len(matches) != 1:
        raise ValueError('retained_historical_authority_unproven')
    old_row = matches[0]
    old_obs = old_row['document']['observation']
    if old_obs.get('operation') != 'adopt':
        raise ValueError('retained_historical_authority_not_adopt')
    old_authority, context = old_obs['authority'], probe['goal_context']
    if old_authority.get('producer_binding') != probe['producer_binding']:
        raise ValueError('retained_historical_producer_drift')
    if old_authority.get('binding_digest') != context['binding_digest']:
        raise ValueError('retained_historical_binding_drift')
    if old_authority.get('project_id') != context['project_id']:
        raise ValueError('retained_historical_project_drift')
    if context['work_ref'] not in (old_authority.get('work_refs') or ()):
        raise ValueError('retained_historical_work_ref_drift')
    old_context = old_obs.get('goal_context') or {}
    if any(context.get(key) != old_context.get(key)
           for key in ('goal_id', 'project_id', 'binding_digest', 'action')):
        raise ValueError('retained_historical_goal_context_drift')
    directory = pa._load_origin(anchor)['grant_directory']
    authority_ref = old_obs['authority_ref']
    if not pa._same_ref(old_obs['origin_authority_ref'], anchor):
        raise ValueError('retained_historical_origin_drift')
    if pa._load_json(old_obs['authority_ref']) != old_authority:
        raise ValueError('retained_historical_authority_ref_drift')
    grant = pa._load_grant(old_obs['grant_ref'], directory, old_authority,
                           authority_ref, anchor)
    if not pa._same_ref(grant['source_use_ref'], old_obs['source_use_ref']):
        raise ValueError('retained_historical_source_use_ref_drift')
    request = copy.deepcopy(grant['request_preimage'])
    inner = request.get('observation')
    if not isinstance(inner, dict):
        raise ValueError('retained_historical_grant_preimage_drift')
    inner['grant_ref'] = old_obs['grant_ref']
    if canonical_digest(request) != old_row['request_digest']:
        raise ValueError('retained_historical_grant_request_drift')
    if request.get('idempotency_key') != old_row.get('idempotency_key'):
        raise ValueError('retained_historical_grant_idempotency_drift')
    for key in lc.DOCUMENT_KEYS:
        if request.get(key) != old_row['document'].get(key):
            raise ValueError('retained_historical_grant_document_drift')
    source_use = pa._load_source_use(old_obs['source_use_ref'], directory,
                                     old_authority, authority_ref, anchor)
    producer_ref = {'path': probe['producer_binding']['path'],
                    'sha256': probe['producer_binding']['sha256']}
    if not any(pa._same_ref(item, producer_ref)
               for item in source_use['source_refs']):
        raise ValueError('retained_historical_producer_source_unproven')


def verify_pc_observation(store, state, value):
    """核既有原 PC 观察：仍有效方可 pin_capable；证据/捕获/时间均取原值。"""
    from agent_coop import store_probe
    del store
    row = _probe_row_by_digest(state, value['original_record_digest'])
    document = row['document']
    if document.get('work_ref') != value['original_work_ref']:
        raise ValueError('retained_original_work_ref_mismatch')
    probe = document['observation']
    for key in ('evidence_record_digest', 'observation_record_digest'):
        if probe.get(key) != value[key]:
            raise ValueError('retained_carrier_digest_mismatch')
    if probe.get('capture_ref') != value['capture_ref']:
        raise ValueError('retained_capture_ref_mismatch')
    if probe.get('producer_binding') != value['producer_binding']:
        raise ValueError('retained_producer_mismatch')
    _verify_historical_authority(state, probe)
    capabilities, observations = store_probe._load_carriers(state)
    evidence = _by_digest(capabilities, value['evidence_record_digest'])
    observed = _by_digest(observations, value['observation_record_digest'])
    if evidence is None or observed is None:
        raise ValueError('retained_carrier_unproven')
    if (evidence['request_digest'] != probe['probe_request_digest']
            or observed['request_digest'] != probe['probe_request_digest']):
        raise ValueError('retained_carrier_provenance_mismatch')
    observed_document = observed['document']
    if observed_document.get('recorded_at') != value['original_observed_at']:
        raise ValueError('retained_observed_time_mismatch')
    if observed_document.get('expires_at') != value['original_expires_at']:
        raise ValueError('retained_expiry_mismatch')
    if observed_document.get('probe_digest') != value['capture_sha256']:
        raise ValueError('retained_capture_hash_mismatch')
    _verify_capture(value)
    now = datetime.now(timezone.utc).strftime(_STAMP)
    _require_unexpired(value['original_observed_at'],
                       value['original_expires_at'], now)
    return {'source_class': 'pc_observation', 'pin_capable': True,
            'original_work_ref': value['original_work_ref'],
            'probe_request_digest': probe['probe_request_digest'],
            'evidence_record_digest': value['evidence_record_digest'],
            'observation_record_digest': value['observation_record_digest'],
            'capture_ref': copy.deepcopy(value['capture_ref']),
            'producer_binding': copy.deepcopy(value['producer_binding']),
            'observed_at': value['original_observed_at'],
            'expires_at': value['original_expires_at']}


def verify_retained(store, state, value):
    """按 source_class 分派；仅 pc_observation，其它类（含 native_stop/owned JSON）显式 unsupported。"""
    source_class = value.get('source_class') if isinstance(value, dict) else None
    if source_class == 'pc_observation':
        return verify_pc_observation(store, state, value)
    raise ValueError('retained_source_class_unsupported')
