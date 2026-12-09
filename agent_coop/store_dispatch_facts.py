"""手工派发事实：形状校验、受管写入分类与 append-only 信封。

权威在本模块。Store 只保留薄门面。不复制 canonical digest，也不复制幂等/CAS 分类。
"""

import copy

from agent_coop.authority_guard import ConfigError
from agent_coop.store import canonical_digest
from agent_coop.store_transactions import classify_managed_write

REQUEST_SCHEMA = 'manual-dispatch-request/1'
DOCUMENT_SCHEMA = 'manual-dispatch-record/1'
ENVELOPE_SCHEMA = 'manual-dispatch-store-record/1'
RESULT_SCHEMA = 'store-managed-write-result/1'
COLLECTION = 'manual_dispatch_records'

REQUEST_KEYS = frozenset({'schema', 'idempotency_key', 'document'})
DOCUMENT_KEYS = frozenset({
    'schema', 'record_id', 'record_digest', 'project_id', 'role_instance_id',
    'subject_kind', 'work_ref_or_package_id', 'actor_id', 'reason',
    'recorded_at', 'proves_automated_claim', 'proves_automated_lease',
    'evidence_category',
})
ENVELOPE_KEYS = frozenset({
    'schema', 'record_digest', 'idempotency_key', 'request_digest',
    'store_revision', 'document',
})
_TEXT_FIELDS = (
    'record_id', 'record_digest', 'project_id', 'role_instance_id',
    'subject_kind', 'work_ref_or_package_id', 'actor_id', 'reason',
    'recorded_at',
)


def manual_dispatch_record_digest(document):
    """复制 document 并排除 record_digest，再调用唯一 canonical_digest。"""
    body = copy.deepcopy(document)
    body.pop('record_digest', None)
    return canonical_digest(body)


def _require_mapping(value, keys):
    if not isinstance(value, dict):
        raise ConfigError('type_invalid')
    if any(key not in value for key in keys):
        raise ConfigError('missing_field')
    if any(key not in keys for key in value):
        raise ConfigError('unknown_field')


def _require_text(value):
    if not isinstance(value, str) or not value:
        raise ConfigError('type_invalid')


def _require_revision(value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError('type_invalid')


def _validate_document(document):
    _require_mapping(document, DOCUMENT_KEYS)
    if document['schema'] != DOCUMENT_SCHEMA:
        raise ConfigError('schema_unknown')
    for key in _TEXT_FIELDS:
        _require_text(document[key])
    claim = document['proves_automated_claim']
    lease = document['proves_automated_lease']
    if claim is not False or lease is not False:
        raise ConfigError('manual_dispatch_proves_automation_forbidden')
    if document['evidence_category'] != 'manual_bootstrap':
        raise ConfigError('manual_dispatch_evidence_category_invalid')
    if document['record_digest'] != manual_dispatch_record_digest(document):
        raise ConfigError('digest_invalid')


def _validate_request(request, expected_revision):
    _require_revision(expected_revision)
    _require_mapping(request, REQUEST_KEYS)
    if request['schema'] != REQUEST_SCHEMA:
        raise ConfigError('schema_unknown')
    _require_text(request['idempotency_key'])
    _validate_document(request['document'])


def _result(decision, code, item_digest, request_digest, store_revision):
    return {
        'schema': RESULT_SCHEMA,
        'decision': decision,
        'code': code,
        'collection': COLLECTION,
        'item_digest': item_digest,
        'request_digest': request_digest,
        'store_revision': store_revision,
    }


def _carrier_ok(item):
    if not isinstance(item, dict) or set(item) != ENVELOPE_KEYS:
        return False
    if item['schema'] != ENVELOPE_SCHEMA:
        return False
    document = item['document']
    if not isinstance(document, dict) or set(document) != DOCUMENT_KEYS:
        return False
    if document['schema'] != DOCUMENT_SCHEMA:
        return False
    if not isinstance(document.get('record_id'), str) or not document['record_id']:
        return False
    for key in ('record_digest', 'idempotency_key', 'request_digest'):
        value = item.get(key)
        if not isinstance(value, str) or not value:
            return False
    revision = item['store_revision']
    if isinstance(revision, bool) or not isinstance(revision, int):
        return False
    return _stored_digests_ok(item)


def _stored_digests_ok(item):
    """分类前核对既有 document、信封摘要与重建的 request 摘要。"""
    try:
        _validate_document(item['document'])
    except ConfigError:
        return False
    if item['record_digest'] != manual_dispatch_record_digest(item):
        return False
    request = {
        'schema': REQUEST_SCHEMA,
        'idempotency_key': item['idempotency_key'],
        'document': item['document'],
    }
    return item['request_digest'] == canonical_digest(request)


def _collection(state):
    data = state.get('data')
    if not isinstance(data, dict) or COLLECTION not in data:
        if not isinstance(data, dict):
            raise ConfigError('manual_dispatch_carrier_invalid')
        return data, None
    records = data[COLLECTION]
    if not isinstance(records, list):
        raise ConfigError('manual_dispatch_carrier_invalid')
    return data, records


def _matches(records, idempotency_key, record_id):
    by_key = None
    by_id = None
    for item in records:
        if not _carrier_ok(item):
            raise ConfigError('manual_dispatch_carrier_invalid')
        if item['idempotency_key'] == idempotency_key:
            if by_key is not None:
                raise ConfigError('manual_dispatch_duplicate')
            by_key = item
        if item['document']['record_id'] == record_id:
            if by_id is not None:
                raise ConfigError('manual_dispatch_duplicate')
            by_id = item
    return by_key, by_id


def _proposed_digest(stored, document):
    """用既有信封元数据，只替换 incoming document 后重算信封摘要。"""
    body = {
        'schema': stored['schema'],
        'idempotency_key': stored['idempotency_key'],
        'request_digest': stored['request_digest'],
        'store_revision': stored['store_revision'],
        'document': document,
    }
    return canonical_digest(body)


def _project(classification, request_digest, loaded_revision):
    outcome = classification['outcome']
    code = classification['code']
    if outcome == 'revision_conflict':
        return _result(
            'conflict', code, None, request_digest, loaded_revision)
    if outcome in ('replay', 'content_replay'):
        decision = 'idempotent'
        revision = classification['stored_store_revision']
    elif outcome in ('digest_conflict', 'identity_conflict'):
        decision = 'conflict'
        revision = loaded_revision
    else:
        raise ConfigError('type_invalid')
    return _result(
        decision, code, classification['stored_record_digest'],
        request_digest, revision,
    )


def _envelope(request, document, request_digest, store_revision):
    body = {
        'schema': ENVELOPE_SCHEMA,
        'idempotency_key': request['idempotency_key'],
        'request_digest': request_digest,
        'store_revision': store_revision,
        'document': copy.deepcopy(document),
    }
    body['record_digest'] = canonical_digest(body)
    return body


def _apply_manual_dispatch(state, next_revision, request, document,
                           request_digest, expected_revision):
    data, records = _collection(state)
    by_key, by_id = _matches(
        [] if records is None else records,
        request['idempotency_key'], document['record_id'])
    proposed = None
    if by_id is not None:
        proposed = _proposed_digest(by_id, document)
    classification = classify_managed_write(
        idempotency_match=by_key,
        identity_match=by_id,
        request_digest=request_digest,
        proposed_record_digest=proposed,
        expected_revision=expected_revision,
        loaded_revision=state['revision'],
    )
    if classification['outcome'] != 'proceed':
        return False, _project(
            classification, request_digest, state['revision'])
    if records is None:
        records = []
        data[COLLECTION] = records
    envelope = _envelope(request, document, request_digest, next_revision)
    records.append(envelope)
    return True, _result(
        'appended', 'appended', envelope['record_digest'],
        request_digest, next_revision,
    )


def append_manual_dispatch_record_transaction(store, request, *,
                                              expected_revision):
    """开写前校验。dirty 只在 proceed；分类只投影为公开结果。"""
    _validate_request(request, expected_revision)
    document = request['document']
    request_digest = canonical_digest(request)

    def apply(state, next_revision):
        return _apply_manual_dispatch(
            state, next_revision, request, document,
            request_digest, expected_revision,
        )

    return copy.deepcopy(store._mutate_managed(apply))
