"""Capability/probe 信封与观察正文的纯形状校验；不读写 Store。"""
import re

from agent_coop.authority_guard import ConfigError
from agent_coop.global_config_evidence import validate_capability_evidence_record
from agent_coop.store import canonical_digest

_ENVELOPE_KEYS = frozenset((
    'schema', 'record_digest', 'idempotency_key', 'request_digest',
    'store_revision', 'document',
))
_OBSERVATION_SCHEMA = 'availability-observation/1'
_OBSERVATION_KEYS = frozenset((
    'schema', 'observation_id', 'probe_digest',
    'observed_subject_identity_digest', 'capability_evidence_refs',
    'availability', 'quota', 'resources', 'handshake', 'session_independence',
    'recorded_at', 'expires_at', 'trust', 'failure_reason',
    'observation_digest'))
_OBSERVATION_PREIMAGE_KEYS = (
    'probe_digest', 'observed_subject_identity_digest',
    'capability_evidence_refs', 'availability', 'quota', 'resources',
    'handshake', 'session_independence', 'expires_at', 'trust',
    'failure_reason')
_REF_KEYS = frozenset(('evidence_id', 'record_digest'))
_QUOTA_KEYS = frozenset(('remaining', 'unit', 'exhausted'))
_RESOURCE_KEYS = frozenset(('policy_id', 'satisfied', 'reason'))
_HANDSHAKE_KEYS = frozenset(('status', 'evidence_digest'))
_SESSION_KEYS = frozenset(('actor_id', 'session_id', 'conflict'))
_OWNER_FIELDS = frozenset((
    'declared_capabilities', 'observed_capabilities',
    'verified_capabilities', 'evidence_tier', 'capability_kind'))
_AVAILABILITY = frozenset(('available', 'unavailable', 'unknown'))
_HANDSHAKE_STATUS = frozenset(('passed', 'failed', 'not-run'))
_TRUST = frozenset(('store-admitted',))
_UTC_SECONDS = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z')

def require_idempotency_key(value):
    if not isinstance(value, str) or value == '':
        raise ConfigError('type_invalid')

def exact_keys(value, required, schema=None):
    """dict 键集精确匹配；缺失与多余分别报告，给出 schema 时再核对值。"""
    if not isinstance(value, dict):
        raise ConfigError('type_invalid')
    keys = set(value)
    if required - keys:
        raise ConfigError('missing_field')
    if keys - required:
        raise ConfigError('unknown_field')
    if schema is not None and value.get('schema') != schema:
        raise ConfigError('schema_unknown')

def require_digest(actual, payload):
    if actual != canonical_digest(payload):
        raise ConfigError('digest_invalid')

def text(value):
    if not isinstance(value, str):
        raise ConfigError('type_invalid')

def require_choice(value, allowed):
    """枚举词表外 fail closed，沿用类型边界。"""
    if not isinstance(value, str) or value not in allowed:
        raise ConfigError('type_invalid')

def require_int(value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError('type_invalid')

def require_bool(value):
    if type(value) is not bool:
        raise ConfigError('type_invalid')

def utc_seconds(value):
    """recorded_at/expires_at 只接受 UTC 秒级时间戳。"""
    if not isinstance(value, str) or _UTC_SECONDS.fullmatch(value) is None:
        raise ConfigError('type_invalid')

def observation_digest(document):
    """11 字段预映像；refs 按 evidence_id 排序，排除身份与记录时间。"""
    preimage = {key: document[key] for key in _OBSERVATION_PREIMAGE_KEYS}
    preimage['capability_evidence_refs'] = sorted(
        document['capability_evidence_refs'],
        key=lambda ref: ref['evidence_id'])
    return canonical_digest(preimage)

def _part(document, key, required, fields):
    """一个嵌套对象的 exact keys 与其字段类型检查。"""
    value = document.get(key)
    exact_keys(value, required)
    for name, check in fields:
        check(value.get(name))

def _quota_part(document):
    """quota 三键：remaining/exhausted 可 None 表 unknown，unit 随 known 走 text。"""
    value = document.get('quota')
    exact_keys(value, _QUOTA_KEYS)
    remaining = value.get('remaining')
    if remaining is not None:
        require_int(remaining)
    exhausted = value.get('exhausted')
    if exhausted is not None:
        require_bool(exhausted)
    unit = value.get('unit')
    if remaining is None and exhausted is None:
        if unit is not None:
            raise ConfigError('type_invalid')
    else:
        text(unit)

def _observation_parts(document):
    """refs 与四个嵌套对象的 exact keys 与字段类型。"""
    refs = document.get('capability_evidence_refs')
    if not isinstance(refs, list):
        raise ConfigError('type_invalid')
    for ref in refs:
        exact_keys(ref, _REF_KEYS)
        text(ref.get('evidence_id'))
        text(ref.get('record_digest'))
    _quota_part(document)
    _part(document, 'resources', _RESOURCE_KEYS, (
        ('policy_id', text), ('satisfied', require_bool), ('reason', text)))
    _part(document, 'handshake', _HANDSHAKE_KEYS, (
        ('status', lambda value: require_choice(value, _HANDSHAKE_STATUS)),
        ('evidence_digest', text)))
    _part(document, 'session_independence', _SESSION_KEYS, (
        ('actor_id', text), ('session_id', text), ('conflict', require_bool)))

def validate_observation(document, evidence):
    """观察只是信封；owner 字段冲突先于一般未知字段，随后校验正文与绑定。"""
    if isinstance(document, dict) and _OWNER_FIELDS.intersection(document):
        raise ConfigError('capability_evidence_owner_conflict')
    exact_keys(document, _OBSERVATION_KEYS, _OBSERVATION_SCHEMA)
    text(document.get('observation_id'))
    utc_seconds(document.get('recorded_at'))
    utc_seconds(document.get('expires_at'))
    require_choice(document.get('availability'), _AVAILABILITY)
    require_choice(document.get('trust'), _TRUST)
    if document.get('failure_reason') is not None:
        text(document['failure_reason'])
    _observation_parts(document)
    if document.get('observation_digest') != observation_digest(document):
        raise ConfigError('digest_invalid')
    expected_ref = {
        'evidence_id': evidence['evidence_id'],
        'record_digest': evidence['record_digest'],
    }
    if document.get('probe_digest') != evidence.get('probe_digest'):
        raise ConfigError('capability_evidence_digest_mismatch')
    if document.get('observed_subject_identity_digest') != evidence.get(
            'observed_subject_identity_digest'):
        raise ConfigError('capability_evidence_digest_mismatch')
    if document.get('capability_evidence_refs') != [expected_ref]:
        raise ConfigError('capability_evidence_digest_mismatch')

def validate_probe_request(request, expected_revision, carrier):
    """probe 请求的纯形状、观察摘要与证据绑定；不读写 Store。"""
    require_int(expected_revision)
    exact_keys(request, carrier.request_keys, carrier.request_schema)
    require_idempotency_key(request.get('idempotency_key'))
    evidence = request['evidence_document']
    validate_capability_evidence_record(evidence)
    if evidence.get('evidence_tier') != 'observed':
        raise ConfigError('probe_tier_invalid')
    validate_observation(request['observation_document'], evidence)

def require_envelope(carrier, row):
    """信封 exact keys、身份与 revision 类型，以及排除自身后的摘要。"""
    exact_keys(row, _ENVELOPE_KEYS, carrier.envelope_schema)
    require_idempotency_key(row.get('idempotency_key'))
    require_int(row.get('store_revision'))
    body = {key: value for key, value in row.items() if key != 'record_digest'}
    require_digest(row['record_digest'], body)

def stored_request(carrier, row, **documents):
    """由已存信封重建原始 request，供摘要复算。"""
    return dict({'schema': carrier.request_schema,
                 'idempotency_key': row['idempotency_key']}, **documents)

def observed_evidence(rows, document, carrier):
    """按 refs 定位已加载的 observed 信封；裸正文或摘要不符即非 provenance。"""
    refs = document.get('capability_evidence_refs')
    if not isinstance(refs, list) or len(refs) != 1 or not isinstance(refs[0], dict):
        raise ConfigError('capability_evidence_digest_mismatch')
    wanted = (refs[0].get('evidence_id'), refs[0].get('record_digest'))
    for row in rows:
        evidence = row.get('document') if isinstance(row, dict) else None
        if (not isinstance(evidence, dict) or set(row) != _ENVELOPE_KEYS
                or row.get('schema') != carrier.envelope_schema):
            continue
        if ((evidence.get('evidence_id'), evidence.get('record_digest')) == wanted
                and evidence.get('evidence_tier') == 'observed'):
            require_envelope(carrier, row)
            validate_capability_evidence_record(evidence)
            return row
    raise ConfigError('capability_evidence_digest_mismatch')

def probe_peer(evidence, observation, carrier):
    """同一 probe 请求的两信封同键，并共同复算全请求摘要。"""
    if observation['idempotency_key'] != evidence['idempotency_key']:
        raise ConfigError('capability_evidence_digest_mismatch')
    request = stored_request(
        carrier, evidence, evidence_document=evidence['document'],
        observation_document=observation['document'])
    require_digest(evidence['request_digest'], request)
    require_digest(observation['request_digest'], request)

def unchanged_observation(rows, incoming):
    """已有未过期内容寻址观察时返回该信封；只比较已校验的 UTC 秒级字符串。"""
    wanted = (incoming['observed_subject_identity_digest'],
              incoming['observation_digest'])
    for row in rows:
        document = row['document']
        if ((document['observed_subject_identity_digest'],
             document['observation_digest']) == wanted
                and document['expires_at'] > incoming['recorded_at']):
            return row
    return None
