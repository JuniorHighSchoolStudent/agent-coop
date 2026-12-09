"""不可变发布文档准备：release-prepare 请求校验、密封记录与 registry 分类。

record 三层摘要与 classify 复用 store_documents 的纯 helper；不打开事务。
"""

import copy

from agent_coop.authority_guard import ConfigError
from agent_coop.global_config import validate_document
from agent_coop.store import canonical_digest
from agent_coop.store_documents import (
    PREPARE_ARRAY_NAMES, PREPARE_OBJECT_KINDS, PREPARE_RECORD_KEYS,
    PREPARE_RECORD_SCHEMA, PREPARE_REGISTRY_KEYS, PREPARE_REGISTRY_SCHEMA,
    PREPARE_REQUEST_KEYS, PREPARE_REQUEST_SCHEMA, _SEALED_KIND, _classify_pair,
    _exact_mapping, _load_records, _managed_result, _reject_prepare_duplicates,
    _require_revision_int, _select_unique, require_prepare_idempotency_key)


def validate_prepare_request(request):
    """release-prepare-request/1 的精确四键。不打开事务，不校验文档正文。"""
    _exact_mapping(request, PREPARE_REQUEST_KEYS)
    if request['schema'] != PREPARE_REQUEST_SCHEMA:
        raise ConfigError('schema_unknown')
    require_prepare_idempotency_key(request['idempotency_key'])
    kind = request['object_kind']
    if kind not in PREPARE_OBJECT_KINDS:
        if not isinstance(kind, str):
            raise ConfigError('type_invalid')
        raise ConfigError('object_kind_unknown')
    if not isinstance(request['document'], dict):
        raise ConfigError('type_invalid')


def _sealed_document_digest(object_kind, document):
    """_SEALED_KIND 是 (schema, digest code)。覆盖拒绝先于 schema。"""
    try:
        validate_document(document)
    except ConfigError as error:
        if error.code == 'override_forbidden':
            raise
        if document.get('schema') != _SEALED_KIND[object_kind][0]:
            raise ConfigError('schema_unknown')
        if error.code != 'digest_invalid':
            raise
        raise ConfigError(_SEALED_KIND[object_kind][1])
    if document.get('schema') != _SEALED_KIND[object_kind][0]:
        raise ConfigError('schema_unknown')
    return document['digest']


def prepare_document_metadata(object_kind, document):
    """返回数组名、稳定 collection、document_digest 与 release_revision。"""
    if object_kind not in PREPARE_OBJECT_KINDS:
        raise ConfigError('object_kind_unknown')
    if not isinstance(document, dict):
        raise ConfigError('type_invalid')
    if object_kind == 'global-config-revision':
        validate_document(document)
        digest = canonical_digest(document)
        revision = document['config_revision']
    else:
        digest = _sealed_document_digest(object_kind, document)
        revision = document['revision']
    return {
        'array_name': PREPARE_ARRAY_NAMES[object_kind],
        'collection': 'immutable_documents.' + PREPARE_ARRAY_NAMES[object_kind],
        'document_digest': digest,
        'release_revision': revision,
    }


def _validate_immutable_record(record, array_name):
    """已存记录重算三层摘要，且 object_kind 必须属于所在数组。"""
    _exact_mapping(record, PREPARE_RECORD_KEYS)
    if record['schema'] != PREPARE_RECORD_SCHEMA:
        raise ConfigError('schema_unknown')
    kind = record['object_kind']
    if kind not in PREPARE_OBJECT_KINDS or PREPARE_ARRAY_NAMES[kind] != array_name:
        raise ConfigError('object_kind_unknown')
    require_prepare_idempotency_key(record['idempotency_key'])
    _require_revision_int(record['store_revision'])
    meta = prepare_document_metadata(kind, record['document'])
    if record['document_digest'] != meta['document_digest']:
        raise ConfigError('digest_invalid')
    request = {
        'schema': PREPARE_REQUEST_SCHEMA,
        'idempotency_key': record['idempotency_key'],
        'object_kind': kind,
        'document': record['document'],
    }
    if record['request_digest'] != canonical_digest(request):
        raise ConfigError('digest_invalid')
    body = {key: value for key, value in record.items() if key != 'record_digest'}
    if record['record_digest'] != canonical_digest(body):
        raise ConfigError('digest_invalid')


def load_immutable_registry(data):
    """父键缺席返回 None。存在则校验三个数组，不写回默认对象。"""
    if not isinstance(data, dict):
        raise ConfigError('type_invalid')
    if 'immutable_documents' not in data:
        return None
    registry = data['immutable_documents']
    _exact_mapping(registry, PREPARE_REGISTRY_KEYS)
    if registry['schema'] != PREPARE_REGISTRY_SCHEMA:
        raise ConfigError('unknown_field')
    for name in PREPARE_ARRAY_NAMES.values():
        rows = registry[name]
        if not isinstance(rows, list):
            raise ConfigError('type_invalid')
        for record in rows:
            _validate_immutable_record(record, name)
        _reject_prepare_duplicates(rows)
    return registry


def empty_immutable_arrays():
    """缺席注册表的内存空视图。返回值未挂到 Store，调用方不得写回。"""
    return {name: [] for name in PREPARE_ARRAY_NAMES.values()}


def build_immutable_record(document, *, object_kind, idempotency_key,
                           request_digest, store_revision):
    """密封记录。调用方先完整校验 request，再传入重算后的 request_digest。"""
    _require_revision_int(store_revision)
    require_prepare_idempotency_key(idempotency_key)
    if not isinstance(request_digest, str) or not request_digest:
        raise ConfigError('type_invalid')
    meta = prepare_document_metadata(object_kind, document)
    body = {
        'schema': PREPARE_RECORD_SCHEMA,
        'object_kind': object_kind,
        'document_digest': meta['document_digest'],
        'idempotency_key': idempotency_key,
        'request_digest': request_digest,
        'store_revision': store_revision,
        'document': copy.deepcopy(document),
    }
    body['record_digest'] = canonical_digest(body)
    return body


def match_immutable_records(records, idempotency_key, object_kind, document_digest):
    """身份只按 (object_kind, document_digest)。重复即失败，不另造身份。"""
    rows = [] if records is None else records
    matched = _select_unique(
        rows, lambda row: row['idempotency_key'] == idempotency_key)
    identity = _select_unique(rows, lambda row: (
        row['object_kind'] == object_kind
        and row['document_digest'] == document_digest))
    return matched, identity


def classify_prepare_write(state, records, *, idempotency_key, object_kind,
                           document_digest, request_digest, expected_revision):
    """同键视图用信封 record_digest；身份视图用 document_digest。不改 state。"""
    matched, identity = match_immutable_records(
        records, idempotency_key, object_kind, document_digest)
    classification = _classify_pair(
        state, matched, identity, request_digest=request_digest,
        proposed_digest=document_digest, identity_field='document_digest',
        expected_revision=expected_revision)
    return {
        'matched': matched,
        'identity': identity,
        'classification': classification,
    }


def _evidence_by_id(rows, evidence_id):
    """按 document.evidence_id 唯一命中；多条即 identity_conflict。"""
    return _select_unique(
        rows or (),
        lambda row, wanted=evidence_id: row['document'].get('evidence_id') == wanted)


def _validate_baseline_provenance(document, state):
    """全部基线引用共用一次 store_probe 完整载体加载；缺席数组不初始化。"""
    from agent_coop import store_probe
    profiles = document.get('agent_capability_profiles') or []
    rows = ([] if 'capability_evidence' not in state['data']
            else store_probe.read_capability_evidence(state))
    for profile in profiles:
        for ref in profile['baseline_evidence_refs']:
            row = _evidence_by_id(rows, ref['evidence_id'])
            if row is None:
                raise ConfigError('admission_provenance_invalid')
            if row['document'].get('record_digest') != ref['record_digest']:
                raise ConfigError('capability_evidence_digest_mismatch')
            tier = row['document'].get('evidence_tier')
            if tier == 'observed':
                raise ConfigError('baseline_live_evidence_forbidden')
            if tier not in ('declared', 'verified'):
                raise ConfigError('capability_tier_invalid')


def _validate_acceptance_provenance(document, state):
    """acceptance_refs 只认已存 acceptance；对象引用兼容，字符串 ID 核项目/摘要/载荷。"""
    refs = document.get('acceptance_refs')
    if refs is None or refs == []:
        raise ConfigError('assignment_not_accepted')
    records = _load_records(state.get('data'))
    string_ids = [ref for ref in refs if isinstance(ref, str)]
    if not all(string_ids) or len(string_ids) != len(set(string_ids)):
        raise ConfigError('admission_provenance_invalid')
    digest = document.get('digest')
    for ref in refs:
        if isinstance(ref, str):
            found = _evidence_by_id(records, ref)
            evidence = (found or {}).get('document', {})
            if (evidence.get('project_id') != document.get('project_id')
                    or evidence.get('assignment_digest') != digest
                    or evidence.get('binding_payload') != digest):
                raise ConfigError('admission_provenance_invalid')
            continue
        _exact_mapping(ref, {'evidence_id', 'evidence_digest'})
        found = _evidence_by_id(records, ref['evidence_id'])
        if found is None or found['evidence_digest'] != ref['evidence_digest']:
            raise ConfigError('admission_provenance_invalid')


def _append_prepare_prepared(state, next_revision, request, meta, digest,
                             registry, events):
    """provenance 闭合后追加一条记录与一条 prepared 事件；不推进指针。"""
    from agent_coop.store_activation import build_prepared_release_event
    kind, key = request['object_kind'], request['idempotency_key']
    if kind == 'global-config-revision':
        _validate_baseline_provenance(request['document'], state)
    elif kind == 'assignment-revision':
        _validate_acceptance_provenance(request['document'], state)
    record = build_immutable_record(
        request['document'], object_kind=kind, idempotency_key=key,
        request_digest=digest, store_revision=next_revision)
    event = build_prepared_release_event(
        object_kind=kind, document_digest=meta['document_digest'],
        release_revision=meta['release_revision'], idempotency_key=key,
        request_digest=digest, store_revision=next_revision)
    if registry is None:
        registry = {'schema': PREPARE_REGISTRY_SCHEMA, **empty_immutable_arrays()}
        state['data']['immutable_documents'] = registry
    registry[meta['array_name']].append(record)
    if events is None:
        state['data']['release_events'] = events = []
    events.append(event)
    return record


def apply_prepare_release(state, next_revision, request, *, expected_revision):
    """_mutate_managed 回调：完整校验后分类，仅 proceed 追加记录与 prepared 事件。"""
    from agent_coop.store_activation import load_release_events
    validate_prepare_request(request)
    _require_revision_int(expected_revision)
    request = copy.deepcopy(request)
    kind = request['object_kind']
    meta = prepare_document_metadata(kind, request['document'])
    digest = canonical_digest(request)
    registry = load_immutable_registry(state.get('data'))
    events = load_release_events(state.get('data'))
    records = None if registry is None else registry[meta['array_name']]
    matched = classify_prepare_write(
        state, records, idempotency_key=request['idempotency_key'],
        object_kind=kind, document_digest=meta['document_digest'],
        request_digest=digest, expected_revision=expected_revision)
    classification = matched['classification']
    if classification['outcome'] != 'proceed':
        return False, _managed_result(
            classification, matched['matched'], matched['identity'],
            digest, state['revision'], next_revision, meta['document_digest'],
            collection=meta['collection'], item_field='record_digest')
    record = _append_prepare_prepared(
        state, next_revision, request, meta, digest, registry, events)
    return True, _managed_result(
        classification, matched['matched'], matched['identity'],
        digest, state['revision'], next_revision, record['record_digest'],
        collection=meta['collection'], item_field='record_digest')
