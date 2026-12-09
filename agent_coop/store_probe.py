"""Capability evidence 与 probe observation 的请求/正文校验及追加写入。"""
import copy
from collections import namedtuple

from agent_coop.authority_guard import ConfigError
from agent_coop.global_config_evidence import validate_capability_evidence_record
from agent_coop.store import canonical_digest
from agent_coop.store_transactions import classify_managed_write
from agent_coop import store_probe_validation as validation

_NO_WRITE = frozenset(('digest_conflict', 'revision_conflict', 'identity_conflict'))

# 每种受管集合的信封/请求/身份/内容描述；扫描、摘要与分类共用，不承载状态。
_Carrier = namedtuple('_Carrier', (
    'collection', 'envelope_schema', 'request_schema', 'request_keys',
    'document_key', 'identity', 'content'))
_CAPABILITY = _Carrier(
    'capability_evidence', 'capability-evidence-store-record/1',
    'capability-evidence-request/1',
    frozenset(('schema', 'idempotency_key', 'document')),
    'document', 'evidence_id', 'record_digest')
_OBSERVATION = _Carrier(
    'availability_observations', 'availability-observation-store-record/1',
    'probe-append-request/1',
    frozenset(('schema', 'idempotency_key', 'evidence_document',
               'observation_document')),
    'observation_document', 'observation_id', 'observation_digest')

def _rows_at(data, key, create=False):
    """只读集合访问；缺席按空集合，create 时写回空数组，存在必须是 list。"""
    if create and key not in data:
        data[key] = []
    rows = data.get(key, [])
    if not isinstance(rows, list):
        raise ConfigError('type_invalid')
    return rows

def _load_rows(state, probe_partners=None, *, create=False):
    """完整性先于唯一性；成对观察的能力信封按 probe 全请求摘要复核。"""
    rows = _rows_at(state['data'], _CAPABILITY.collection, create=create)
    partners = probe_partners or {}
    for row in rows:
        validation.require_envelope(_CAPABILITY, row)
        validate_capability_evidence_record(row['document'])
        if row['record_digest'] in partners:
            if row['request_digest'] != partners[row['record_digest']]:
                raise ConfigError('digest_invalid')
        else:
            validation.require_digest(
                row['request_digest'],
                validation.stored_request(
                    _CAPABILITY, row, document=row['document']))
    if (len({row['idempotency_key'] for row in rows}) < len(rows)
            or len({row['document']['evidence_id'] for row in rows}) < len(rows)):
        raise ConfigError('duplicate_capability_evidence')
    return rows

def _load_observation_envelopes(state):
    """只读校验观察信封、peer 请求摘要与集合内身份唯一性；返回已配对能力摘要。"""
    rows = _rows_at(state['data'], _OBSERVATION.collection)
    evidence_rows = _rows_at(state['data'], _CAPABILITY.collection) if rows else []
    partners = {}
    for row in rows:
        validation.require_envelope(_OBSERVATION, row)
        document = row['document']
        if not isinstance(document, dict):
            raise ConfigError('type_invalid')
        evidence = validation.observed_evidence(evidence_rows, document, _CAPABILITY)
        validation.validate_observation(document, evidence['document'])
        validation.probe_peer(evidence, row, _OBSERVATION)
        partners[evidence['record_digest']] = evidence['request_digest']
    if (len({row['document']['observation_id'] for row in rows}) < len(rows)
            or len({row['idempotency_key'] for row in rows}) < len(rows)):
        raise ConfigError('identity_conflict')
    return rows, partners

def _load_carriers(state, *, create=False):
    """先校验观察对，再按成对摘要校验能力集合；两者都在任何分类之前。"""
    observations, partners = _load_observation_envelopes(state)
    return _load_rows(state, partners, create=create), observations

def _first(rows, predicate):
    for row in rows:
        if predicate(row):
            return row
    return None

def _field(row, name):
    """已存 envelope 的 document 字段；身份与引用匹配共用。"""
    return (row.get('document') or {}).get(name)

def _result(carrier, decision, code, item_digest, request_digest, store_revision):
    return {
        'schema': 'store-managed-write-result/1', 'decision': decision,
        'code': code, 'collection': carrier.collection,
        'item_digest': item_digest, 'request_digest': request_digest,
        'store_revision': store_revision,
    }

def _envelope(carrier, request, document, request_digest, store_revision):
    body = {
        'schema': carrier.envelope_schema,
        'idempotency_key': request['idempotency_key'],
        'request_digest': request_digest, 'store_revision': store_revision,
        'document': copy.deepcopy(document),
    }
    body['record_digest'] = canonical_digest(body)
    return body

def _outcome_result(carrier, kind, idem, identity, request_digest, state):
    """把分类结果映射成 conflict/idempotent 结果；不写 Store。"""
    outcome = kind['outcome']
    stored = idem if outcome in ('replay', 'digest_conflict') else identity
    item = None if outcome == 'revision_conflict' else stored['record_digest']
    decision = 'idempotent' if outcome in ('replay', 'content_replay') else 'conflict'
    request_locked = stored['request_digest'] if outcome == 'replay' else request_digest
    revision = state['revision'] if outcome in _NO_WRITE else stored['store_revision']
    return _result(
        carrier, decision, kind['code'], item, request_locked, revision)

def _scan(rows, carrier, request, document, request_digest, next_revision):
    """同集合内的幂等键、身份与候选信封；内容相同的既有身份复用原摘要。"""
    idem = _first(
        rows, lambda row: row.get('idempotency_key') == request['idempotency_key'])
    identity = _first(
        rows,
        lambda row: _field(row, carrier.identity) == document.get(carrier.identity))
    fresh = _envelope(carrier, request, document, request_digest, next_revision)
    proposed = fresh['record_digest']
    if (identity is not None
            and _field(identity, carrier.content) == document.get(carrier.content)):
        proposed = identity['record_digest']
    return idem, identity, fresh, proposed

def _apply(carrier, request, expected_revision, state, next_revision, gate):
    """扫描并分类，按需过门禁，再把分类映射成一次受管写入；仅 proceed 追加。"""
    document = request[carrier.document_key]
    rows, _ = _load_carriers(state, create=True)
    request_digest = canonical_digest(request)
    idem, identity, fresh, proposed = _scan(
        rows, carrier, request, document, request_digest, next_revision)
    kind = classify_managed_write(
        idempotency_match=idem, identity_match=identity,
        request_digest=request_digest, proposed_record_digest=proposed,
        expected_revision=expected_revision, loaded_revision=state['revision'])
    if gate is not None and kind['outcome'] == 'proceed':
        code = gate(document, rows, state)
        if code is not None:
            return False, _result(
                carrier, 'conflict', code, None, request_digest, state['revision'])
    outcome = kind['outcome']
    if outcome == 'proceed':
        rows.append(fresh)
        return True, _result(
            carrier, 'appended', 'appended', fresh['record_digest'],
            request_digest, fresh['store_revision'])
    return False, _outcome_result(
        carrier, kind, idem, identity, request_digest, state)

def _capability_collision(rows, request, request_digest, state, next_revision):
    """既有能力事实同键或同 evidence_id 时拒绝；probe 不覆盖、不合并。"""
    idem, identity, fresh, _ = _scan(
        rows, _CAPABILITY, request, request['evidence_document'], request_digest,
        next_revision)
    if idem is None and identity is None:
        return None, fresh
    stored = idem if idem is not None else identity
    code = 'digest_conflict' if idem is not None else 'identity_conflict'
    return _result(
        _CAPABILITY, 'conflict', code, stored['record_digest'], request_digest,
        state['revision']), fresh

def _apply_probe(request, expected_revision, state, next_revision):
    """去重先于分类；proceed 时同一事务先写 observed 证据，再写只引用它的观察。"""
    observation = request['observation_document']
    request_digest = canonical_digest(request)
    capability_rows, observation_rows = _load_carriers(state, create=True)
    unchanged = validation.unchanged_observation(observation_rows, observation)
    if unchanged is not None:
        return False, _result(
            _OBSERVATION, 'idempotent', 'idempotent_observation_unchanged',
            unchanged['document']['observation_digest'], request_digest,
            unchanged['store_revision'])
    idem, identity, fresh, proposed = _scan(
        observation_rows, _OBSERVATION, request, observation, request_digest,
        next_revision)
    kind = classify_managed_write(
        idempotency_match=idem, identity_match=identity,
        request_digest=request_digest, proposed_record_digest=proposed,
        expected_revision=expected_revision, loaded_revision=state['revision'])
    if kind['outcome'] != 'proceed':
        return False, _outcome_result(
            _OBSERVATION, kind, idem, identity, request_digest, state)
    blocked, evidence = _capability_collision(
        capability_rows, request, request_digest, state, next_revision)
    if blocked is not None:
        return False, blocked
    capability_rows.append(evidence)
    _rows_at(state['data'], _OBSERVATION.collection, create=True).append(fresh)
    return True, _result(
        _OBSERVATION, 'appended', 'appended', fresh['record_digest'],
        request_digest, next_revision)

def _observed_party(document, found, state):
    """尚无可信 observation envelope 校验，不能用正文判定独立性。"""
    del document, found, state
    raise ConfigError('type_invalid')

def _verified_gate(document, rows, state):
    """引用必须落到 declared/observed，且 scope 与证明方独立。"""
    for ref in document['referenced_evidence']:
        found = _first(
            rows, lambda row: _field(row, 'evidence_id') == ref.get('evidence_id')
            and _field(row, 'record_digest') == ref.get('record_digest'))
        if (found is None
                or _field(found, 'evidence_tier') not in ('declared', 'observed')):
            return 'baseline_reference_invalid'
        evidence = found['document']
        if evidence.get('scope') != document.get('scope'):
            return 'verification_scope_mismatch'
        code = None
        if evidence.get('evidence_tier') == 'declared':
            declarer = (evidence.get('declarer') or {}).get('declarer_id')
            if (document.get('verifier') or {}).get('verifier_id') == declarer:
                return 'verifier_not_independent'
        else:
            code = _observed_party(document, found, state)
        if code is not None:
            return code
    return None

def _append(store, request, expected_revision, tier, gate):
    """事务开启前校验公开 request；事实只经受管写入追加。"""
    validation.require_int(expected_revision)
    validation.exact_keys(
        request, _CAPABILITY.request_keys, _CAPABILITY.request_schema)
    validation.require_idempotency_key(request.get('idempotency_key'))
    document = request['document']
    validate_capability_evidence_record(document)
    if document.get('evidence_tier') != tier:
        raise ConfigError('capability_tier_invalid')

    def apply(state, next_revision):
        return _apply(
            _CAPABILITY, request, expected_revision, state, next_revision, gate)

    return store._mutate_managed(apply)

def _validate_probe_request(request, expected_revision):
    """保留原模块符号；纯形状校验委托 validation 模块。"""
    return validation.validate_probe_request(
        request, expected_revision, _OBSERVATION)

def append_declared_capability_evidence(store, request, *, expected_revision):
    """追加一条 declared 能力事实；冲突与重放不写。"""
    return _append(store, request, expected_revision, 'declared', None)

def append_verified_capability_evidence(store, request, *, expected_revision):
    """追加一条 verified 能力事实；引用与独立性失败不写。"""
    return _append(store, request, expected_revision, 'verified', _verified_gate)

def append_probe_observation(store, request, *, expected_revision):
    """追加 observed 证据与只引用它的观察；去重、重放与冲突不写。"""
    _validate_probe_request(request, expected_revision)

    def apply(state, next_revision):
        return _apply_probe(request, expected_revision, state, next_revision)

    return store._mutate_managed(apply)

def read_capability_evidence(state):
    """唯一公共只读：委托 _load_carriers(create=False)，返回脱离 state 的能力行。"""
    rows, _observations = _load_carriers(state, create=False)
    return copy.deepcopy(rows)
