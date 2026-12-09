"""Typed opinion：从已存 typed terminal 派生并追加意见信封。

v1 沿用席位/outcome/close 与 config policy 读法；v2 分派到 store_opinion_v2，
按准确 review receipt→permit→registration 绑定 R policy；计票/接受/unlock 不在本模块。
"""
import copy
from pathlib import Path

from agent_coop import adapters
from agent_coop import terminal_provenance as prov
from agent_coop.authority_guard import ConfigError
from agent_coop.paths import checked
from agent_coop.runtime import resolve_log_dir
from agent_coop.store import canonical_digest
from agent_coop.store_transactions import (
    WRITE_RESULT_SCHEMA, classify_managed_write, mutate_managed_transaction)
from agent_coop.work_fact import apply_fact

REQUEST_SCHEMA = 'typed-opinion-request/1'
REQUEST_SCHEMA_V2 = 'typed-opinion-request/2'
ENVELOPE_SCHEMA = 'typed-opinion-store-record/1'
ENVELOPE_SCHEMA_V2 = 'typed-opinion-store-record/2'
V2_SCOPES = frozenset({'pipeline_execution'})
COLLECTION = 'typed_opinions'
REQUEST_KEYS = frozenset({
    'schema', 'log_dir', 'work_ref', 'idempotency_key', 'authority_scope'})
POLICY_KEYS = frozenset({'schema', 'policy_id', 'revision', 'slots'})
SLOT_KEYS = frozenset({'slot_id', 'kind', 'profile_role'})
KINDS = frozenset({'author', 'content', 'supervision'})
OUTCOMES = frozenset({'PASS', 'CHANGES_REQUESTED'})
SUPERVISION_KINDS = frozenset({'advisory', 'blocking', 'escalation'})
CLOSE_KEYS = frozenset({'lifecycle', 'closed', 'resolved', 'retracted'})
_COVERAGE = frozenset({'supported', 'unsupported', 'unknown'})
_HEX = frozenset('0123456789abcdef')

def _text(value):
    return (isinstance(value, str) and bool(value) and len(value) <= 512
            and '\n' not in value and '\r' not in value)

def _digest(value):
    return (isinstance(value, str) and len(value) == 64
            and all(char in _HEX for char in value))

def _result(decision, code, item_digest, request_digest, revision):
    return {'schema': WRITE_RESULT_SCHEMA, 'decision': decision, 'code': code,
            'collection': COLLECTION, 'item_digest': item_digest,
            'request_digest': request_digest, 'store_revision': revision}

def _no_write(store, request, code):
    request_digest = canonical_digest(request) if isinstance(request, dict) else None
    return _result('rejected', code, None, request_digest, store.read()['revision'])

def _leaf(store, relative, name):
    try:
        return checked(store.root, relative / name)
    except (OSError, TypeError, ValueError):
        return None

def _validate_request(request):
    if not isinstance(request, dict):
        return 'type_invalid'
    if set(request) - REQUEST_KEYS:
        return 'unknown_field'
    if (REQUEST_KEYS - {'authority_scope'}) - set(request):
        return 'missing_field'
    schema = request.get('schema')
    if schema not in (REQUEST_SCHEMA, REQUEST_SCHEMA_V2):
        return 'schema_unknown'
    for key in ('idempotency_key', 'work_ref', 'log_dir'):
        if not _text(request.get(key)):
            return 'type_invalid'
    scope = request.get('authority_scope')
    if schema == REQUEST_SCHEMA_V2:
        if scope not in V2_SCOPES:
            return 'production_authority_unproven'
    elif scope != 'stage_store':
        return 'production_authority_unproven'
    return None

def _relative(store, request):
    code = _validate_request(request)
    if code is not None:
        return None, code
    log_text = request['log_dir']
    if not Path(log_text).is_absolute():
        return None, 'provenance_invalid'
    try:
        log_dir = resolve_log_dir(store.root, log_text)
        if Path(log_dir) != Path(adapters.canonical_path(log_text)):
            return None, 'provenance_invalid'
        return Path(log_dir).relative_to(store.root), None
    except (OSError, TypeError, ValueError):
        return None, 'provenance_invalid'

def _policy_v2(store, document):
    """v2 席位策略入口；保留模块属性以便 patch.object 替换后生效。"""
    from agent_coop import store_opinion_v2
    return store_opinion_v2.policy_v2(store, document)

def _load_rows(state):
    data = state.get('data')
    if not isinstance(data, dict):
        raise ConfigError('type_invalid')
    rows = data.get(COLLECTION, [])
    if not isinstance(rows, list):
        raise ConfigError('type_invalid')
    by_key, by_id = {}, {}
    for row in rows:
        if not isinstance(row, dict):
            raise ConfigError('type_invalid')
        if row.get('record_digest') != canonical_digest(
                {key: value for key, value in row.items()
                 if key != 'record_digest'}):
            raise ConfigError('digest_invalid')
        key, opinion_id = row.get('idempotency_key'), row.get('opinion_id')
        if not _text(key) or not _text(opinion_id):
            raise ConfigError('type_invalid')
        if key in by_key or opinion_id in by_id:
            raise ConfigError('identity_conflict')
        by_key[key] = row
        by_id[opinion_id] = row
    return data, rows, by_key, by_id

def _apply(state, next_revision, request, prepared, request_digest,
           expected_revision, store):
    data, rows, by_key, by_id = _load_rows(state)
    idem = by_key.get(request['idempotency_key'])
    identity = by_id.get(prepared['opinion_id'])
    proposed = None
    if identity is not None:
        body = {key: value for key, value in identity.items()
                if key != 'record_digest'}
        body.update(prepared['fields'])
        body.update(opinion_id=prepared['opinion_id'],
                    idempotency_key=identity['idempotency_key'],
                    request_digest=identity['request_digest'],
                    store_revision=identity['store_revision'])
        proposed = canonical_digest(body)
    kind = classify_managed_write(
        idempotency_match=idem, identity_match=identity,
        request_digest=request_digest, proposed_record_digest=proposed,
        expected_revision=expected_revision, loaded_revision=state['revision'])
    outcome = kind['outcome']
    if outcome == 'revision_conflict':
        return False, _result('conflict', kind['code'], None,
                              request_digest, state['revision'])
    if outcome in ('replay', 'content_replay'):
        stored = idem if outcome == 'replay' else identity
        return False, _result('idempotent', kind['code'],
                              stored['record_digest'], stored['request_digest'],
                              stored['store_revision'])
    if outcome in ('digest_conflict', 'identity_conflict'):
        stored = idem if outcome == 'digest_conflict' else identity
        return False, _result('conflict', kind['code'],
                              stored['record_digest'], request_digest,
                              state['revision'])
    if outcome != 'proceed':
        return False, _result('rejected', kind['code'], None,
                              request_digest, state['revision'])
    from agent_coop import store_opinion_v2
    conflict = store_opinion_v2.seat_conflict(
        store, rows, prepared['identity'], prepared.get('episode_key'), state)
    if conflict is not None:
        return False, _result('rejected', conflict, None, request_digest,
                              state['revision'])
    row = {'schema': prepared.get('envelope_schema', ENVELOPE_SCHEMA),
           'opinion_id': prepared['opinion_id'],
           'idempotency_key': prepared['idempotency_key'],
           'request_digest': prepared['request_digest'],
           'store_revision': next_revision}
    row.update(prepared['fields'])
    row['record_digest'] = canonical_digest(row)
    rows.append(row)
    data[COLLECTION] = rows
    apply_fact(state, {
        'work_ref': row['work_ref'],
        'semantic_key': f"opinion:{row['opinion_id']}",
        'disposition': 'active', 'owner': 'unknown', 'freshness': 'recorded'})
    return True, _result('appended', 'appended', row['record_digest'],
                         request_digest, next_revision)

def _bind_inputs(store, request):
    code = _validate_request(request)
    if code is not None:
        return None, code
    from agent_coop import store_opinion_v2
    is_v2 = request.get('schema') == REQUEST_SCHEMA_V2
    launch, relative = None, None
    if is_v2:
        launch, code = store_opinion_v2.bound_launch(store, request)
        if code is not None:
            return None, code
        seal = launch['seal']
    else:
        relative, code = _relative(store, request)
        if code is not None:
            return None, code
        seal, code = store_opinion_v2.read_seal(store, relative)
        if code is not None:
            return None, code
    if request['work_ref'] != seal['work_ref']:
        return None, 'terminal_unbound'
    document, code = store_opinion_v2.seat_document(store, seal)
    if code is not None:
        return None, code
    if is_v2:
        try:
            prov.verify_typed_bindings(document, seal)
        except ValueError as exc:
            return None, exc.args[0] if exc.args else 'terminal_binding_mismatch'
        if document.get('profile') != seal.get('profile'):
            return None, 'terminal_binding_mismatch'
    parsed, code = store_opinion_v2.read_stdout(
        store, relative, launch, seal, document)
    if code is not None:
        return None, code
    return {'seal': seal, 'document': document, 'parsed': parsed}, None

def _bind_seat(store, request, seal, document, parsed):
    from agent_coop import store_opinion_v2
    from agent_coop.pipeline_acceptance_contracts import legacy_seat_for_work_ref
    is_v2 = request.get('schema') == REQUEST_SCHEMA_V2
    if is_v2:
        policy, code = _policy_v2(store, document)
    else:
        config = store.read().get('config')
        pin = config.get('review_policy') if isinstance(config, dict) else None
        policy, code = store_opinion_v2.policy_shape(pin)
    if code is not None:
        return None, code
    if is_v2:
        seat, author_ref = policy.get('seat'), policy.get('author_ref')
    else:
        seat, author_ref, code = legacy_seat_for_work_ref(
            policy['slots'], request['work_ref'])
        if code is not None:
            return None, code
    documents = store_opinion_v2.terminal_documents(store)
    found = [doc for doc in documents or []
             if doc.get('work_ref') == author_ref]
    if documents is None or len(found) != 1:
        return None, 'subject_unbound'
    author, subject = found[0], found[0].get('subject_sha256')
    if not _digest(subject) or subject == '0' * 64:
        return None, 'subject_unbound'
    if document.get('subject_sha256') != subject:
        return None, 'subject_unbound'
    opinion_id = f"opinion:{seal['session_id']}:{seal['attempt_id']}"
    if request['idempotency_key'] != opinion_id:
        return None, 'idempotency_mismatch'
    if (seal['actor_id'] == author.get('actor_id')
            or seal['session_id'] == author.get('session_id')):
        return None, 'author_cannot_opine'
    if seal['session_id'] == 'unknown':
        return None, 'seat_identity_rejected'
    identity = {'kind': seat['kind'], 'actor_id': seal['actor_id'],
                'session_id': seal['session_id']}
    outcome, supervision, code = store_opinion_v2.outcome(parsed, seat['kind'])
    if code is not None:
        return None, code
    return {
        'opinion_id': opinion_id,
        'idempotency_key': request['idempotency_key'],
        'identity': identity,
        'episode_key': policy.get('episode_key'),
        'fields': _fields(seal, document, parsed, policy, subject,
                          outcome, seat['kind'], supervision)}, None

def _fields(seal, document, parsed, policy, subject, outcome, kind,
            supervision):
    """保留原模块符号；字段装配委托 v2 派生实现。"""
    from agent_coop import store_opinion_v2
    return store_opinion_v2.fields(
        seal, document, parsed, policy, subject, outcome, kind, supervision)

def bind_opinion_from_stored_terminal(store, request, *, expected_revision):
    if isinstance(expected_revision, bool) or type(expected_revision) is not int:
        raise ConfigError('type_invalid')
    inputs, code = _bind_inputs(store, request)
    if code is not None:
        return _no_write(store, request, code)
    prepared, code = _bind_seat(
        store, request, inputs['seal'], inputs['document'], inputs['parsed'])
    if code is not None:
        return _no_write(store, request, code)
    prepared['request_digest'] = canonical_digest(request)
    if request.get('schema') == REQUEST_SCHEMA_V2:
        prepared['envelope_schema'] = ENVELOPE_SCHEMA_V2
    return copy.deepcopy(mutate_managed_transaction(
        store, lambda state, next_revision: _apply(
            state, next_revision, request, prepared,
            prepared['request_digest'], expected_revision, store)))
