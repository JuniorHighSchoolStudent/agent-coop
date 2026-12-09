"""验收证据写入与不可变发布文档纯载体：共用摘要、文档校验与受管分类。

prepare helper 不打开事务、不写 Store。Store 公开方法仍只留在各自事务入口。
release 专属实现在 store_documents_release；本模块经模块级懒导出保持原符号。
"""
import copy
import re

from agent_coop.authority_guard import ConfigError
from agent_coop.global_config_revisions import validate_acceptance_evidence
from agent_coop.store import canonical_digest
from agent_coop.store_transactions import classify_managed_write

REQUEST_SCHEMA = 'acceptance-evidence-request/1'
REQUEST_KEYS = frozenset({'schema', 'idempotency_key', 'document'})
RECORD_SCHEMA = 'acceptance-evidence-store-record/1'
RECORD_KEYS = frozenset({
    'schema', 'record_digest', 'evidence_digest', 'idempotency_key',
    'request_digest', 'store_revision', 'document',
})
RESULT_SCHEMA = 'store-managed-write-result/1'
COLLECTION = 'acceptance_evidence'

PREPARE_REQUEST_SCHEMA = 'release-prepare-request/1'
PREPARE_REQUEST_KEYS = frozenset({
    'schema', 'idempotency_key', 'object_kind', 'document',
})
PREPARE_RECORD_SCHEMA = 'immutable-document-record/1'
PREPARE_RECORD_KEYS = frozenset({
    'schema', 'record_digest', 'object_kind', 'document_digest',
    'idempotency_key', 'request_digest', 'store_revision', 'document',
})
PREPARE_REGISTRY_SCHEMA = 'immutable-document-registry/1'
PREPARE_ARRAY_NAMES = {
    'global-config-revision': 'global_config_revisions',
    'project-role-spec-revision': 'project_role_spec_revisions',
    'assignment-revision': 'assignment_revisions',
}
PREPARE_OBJECT_KINDS = frozenset(PREPARE_ARRAY_NAMES)
PREPARE_REGISTRY_KEYS = frozenset({'schema', *PREPARE_ARRAY_NAMES.values()})
_PREPARE_IDEMPOTENCY = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')
_SEALED_KIND = {
    'project-role-spec-revision': ('project-role-spec-revision/1', 'role_spec_digest_mismatch'),
    'assignment-revision': ('assignment-revision/1', 'assignment_digest_mismatch'),
}


def _exact_mapping(value, required):
    """dict 键集必须与 required 相同。"""
    if not isinstance(value, dict):
        raise ConfigError('type_invalid')
    keys = set(value)
    if required - keys:
        raise ConfigError('missing_field')
    if keys - required:
        raise ConfigError('unknown_field')


def _require_revision_int(value):
    """精确 int。bool 是 int 子类，不得当作 revision。"""
    if isinstance(value, bool) or type(value) is not int:
        raise ConfigError('type_invalid')


def _require_idempotency_key(value, pattern):
    """非空字符串。pattern 给定时再套该正则；空 pattern 不收紧既有合同。"""
    if not isinstance(value, str) or not value:
        raise ConfigError('type_invalid')
    if pattern is not None and pattern.fullmatch(value) is None:
        raise ConfigError('type_invalid')


def require_prepare_idempotency_key(value):
    """幂等键字符集沿 repair22；空串与非字符串均为 type_invalid。"""
    _require_idempotency_key(value, _PREPARE_IDEMPOTENCY)


def _select_unique(records, predicate):
    """谓词命中至多一条；重复即 identity_conflict。"""
    found = [row for row in records if predicate(row)]
    if len(found) > 1:
        raise ConfigError('identity_conflict')
    return found[0] if found else None


def _classify_pair(state, matched, identity, *, request_digest,
                   proposed_digest, identity_field, expected_revision):
    """幂等键视图比信封 record_digest；身份视图比 identity_field。"""
    def view(record, field):
        if record is None:
            return None
        return {
            'request_digest': record['request_digest'],
            'record_digest': record[field],
            'store_revision': record['store_revision'],
        }
    return classify_managed_write(
        idempotency_match=view(matched, 'record_digest'),
        identity_match=view(identity, identity_field),
        request_digest=request_digest,
        proposed_record_digest=proposed_digest,
        expected_revision=expected_revision,
        loaded_revision=state['revision'])


def _managed_result(classification, matched, identity, request_digest,
                    loaded_revision, next_revision, new_digest, *,
                    collection=COLLECTION, item_field='record_digest'):
    """公开七键。proceed 用 new_digest；重放与冲突用命中记录的 item_field。"""
    outcome = classification['outcome']
    code = 'appended' if outcome == 'proceed' else classification['code']
    if outcome == 'proceed':
        decision, item = 'appended', new_digest
        digest, revision = request_digest, next_revision
    elif outcome in ('replay', 'content_replay'):
        stored = matched if outcome == 'replay' else identity
        decision, item = 'idempotent', stored[item_field]
        digest, revision = stored['request_digest'], stored['store_revision']
    else:
        stored = matched if outcome == 'digest_conflict' else (
            identity if outcome == 'identity_conflict' else None)
        decision = 'conflict'
        item = None if stored is None else stored[item_field]
        digest, revision = request_digest, loaded_revision
    return {
        'schema': RESULT_SCHEMA,
        'decision': decision,
        'code': code,
        'collection': collection,
        'item_digest': item,
        'request_digest': digest,
        'store_revision': revision,
    }


def _validate_request(request):
    """精确三键、请求 schema 与非空幂等键；不合即拒绝。"""
    _exact_mapping(request, REQUEST_KEYS)
    if request['schema'] != REQUEST_SCHEMA:
        raise ConfigError('schema_unknown')
    _require_idempotency_key(request['idempotency_key'], None)


def _validate_record(record):
    """已存记录须摘要闭合且文档有效；任一不合即 fail closed。"""
    _exact_mapping(record, RECORD_KEYS)
    if record['schema'] != RECORD_SCHEMA:
        raise ConfigError('schema_unknown')
    document = record['document']
    if (not isinstance(document, dict)
            or not isinstance(record['idempotency_key'], str)):
        raise ConfigError('type_invalid')
    body = {key: value for key, value in record.items()
            if key != 'record_digest'}
    if record['record_digest'] != canonical_digest(body):
        raise ConfigError('digest_invalid')
    if record['evidence_digest'] != canonical_digest(document):
        raise ConfigError('digest_invalid')
    validate_acceptance_evidence(document)
    if document['revoked'] or document['stale']:
        raise ConfigError('acceptance_evidence_invalid')
    request = {
        'schema': REQUEST_SCHEMA,
        'idempotency_key': record['idempotency_key'],
        'document': document,
    }
    if record['request_digest'] != canonical_digest(request):
        raise ConfigError('digest_invalid')
    _require_revision_int(record['store_revision'])


def _load_records(data):
    """返回载具 list；缺失返回 None，类型错误或既有记录损坏即拒绝。"""
    if not isinstance(data, dict):
        raise ConfigError('type_invalid')
    if 'acceptance_evidence' not in data:
        return None
    records = data['acceptance_evidence']
    if not isinstance(records, list):
        raise ConfigError('type_invalid')
    for record in records:
        _validate_record(record)
    return records


def _build_record(document, idempotency_key, request_digest, store_revision):
    record = {
        'schema': RECORD_SCHEMA,
        'evidence_digest': canonical_digest(document),
        'idempotency_key': idempotency_key,
        'request_digest': request_digest,
        'store_revision': store_revision,
        'document': document,
    }
    record['record_digest'] = canonical_digest(record)
    return record


def _reject_prepare_duplicates(records):
    """每个数组内幂等键与 (object_kind, document_digest) 都不得重复。"""
    keys = [record['idempotency_key'] for record in records]
    identities = [
        (record['object_kind'], record['document_digest']) for record in records
    ]
    if len(keys) != len(set(keys)) or len(identities) != len(set(identities)):
        raise ConfigError('identity_conflict')


def append_acceptance_evidence_transaction(store, request, *,
                                           expected_revision, existing_only=False):
    """校验后经受管事务追加一条验收证据；仅 proceed 写入并推进 revision。"""
    _validate_request(request)
    _require_revision_int(expected_revision)
    document = copy.deepcopy(request['document'])
    validate_acceptance_evidence(document)
    if document['revoked'] or document['stale']:
        raise ConfigError('acceptance_evidence_invalid')
    request_digest = canonical_digest(request)
    evidence_digest = canonical_digest(document)

    def apply(state, next_revision):
        records = _load_records(state.get('data'))
        existing = records or []
        matched = _select_unique(
            existing,
            lambda row: row['idempotency_key'] == request['idempotency_key'])
        identity = _select_unique(
            existing,
            lambda row: row['document'].get('evidence_id') == document['evidence_id'])
        classification = _classify_pair(
            state, matched, identity, request_digest=request_digest,
            proposed_digest=evidence_digest, identity_field='evidence_digest',
            expected_revision=expected_revision)
        if classification['outcome'] != 'proceed':
            return False, _managed_result(
                classification, matched, identity, request_digest,
                state['revision'], next_revision, evidence_digest)
        record = _build_record(document, request['idempotency_key'],
                               request_digest, next_revision)
        if records is None:
            state['data']['acceptance_evidence'] = records = []
        records.append(record)
        return True, _managed_result(
            classification, matched, identity, request_digest,
            state['revision'], next_revision, record['record_digest'])

    return copy.deepcopy(
        store._mutate_managed(apply, existing_only=existing_only))


_RELEASE_EXPORTS = frozenset({
    'apply_prepare_release', 'build_immutable_record', 'classify_prepare_write',
    'empty_immutable_arrays', 'load_immutable_registry', 'match_immutable_records',
    'prepare_document_metadata', 'validate_prepare_request',
    '_append_prepare_prepared', '_evidence_by_id', '_sealed_document_digest',
    '_validate_acceptance_provenance', '_validate_baseline_provenance',
    '_validate_immutable_record'})


def __getattr__(name):
    """release 专属符号按需从 store_documents_release 解析，保持原符号身份。"""
    if name in _RELEASE_EXPORTS:
        from agent_coop import store_documents_release
        return getattr(store_documents_release, name)
    raise AttributeError(name)
