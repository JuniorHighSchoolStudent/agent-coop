"""生命周期收据文档层：收据字段校验、信封、行载入与事实派生。

范围：唯一 Store 上的收据信封；不接 producer、不执行工作、不写业务接收。
维护：本模块是收据字段、信封、载入与派生的唯一 owner；逐轴写入与请求构造
位于 store_lifecycle_requests，经模块级懒导出保持原符号解析；apply_fact 只在
此绑定，helper 经本模块取用，patch.object 才能拦截。
"""
import copy

from agent_coop import (
    goal_scope, lifecycle_axes, project_binding_successor, roadmap_binding,
    roadmap_successor)
from agent_coop.authority_guard import ConfigError
from agent_coop.lifecycle_axes import (
    digest as _digest, mapping as _mapping, refs as _refs,
    revision as _revision, text as _text)
from agent_coop.store import canonical_digest
from agent_coop.store_transactions import WRITE_RESULT_SCHEMA
from agent_coop.work_fact import apply_fact

REQUEST_SCHEMA = 'lifecycle-receipt-request/1'
ENVELOPE_SCHEMA = 'lifecycle-receipt-store-record/1'
COLLECTION = 'lifecycle_receipts'
REQUEST_KEYS = frozenset({
    'schema', 'idempotency_key', 'receipt_id', 'work_ref', 'axis', 'source',
    'parent_work_ref', 'evidence_refs', 'observation'})
OBSERVATION_KEYS = frozenset({
    'exit_code', 'evidence', 'verification_passed', 'superseded_by',
    'acceptance_evidence_digest'})
DOCUMENT_KEYS = frozenset(REQUEST_KEYS - {'schema', 'idempotency_key'})
ENVELOPE_KEYS = frozenset({
    'schema', 'record_digest', 'idempotency_key', 'request_digest',
    'store_revision', 'document'})
AXES = frozenset({'process', 'delivery', 'verification', 'acceptance'})
# PC 三轴中仅 authority/reservation 走 LC；probe 只由原 capture producer 写。
_PROJECT_PIN_AXES = lifecycle_axes.PROJECT_PIN_AXES
_PROJECT_PIN_SCHEMAS = lifecycle_axes.PROJECT_PIN_SCHEMAS
_EVIDENCE_KEYS = frozenset({'path', 'sha256'})
_OPEN = 'open_obligation'

_project_pin_module = lifecycle_axes.project_pin_module


def _observation(value):
    return lifecycle_axes.normalize_observation(value)


_schema_for = lifecycle_axes.route_schema


def _validate_body(document):
    _mapping(document, DOCUMENT_KEYS)
    _text(document['receipt_id'])
    _text(document['work_ref'])
    _text(document['source'])
    axis = document['axis']
    if not isinstance(axis, str) or (
            axis not in AXES and not lifecycle_axes.is_special(axis)
            and axis not in _PROJECT_PIN_SCHEMAS
            and axis not in lifecycle_axes.PROJECT_AXES
            and axis != project_binding_successor.AXIS
            and axis != lifecycle_axes.PIPELINE_AXIS
            and axis not in (roadmap_binding.AXIS, roadmap_successor.AXIS,
                             goal_scope.AXIS)):
        raise ConfigError('type_invalid')
    if document['parent_work_ref'] is not None:
        _text(document['parent_work_ref'])
    raw_refs = document['evidence_refs']
    refs = None if raw_refs is None else _refs(raw_refs)
    if axis in lifecycle_axes.PROJECT_AXES:
        return lifecycle_axes.validate_project(document, refs)
    if axis in _PROJECT_PIN_SCHEMAS:
        observation = _project_pin_module(axis).validate_observation(
            document['observation'])
        return dict(document, evidence_refs=refs, observation=observation)
    if lifecycle_axes.is_special(axis):
        observation = lifecycle_axes.validate(
            axis, document['observation'], document['work_ref'])
        return dict(document, evidence_refs=refs, observation=observation)
    if axis == lifecycle_axes.PIPELINE_AXIS:
        observation = lifecycle_axes.validate_pipeline(
            document['observation'], document['work_ref'])
        return dict(document, evidence_refs=refs, observation=observation)
    if axis == project_binding_successor.AXIS:
        observation = project_binding_successor.validate_request(
            {'schema': _schema_for(axis), 'idempotency_key': 'shape-only',
             **document})['observation']
        return dict(document, evidence_refs=refs, observation=observation)
    for module in (roadmap_binding, roadmap_successor, goal_scope):
        if axis == module.AXIS:
            observation = module.validate_observation(document['observation'])
            return dict(document, evidence_refs=refs, observation=observation)
    observation = _observation(document['observation'])
    mixed = any(observation[key] is not None for key in (
        'exit_code', 'evidence', 'verification_passed',
        'acceptance_evidence_digest'))
    if observation['superseded_by'] is not None and mixed:
        raise ConfigError('superseded_by_conflict')
    body = dict(document)
    body['evidence_refs'] = refs
    body['observation'] = observation
    return body


def _validate_request(request, expected_revision):
    _revision(expected_revision)
    _mapping(request, REQUEST_KEYS)
    if request['axis'] in ('project_pin_probe', 'project_pin_retained'):
        raise ConfigError('schema_unknown')  # 普通 append 不得冒充原 capture/retained 专属入口
    if request['schema'] != _schema_for(request['axis']):
        raise ConfigError('schema_unknown')
    _text(request['idempotency_key'])
    return _validate_body({key: request[key] for key in DOCUMENT_KEYS})


def _envelope(document, idempotency_key, request_digest, revision):
    body = {
        'schema': ENVELOPE_SCHEMA, 'idempotency_key': idempotency_key,
        'request_digest': request_digest, 'store_revision': revision,
        'document': copy.deepcopy(document)}
    body['record_digest'] = canonical_digest(body)
    return body


class _CheckedLifecycleRows:
    """一次只读调用的已验集合；绑定原 snapshot 身份、版本与集合对象。"""
    def __init__(self, state, rows):
        self.state, self.revision, self.rows = state, state['revision'], rows
        self.active = True


def _checked_lifecycle_rows(state):
    rows = _load_rows(state)[1]
    if any(row['store_revision'] > state['revision'] for row in rows):
        raise ConfigError('lifecycle_revision_unverifiable')
    return _CheckedLifecycleRows(state, rows)


def _lifecycle_rows(state, checked_lifecycle_rows=None):
    """默认完整验算；仅接受 owner 产生且仍在原调用中的准确上下文。"""
    if checked_lifecycle_rows is None:
        return _checked_lifecycle_rows(state).rows
    checked = checked_lifecycle_rows
    if (type(checked) is not _CheckedLifecycleRows or not checked.active
            or checked.state is not state or checked.revision != state['revision']
            or checked.rows is not (state.get('data') or {}).get(COLLECTION, checked.rows)):
        raise ConfigError('lifecycle_context_mismatch')
    return checked.rows


def _close_lifecycle_rows(checked):
    checked.active = False


def _result(decision, code, item_digest, request_digest, revision):
    return {
        'schema': WRITE_RESULT_SCHEMA, 'decision': decision, 'code': code,
        'collection': COLLECTION, 'item_digest': item_digest,
        'request_digest': request_digest, 'store_revision': revision}


def _project(kind, idem, identity, request_digest, state):
    outcome = kind['outcome']
    if outcome == 'revision_conflict':
        return _result('conflict', kind['code'], None, request_digest,
                       state['revision'])
    if outcome in ('replay', 'content_replay'):
        stored = idem if outcome == 'replay' else identity
        return _result('idempotent', kind['code'], stored['record_digest'],
                       stored['request_digest'], stored['store_revision'])
    stored = idem if outcome == 'digest_conflict' else identity
    return _result('conflict', kind['code'], stored['record_digest'],
                   request_digest, state['revision'])


def _proposed(stored, document):
    body = {
        'schema': ENVELOPE_SCHEMA,
        'idempotency_key': stored['idempotency_key'],
        'request_digest': stored['request_digest'],
        'store_revision': stored['store_revision'],
        'document': copy.deepcopy(document)}
    return canonical_digest(body)


def _base_fact(document, semantic_key, disposition, refs, freshness):
    fact = {
        'work_ref': document['work_ref'], 'semantic_key': semantic_key,
        'disposition': disposition, 'owner': 'unknown',
        'evidence_refs': refs, 'freshness': freshness}
    if document['parent_work_ref'] is not None:
        fact['parent_work_ref'] = document['parent_work_ref']
    return fact


def _open_fact(document, key, refs, freshness):
    fact = _base_fact(document, key, _OPEN, refs, freshness)
    fact['finding_id'] = f"{document['work_ref']}:{key}"
    fact['closed'] = False
    return fact


def _evidence(refs, evidence):
    if evidence is not None and evidence not in refs:
        refs.append(dict(evidence))


def _derive_fact(document):
    if lifecycle_axes.is_special(document['axis']):
        return lifecycle_axes.derive_fact(document)
    observation = document['observation']
    refs = list(document['evidence_refs'] or [])
    if observation['superseded_by'] is not None:
        fact = _base_fact(
            document, 'succession', 'superseded', refs, 'recorded')
        fact['superseded_by'] = observation['superseded_by']
        return fact
    if (document['axis'] == 'acceptance'
            or observation['acceptance_evidence_digest'] is not None):
        return _open_fact(
            document, 'acceptance', refs, 'reconciliation_required')
    axis = document['axis']
    if axis == 'process':
        freshness = 'unknown' if observation['exit_code'] is None else 'recorded'
        return _base_fact(document, 'process', 'active', refs, freshness)
    if axis == 'delivery':
        if observation['evidence'] is None:
            return _open_fact(
                document, 'delivery', refs, 'reconciliation_required')
        _evidence(refs, observation['evidence'])
        return _base_fact(document, 'delivery', 'completed', refs, 'recorded')
    freshness = ('recorded' if observation['verification_passed'] is True
                 else 'reconciliation_required')
    return _open_fact(document, 'verification', refs, freshness)


def _load_rows(state):
    data = state.get('data')
    if not isinstance(data, dict):
        raise ConfigError('type_invalid')
    rows = data.get(COLLECTION, [])
    if not isinstance(rows, list):
        raise ConfigError('type_invalid')
    by_key, by_id = {}, {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != ENVELOPE_KEYS:
            raise ConfigError('type_invalid')
        if row['schema'] != ENVELOPE_SCHEMA:
            raise ConfigError('schema_unknown')
        _text(row['idempotency_key'])
        _revision(row['store_revision'])
        body = {key: value for key, value in row.items()
                if key != 'record_digest'}
        if row['record_digest'] != canonical_digest(body):
            raise ConfigError('digest_invalid')
        document = _validate_body(row['document'])
        request = {'schema': _schema_for(document['axis']),
                   'idempotency_key': row['idempotency_key'], **document}
        if row['request_digest'] != canonical_digest(request):
            raise ConfigError('digest_invalid')
        if row['idempotency_key'] in by_key:
            raise ConfigError('identity_conflict')
        if document['receipt_id'] in by_id:
            raise ConfigError('identity_conflict')
        by_key[row['idempotency_key']] = row
        by_id[document['receipt_id']] = row
    return data, rows, by_key, by_id


def _history_record_exists(store, request, document):
    """仅在预算包装前据 key/receipt presence 选择原 classifier，不复制分类逻辑。"""
    _, _, by_key, by_id = _load_rows(store.read())
    return request['idempotency_key'] in by_key or document['receipt_id'] in by_id


_REQUESTS_EXPORTS = frozenset({
    'append_lifecycle_receipt_transaction', 'apply_receipt_in_state',
    'feature_delivery_request', 'invoke_process_request',
    'record_unobserved_process_failure', 'submit_lifecycle_receipt',
    'verification_request', '_apply', '_failure_episode', '_has_process',
    '_make_request', '_requires_binding', '_submit_once', '_written'})


def __getattr__(name):
    """请求侧符号由 store_lifecycle_requests 持有，按需解析保持原模块身份。"""
    if name not in _REQUESTS_EXPORTS:
        raise AttributeError(name)
    from agent_coop import store_lifecycle_requests
    return getattr(store_lifecycle_requests, name)
