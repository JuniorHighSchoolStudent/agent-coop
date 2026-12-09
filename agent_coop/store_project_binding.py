"""C1 同库登记与按摘要读回：同一 snapshot 的保留文档、接受引用与受管分类。

只经受管事务与公共快照；不新建集合、不执行通用 SQL 历史查询、不承载正文。
"""
import copy
import json

from agent_coop import onboarding_binding as binding
from agent_coop.authority_guard import ConfigError
from agent_coop.resource_policy import controller_binding
from agent_coop.store import canonical_digest
from agent_coop.store_transactions import classify_managed_write

COLLECTION = 'project_bindings'
RECORD_SCHEMA = 'project-binding-store-record/1'
RESULT_SCHEMA = 'store-managed-write-result/1'
INTENT_NAME = 'c1-bootstrap-intent.json'
_PREPARED = (
    ('global_config', 'global_config_revisions', 'global_config_digest'),
    ('role_spec', 'project_role_spec_revisions', 'role_spec_digest'),
    ('assignment', 'assignment_revisions', 'assignment_digest'),
)


def _unverifiable():
    return ConfigError('binding_record_unverifiable')


def _validate_stored(record):
    if isinstance(record, dict) and record.get('schema') != RECORD_SCHEMA:
        from agent_coop import project_binding_successor
        try:
            project_binding_successor.validate_record(record)
        except (ConfigError, ValueError) as error:
            raise _unverifiable() from error
        return
    try:
        binding._object(record, binding.RECORD_KEYS)
        if record['schema'] != RECORD_SCHEMA:
            raise _unverifiable()
        body = {key: value for key, value in record.items()
                if key != 'record_digest'}
        if record['record_digest'] != canonical_digest(body):
            raise _unverifiable()
        if isinstance(record['store_revision'], bool) or type(
                record['store_revision']) is not int:
            raise _unverifiable()
        binding.validate_request(record['request'])
        if record['request_digest'] != canonical_digest(record['request']):
            raise _unverifiable()
        if record['idempotency_key'] != record['request']['idempotency_key']:
            raise _unverifiable()
        bundle = record['bundle']
        binding.require_consistent_bundle(bundle)
        if bundle.get('store_revision') != record['store_revision']:
            raise _unverifiable()
        if (record['request']['binding_digest'] != bundle.get('binding_digest')
                or record['request']['project_id'] != bundle.get('project_id')):
            raise _unverifiable()
        binding._object(record['provenance'], binding.PROVENANCE_KEYS)
    except ConfigError as error:
        if error.code == 'binding_record_unverifiable':
            raise
        raise _unverifiable() from error


def _records(state):
    data = state.get('data') or {}
    if not isinstance(data, dict):
        raise _unverifiable()
    rows = data.get(COLLECTION)
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise _unverifiable()
    for record in rows:
        _validate_stored(record)
    return rows


def _select(rows, predicate):
    found = [row for row in rows if predicate(row)]
    if len(found) > 1:
        raise _unverifiable()
    return found[0] if found else None


def _identity_digest(bundle, provenance):
    body = {key: value for key, value in bundle.items()
            if key != 'store_revision'}
    return canonical_digest({'bundle': body, 'provenance': provenance})


def _idem_view(record):
    if record is None:
        return None
    return {'request_digest': record['request_digest'],
            'record_digest': record['record_digest'],
            'store_revision': record['store_revision']}


def _identity_view(record):
    if record is None:
        return None
    return {'request_digest': record['request_digest'],
            'record_digest': _identity_digest(record['bundle'],
                                              record['provenance']),
            'store_revision': record['store_revision']}


def _conflict_result(classification, matched, identity, request_digest,
                     loaded_revision):
    outcome = classification['outcome']
    if outcome == 'replay':
        decision, stored = 'idempotent', matched
    elif outcome == 'content_replay':
        decision, stored = 'idempotent', identity
    else:
        decision = 'conflict'
        stored = matched if outcome == 'digest_conflict' else (
            identity if outcome == 'identity_conflict' else None)
    return {
        'schema': RESULT_SCHEMA,
        'decision': decision,
        'code': classification['code'],
        'collection': COLLECTION,
        'item_digest': None if stored is None else stored['record_digest'],
        'request_digest': request_digest if stored is None
        else stored['request_digest'],
        'store_revision': loaded_revision if stored is None
        else stored['store_revision'],
    }


def _appended_result(record, request_digest, next_revision):
    return {
        'schema': RESULT_SCHEMA,
        'decision': 'appended',
        'code': 'appended',
        'collection': COLLECTION,
        'item_digest': record['record_digest'],
        'request_digest': request_digest,
        'store_revision': next_revision,
    }


def _acceptance_records(data, assignment):
    refs = assignment.get('acceptance_refs')
    rows = data.get('acceptance_evidence')
    if (not isinstance(refs, list) or not refs
            or not isinstance(rows, list)):
        raise ConfigError('admission_provenance_invalid')
    evidence, meta = [], []
    for evidence_id in refs:
        found = [row for row in rows if isinstance(row, dict)
                 and isinstance(row.get('document'), dict)
                 and row['document'].get('evidence_id') == evidence_id]
        if len(found) != 1:
            raise ConfigError('admission_provenance_invalid')
        row, document = found[0], found[0]['document']
        if (document.get('project_id') != assignment.get('project_id')
                or document.get('assignment_digest') != assignment.get('digest')
                or document.get('binding_payload') != assignment.get('digest')
                or document.get('revoked') or document.get('stale')):
            raise ConfigError('admission_provenance_invalid')
        evidence.append(document)
        meta.append({'record_digest': row['record_digest'],
                     'store_revision': row['store_revision']})
    return evidence, meta


def _build_provenance(state, plan, request, store_revision):
    data = state.get('data') or {}
    registry = data.get('immutable_documents')
    if not isinstance(registry, dict):
        raise ConfigError('admission_provenance_invalid')
    owner = plan['project_binding']
    documents, records = {}, {}
    for kind, array, field in _PREPARED:
        rows = registry.get(array)
        found = [row for row in rows if row.get('document_digest') == owner[field]] \
            if isinstance(rows, list) else []
        if len(found) != 1:
            raise ConfigError('admission_provenance_invalid')
        documents[kind] = found[0]['document']
        records[kind] = {
            'record_digest': found[0]['record_digest'],
            'store_revision': found[0]['store_revision']}
    evidence, acceptance = _acceptance_records(data, documents['assignment'])
    assignment_revision = records['assignment']['store_revision']
    if any(not (row['store_revision'] < assignment_revision < store_revision)
           for row in acceptance):
        raise ConfigError('admission_provenance_invalid')
    if any(row['store_revision'] >= store_revision for row in records.values()):
        raise ConfigError('admission_provenance_invalid')
    provenance = {
        'plan_ref': request['plan_ref'],
        'authority_ref': request['authority_ref'],
        'dry_run_ref': request['dry_run_ref'],
        'execution_authority_ref': request['execution_authority_ref'],
        'document_records': records,
        'acceptance_records': acceptance,
    }
    subset = {kind: documents[kind]
              for kind in ('global_config', 'role_spec', 'assignment')}
    bundle = binding.build_bundle(
        owner, subset, evidence, store_identity=plan['store_identity'],
        store_revision=store_revision)
    binding.require_consistent_bundle(bundle)
    binding.require_configuration_set(subset, evidence)
    return provenance, bundle


def _build_record(request, bundle, provenance, store_revision):
    record = {
        'schema': RECORD_SCHEMA,
        'idempotency_key': request['idempotency_key'],
        'request_digest': canonical_digest(request),
        'store_revision': store_revision,
        'request': copy.deepcopy(request),
        'bundle': bundle,
        'provenance': provenance,
    }
    record['record_digest'] = canonical_digest(record)
    return record


def _require_config_identity(config, store_identity, authority_ref):
    if not isinstance(config, dict):
        raise ConfigError('store_uninitialized')
    if config.get('store_identity') != store_identity:
        raise ConfigError('ownership_conflict')
    if config.get('c1_binding_authority_ref') != authority_ref:
        raise ConfigError('ownership_conflict')


def _require_request_plan(request, plan):
    if (request['binding_digest'] != canonical_digest(plan['project_binding'])
            or request['project_id'] != plan['project_binding'].get(
                'project_id')):
        raise ConfigError('plan_digest_mismatch')


def _current_producer_binding():
    """当次真实 producer：只用于首次 proceed，不用于回放/readonly。"""
    from agent_coop.onboarding_apply import dry_run_binding
    try:
        return controller_binding(dry_run_binding)
    except (ValueError, TypeError):
        raise ConfigError('plan_unapproved')


def _load_inputs(request):
    plan = binding.read_json_ref(request['plan_ref'])
    binding.validate_plan(plan)
    _require_request_plan(request, plan)
    authority = binding.read_json_ref(request['authority_ref'])
    binding.validate_authority(authority, plan)
    dry_run = binding.read_json_ref(request['dry_run_ref'])
    binding.validate_dry_run(dry_run, plan, request['authority_ref'])
    execution = binding.read_json_ref(request['execution_authority_ref'])
    binding.validate_execution_authority(execution, plan, request,
                                         dry_run=dry_run)
    return plan, authority, execution


def _reread_verified(request, producer_binding):
    """事务内按 request FileRef 重读重验；proceed 时 O3.producer 必须等于当次 producer。"""
    plan = binding.read_json_ref(request['plan_ref'])
    binding.validate_plan(plan)
    _require_request_plan(request, plan)
    authority = binding.read_json_ref(request['authority_ref'])
    binding.validate_authority(authority, plan)
    dry_run = binding.read_json_ref(request['dry_run_ref'])
    binding.validate_dry_run(dry_run, plan, request['authority_ref'],
                             producer_binding=producer_binding)
    execution = binding.read_json_ref(request['execution_authority_ref'])
    binding.validate_execution_authority(execution, plan, request,
                                         dry_run=dry_run)
    return plan, authority, execution


def _validate_retained_request(request):
    """回放只看已存 producer 原字节与其 executor.source_refs 归属，不比当前函数。"""
    dry_run = binding.read_json_ref(request['dry_run_ref'])
    execution = binding.read_json_ref(request['execution_authority_ref'])
    binding.validate_retained_producer(dry_run, execution['executor_ref'])


def _registration(state, next_revision, request, plan, authority, execution,
                  expected_revision, controller_check):
    _require_config_identity(state.get('config'), authority['store_identity'],
                             request['authority_ref'])
    records = _records(state)
    matched = _select(records, lambda row: row['idempotency_key']
                      == request['idempotency_key'])
    identity = _select(records, lambda row: row['bundle'].get('project_id')
                       == request['project_id'])
    provenance, bundle = _build_provenance(state, plan, request, next_revision)
    record = _build_record(request, bundle, provenance, next_revision)
    request_digest = canonical_digest(request)
    classification = classify_managed_write(
        idempotency_match=_idem_view(matched),
        identity_match=_identity_view(identity),
        request_digest=request_digest,
        proposed_record_digest=_identity_digest(bundle, provenance),
        expected_revision=expected_revision,
        loaded_revision=state['revision'])
    if classification['outcome'] != 'proceed':
        if classification['outcome'] in ('replay', 'content_replay'):
            _validate_retained_request(request)
        return False, _conflict_result(
            classification, matched, identity, request_digest,
            state['revision'])
    producer_binding = _current_producer_binding()
    plan, authority, execution = _reread_verified(request, producer_binding)
    subject = binding.controller_subject(
        'c1_register', root=authority['root'],
        store_identity=plan['store_identity'],
        plan_digest=plan['plan_digest'],
        authority_ref=request['authority_ref'],
        request_digest=request_digest,
        dry_run_ref=request['dry_run_ref'],
        execution_authority_ref=request['execution_authority_ref'],
        executor_ref=execution['executor_ref'])
    binding.invoke_controller(
        controller_check, 'c1_register', subject,
        declared_binding=execution['controller_binding'],
        controller_id=execution['controller_id'],
        actor_id=execution['receiver_id'])
    state.setdefault('data', {}).setdefault(COLLECTION, []).append(record)
    return True, _appended_result(record, request_digest, next_revision)


def _require_intent(store, plan, request):
    """同 Store 仅接受本 intent 因果链创建的根；只核 identity 与 A。"""
    path = store.root / INTENT_NAME
    try:
        intent = json.loads(path.read_text(encoding='utf-8'))
        binding._object(intent, binding.INTENT_KEYS)
    except (OSError, ValueError, ConfigError):
        raise ConfigError('ownership_conflict')
    if (intent['store_identity'] != plan['store_identity']
            or intent['authority_ref'] != request['authority_ref']):
        raise ConfigError('ownership_conflict')


def register_project_binding(store, request, *, expected_revision,
                             controller_check):
    binding.validate_request(request)
    if not store.db_path.exists():
        raise ConfigError('store_missing')
    if isinstance(expected_revision, bool) or type(expected_revision) is not int:
        raise ConfigError('type_invalid')
    plan, authority, execution = _load_inputs(request)
    _require_intent(store, plan, request)
    try:
        actual = controller_binding(controller_check)
    except (ValueError, TypeError):
        raise ConfigError('plan_unapproved')
    if (authority['controller_binding'] != actual
            or execution['controller_binding'] != actual):
        raise ConfigError('plan_unapproved')

    def apply(state, next_revision):
        return _registration(
            state, next_revision, request, plan, authority, execution,
            expected_revision, controller_check)

    return copy.deepcopy(store._mutate_managed(apply, existing_only=True))


def _recheck_sources(provenance, bundle):
    plan = binding.read_json_ref(provenance['plan_ref'])
    binding.validate_plan(plan)
    if canonical_digest(plan['project_binding']) != bundle.get('binding_digest'):
        raise _unverifiable()
    authority = binding.read_json_ref(provenance['authority_ref'])
    binding.validate_authority(authority, plan)
    if authority['store_identity'] != bundle.get('store_identity'):
        raise ConfigError('ownership_conflict')
    dry_run = binding.read_json_ref(provenance['dry_run_ref'])
    binding.validate_dry_run(dry_run, plan, provenance['authority_ref'])
    execution = binding.read_json_ref(provenance['execution_authority_ref'])
    binding.validate_execution_authority(
        execution, plan,
        {'authority_ref': provenance['authority_ref'],
         'dry_run_ref': provenance['dry_run_ref']},
        dry_run=dry_run)
    binding.validate_retained_producer(dry_run, execution['executor_ref'])


def _check_snapshot(state, bundle, provenance):
    data = state.get('data') or {}
    registry = data.get('immutable_documents')
    if not isinstance(registry, dict):
        raise _unverifiable()
    for kind, array, _field in _PREPARED:
        rows = registry.get(array)
        found = [row for row in rows
                 if row.get('document_digest') == bundle.get(kind + '_digest')] \
            if isinstance(rows, list) else []
        if len(found) != 1 or found[0]['document'] != bundle[kind]:
            raise _unverifiable()
    records = provenance.get('acceptance_records')
    evidence = bundle.get('acceptance_evidence')
    rows = data.get('acceptance_evidence')
    if (not isinstance(records, list) or not isinstance(evidence, list)
            or len(records) != len(evidence)):
        raise _unverifiable()
    for meta, document in zip(records, evidence):
        found = [row for row in rows
                 if row.get('record_digest') == meta.get('record_digest')] \
            if isinstance(rows, list) else []
        if (len(found) != 1 or found[0]['document'] != document
                or document.get('revoked') or document.get('stale')):
            raise _unverifiable()
    try:
        binding.require_configuration_set(
            {kind: bundle[kind]
             for kind in ('global_config', 'role_spec', 'assignment')},
            evidence)
    except ConfigError as error:
        raise _unverifiable() from error


def read_admitted_binding_bundle(store, *, project_id, binding_digest,
                                 view='current'):
    if view not in ('current', 'history'):
        raise ConfigError('unknown_view')
    binding.require_id(project_id)
    binding.require_digest(binding_digest)
    try:
        state = store.read()
    except RuntimeError:
        raise ConfigError('store_missing')
    from agent_coop import project_binding_successor
    records = _records(state)
    hits = [record for record in records
            if record['bundle'].get('project_id') == project_id
            and record['bundle'].get('binding_digest') == binding_digest]
    if not hits:
        raise ConfigError('binding_not_registered')
    if len(hits) > 1:
        raise _unverifiable()
    record = hits[0]
    if view == 'current':
        head = project_binding_successor.project_binding_head(state)
        if (head is None or head['project_id'] != project_id
                or head['binding_digest'] != binding_digest):
            raise ConfigError('binding_superseded')
    bundle, provenance = record['bundle'], record['provenance']
    if state['revision'] < record['store_revision']:
        raise _unverifiable()
    if record.get('schema') == project_binding_successor.RECORD_SCHEMA:
        config = state.get('config') or {}
        if config.get('store_identity') != bundle.get('store_identity'):
            raise _unverifiable()
    else:
        _require_config_identity(state.get('config'), bundle['store_identity'],
                                 provenance['authority_ref'])
        _recheck_sources(provenance, bundle)
    _check_snapshot(state, bundle, provenance)
    readback = {
        'schema': 'admitted-binding-readback/1',
        'project_id': project_id,
        'binding_digest': binding_digest,
        'store_identity': bundle['store_identity'],
        'registered_revision': record['store_revision'],
        'observed_revision': state['revision'],
        'registration_record_digest': record['record_digest'],
        'bundle': bundle,
        'provenance': provenance,
    }
    return copy.deepcopy(readback)
