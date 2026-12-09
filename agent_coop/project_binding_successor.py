"""同 Store 项目绑定后继：闭合请求/记录、纯链头选择与 proceed 追加新注册行。

`project_binding_head` 纯选唯一 head；`apply_successor` 是原 LC proceed 的 axis 钩子，
在同一受管事务内把新注册行追加到原 `project_bindings`，LC 信封/分类/CAS/发布仍归
store_lifecycle。不另开事务、不改 initial config、不重建 root、不建 scheduler/ledger/
current 指针/旁路集合、不自动 retry、不消费旧 C1/G1 SourceUse、不调用 apply_fact。
"""
import copy
from pathlib import PureWindowsPath

from agent_coop import goal_authorization
from agent_coop import onboarding_binding as binding
from agent_coop import store_project_binding
from agent_coop.authority_guard import ConfigError
from agent_coop.lifecycle_axes import (
    digest as _digest, mapping as _mapping, revision as _revision, text as _text)
from agent_coop.paths import canonical_absolute
from agent_coop.profile_launch_contracts import _BINDING_KEYS, exact_field_code
from agent_coop.store import canonical_digest

AXIS = 'project_binding_successor'
REQUEST_SCHEMA = 'project-binding-successor-request/1'
RECORD_SCHEMA = 'project-binding-successor-store-record/1'
INITIAL_RECORD_SCHEMA = 'project-binding-store-record/1'
AUTHORITY_SCHEMA = 'project-binding-successor-authority/1'
SOURCE_USE_SCHEMA = 'Root-project-binding-successor-source-use/1'
SOURCE_USE_DECISION = 'ADMIT_EXACT_BINDING_SUCCESSOR'
GRANT_SCHEMA = 'Root-project-binding-successor-grant/1'
GRANT_DECISION = 'AUTHORIZE_EXACT_BINDING_SUCCESSOR'
COLLECTION = store_project_binding.COLLECTION
DOCUMENT_KINDS = ('global_config', 'role_spec', 'assignment')
REQUEST_KEYS = frozenset('schema idempotency_key receipt_id work_ref axis source parent_work_ref evidence_refs observation'.split())
OBSERVATION_KEYS = frozenset('project_id previous_registration_record_digest new_project_binding new_binding_digest document_refs acceptance_refs input_reception_refs origin_authority_ref authority_ref source_use_ref grant_ref'.split())
RECORD_KEYS = frozenset('schema idempotency_key request_digest store_revision previous_registration_record_digest request bundle provenance record_digest'.split())
PROVENANCE_KEYS = frozenset('origin_authority_ref authority_ref source_use_ref grant_ref input_reception_refs document_records acceptance_records'.split())
AUTHORITY_KEYS = frozenset('schema root project_id origin_authority_ref author_id receiver_id controller_id controller_binding purpose'.split())
SOURCE_USE_KEYS = frozenset('schema decision receiver_id origin_authority_ref authority_ref source_head source_refs code_reception_ref allowed_operations document_refs acceptance_refs input_reception_refs'.split())
GRANT_KEYS = frozenset('schema decision receiver_id origin_authority_ref authority_ref source_use_ref expected_config_digest expected_revision request_preimage change_review_refs'.split())
PROOF_KEYS = frozenset('subject_digest controller_id actor_id scope_complete issuer_authority_ref origin_authority_ref source_use_ref grant_ref'.split())

def _file_ref(value):
    """纯值形 FileRef；canonical/reparse/原字节留 apply 的 read_bytes。"""
    _mapping(value, {'path', 'sha256'})
    path = _text(value['path'])
    if not PureWindowsPath(path).is_absolute():
        raise ConfigError('type_invalid')
    _digest(value['sha256'])
    return {'path': path, 'sha256': value['sha256']}

def _file_set(value):
    _mapping(value, frozenset(DOCUMENT_KINDS))
    return {kind: _file_ref(value[kind]) for kind in DOCUMENT_KINDS}

def _file_ref_list(value):
    if not isinstance(value, list) or not value:
        raise ConfigError('type_invalid')
    refs = [_file_ref(item) for item in value]
    keys = [(ref['path'], ref['sha256']) for ref in refs]
    if len(set(keys)) != len(keys):
        raise ConfigError('identity_conflict')
    return refs

def _read_json(ref):
    """复用 G owner 的严格读取（拒重复键/NaN，read_ref 核原字节与 reparse）。"""
    try:
        return goal_authorization._read_json(ref)
    except (ValueError, OSError) as error:
        raise ConfigError('source_ref_invalid') from error

def _validate_observation(value):
    _mapping(value, OBSERVATION_KEYS)
    body = value['new_project_binding']
    code = exact_field_code(body, _BINDING_KEYS)
    if code is not None:
        raise ConfigError(code)
    digest = _digest(value['new_binding_digest'])
    if digest != canonical_digest(body):
        raise ConfigError('digest_invalid')
    return {
        'project_id': _text(value['project_id']),
        'previous_registration_record_digest': _digest(value['previous_registration_record_digest']),
        'new_project_binding': copy.deepcopy(body), 'new_binding_digest': digest,
        'document_refs': _file_set(value['document_refs']),
        'acceptance_refs': _file_ref_list(value['acceptance_refs']),
        'input_reception_refs': _file_set(value['input_reception_refs']),
        'origin_authority_ref': _file_ref(value['origin_authority_ref']),
        'authority_ref': _file_ref(value['authority_ref']),
        'source_use_ref': _file_ref(value['source_use_ref']),
        'grant_ref': _file_ref(value['grant_ref'])}

def validate_request(request):
    """校验并归一化请求；ref 仅值形，活体 canonical/reparse 留 apply 重读。"""
    _mapping(request, REQUEST_KEYS)
    if request['schema'] != REQUEST_SCHEMA:
        raise ConfigError('schema_unknown')
    if request['axis'] != AXIS or request['parent_work_ref'] is not None:
        raise ConfigError('type_invalid')
    for key in ('idempotency_key', 'receipt_id', 'work_ref', 'source'):
        _text(request[key])
    observation = _validate_observation(request['observation'])
    if request['work_ref'] != 'project:' + observation['project_id'] + ':binding':
        raise ConfigError('type_invalid')
    refs = request['evidence_refs']
    evidence = [] if not refs else _file_ref_list(refs)
    return {
        'schema': REQUEST_SCHEMA, 'idempotency_key': request['idempotency_key'],
        'receipt_id': request['receipt_id'], 'work_ref': request['work_ref'],
        'axis': AXIS, 'source': request['source'], 'parent_work_ref': None,
        'evidence_refs': evidence, 'observation': observation}

def _initial_row(record):
    """纯形复核 C1 初配行：只核 head 选链所需完整性，不触碰文件系统。"""
    _mapping(record, binding.RECORD_KEYS)
    body = {key: value for key, value in record.items() if key != 'record_digest'}
    _mapping(record['request'], binding.REQUEST_KEYS)
    if (record['schema'] != INITIAL_RECORD_SCHEMA
            or not isinstance(record['bundle'], dict)
            or record['record_digest'] != canonical_digest(body)
            or record['request_digest'] != canonical_digest(record['request'])
            or record['bundle'].get('binding_digest') != record['request']['binding_digest']
            or record['bundle'].get('project_id') != record['request']['project_id']
            or record['bundle'].get('store_revision') != record['store_revision']):
        raise ConfigError('binding_record_unverifiable')
    _revision(record['store_revision'])
    _mapping(record['provenance'], binding.PROVENANCE_KEYS)
    binding.require_consistent_bundle(record['bundle'])

def _validate_successor_record(record):
    _mapping(record, RECORD_KEYS)
    body = {key: value for key, value in record.items() if key != 'record_digest'}
    _revision(record['store_revision'])
    request = validate_request(record['request'])
    observation = request['observation']
    if (record['schema'] != RECORD_SCHEMA
            or record['record_digest'] != canonical_digest(body)
            or record['request_digest'] != canonical_digest(record['request'])
            or record['idempotency_key'] != request['idempotency_key']
            or record['previous_registration_record_digest']
            != observation['previous_registration_record_digest']):
        raise ConfigError('binding_record_unverifiable')
    bundle, provenance = record['bundle'], record['provenance']
    binding.require_consistent_bundle(bundle)
    if (bundle.get('store_revision') != record['store_revision']
            or bundle.get('binding_digest') != observation['new_binding_digest']
            or bundle.get('project_id') != observation['project_id']
            or bundle.get('project_binding') != observation['new_project_binding']):
        raise ConfigError('binding_record_unverifiable')
    _mapping(provenance, PROVENANCE_KEYS)
    for key in ('origin_authority_ref', 'authority_ref', 'source_use_ref', 'grant_ref'):
        if _file_ref(provenance[key]) != observation[key]:
            raise ConfigError('identity_conflict')
    if _file_set(provenance['input_reception_refs']) != observation['input_reception_refs']:
        raise ConfigError('identity_conflict')
    for key, count in (('document_records', len(DOCUMENT_KINDS)), ('acceptance_records', None)):
        rows = provenance[key]
        if not isinstance(rows, list) or not rows or (count is not None and len(rows) != count):
            raise ConfigError('type_invalid')
        for item in rows:
            _mapping(item, {'record_digest', 'store_revision'})
            _digest(item['record_digest'])
            _revision(item['store_revision'])

def validate_record(record):
    """双 schema 闭合：初配复用原 C1 键集/bundle，后继核自身完整闭集。"""
    if not isinstance(record, dict):
        raise ConfigError('type_invalid')
    schema = record.get('schema')
    if schema == INITIAL_RECORD_SCHEMA:
        return _initial_row(record)
    if schema != RECORD_SCHEMA:
        raise ConfigError('schema_unknown')
    return _validate_successor_record(record)

def _registry_rows(state):
    data = state.get('data') if isinstance(state, dict) else None
    if data is None:
        return []
    if not isinstance(data, dict):
        raise ConfigError('type_invalid')
    rows = data.get(COLLECTION)
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise ConfigError('type_invalid')
    for row in rows:
        validate_record(row)
    return rows

def _linear_chain(rows):
    if not rows:
        return None
    roots = [row for row in rows if row['schema'] == INITIAL_RECORD_SCHEMA]
    successors = [row for row in rows if row['schema'] == RECORD_SCHEMA]
    if len(roots) != 1 or len(roots) + len(successors) != len(rows):
        return None
    by_digest = {}
    for row in rows:
        if row['record_digest'] in by_digest:
            return None
        by_digest[row['record_digest']] = row
    next_of = {}
    for row in successors:
        previous = row['previous_registration_record_digest']
        if previous not in by_digest or previous in next_of:
            return None
        next_of[previous] = row
    chain, seen = [roots[0]], {roots[0]['record_digest']}
    while chain[-1]['record_digest'] in next_of:
        nxt = next_of[chain[-1]['record_digest']]
        if (nxt['record_digest'] in seen
                or nxt['store_revision'] <= chain[-1]['store_revision']):
            return None
        seen.add(nxt['record_digest'])
        chain.append(nxt)
    if len(chain) != len(rows):
        return None
    first = chain[0]['bundle']
    body = first.get('project_binding') or {}
    roots_pair = (body.get('project_root'), body.get('coordination_root'))
    for row in chain[1:]:
        bundle, other = row['bundle'], row['bundle'].get('project_binding') or {}
        if (bundle.get('store_identity') != first.get('store_identity')
                or bundle.get('project_id') != first.get('project_id')
                or (other.get('project_root'), other.get('coordination_root')) != roots_pair):
            return None
    digests = [row['bundle']['binding_digest'] for row in chain]
    return chain if len(set(digests)) == len(digests) else None

def project_binding_head(state):
    """纯函数：从同一 loaded state 选唯一有效 head，返回四键或 None，无 IO。"""
    try:
        chain = _linear_chain(_registry_rows(state))
    except (ConfigError, ValueError, KeyError, TypeError):
        return None
    if chain is None:
        return None
    head = chain[-1]
    return {
        'project_id': head['bundle']['project_id'],
        'binding_digest': head['bundle']['binding_digest'],
        'registration_record_digest': head['record_digest'],
        'registered_revision': head['store_revision']}

def _load_origin(ref):
    try:
        return goal_authorization._load_authority(ref)
    except (ValueError, OSError) as error:
        raise ConfigError('binding_successor_unapproved') from error

def _require_direct_json(ref, directory):
    try:
        goal_authorization._require_grant_location(ref, directory)
    except (ValueError, KeyError, TypeError):
        raise ConfigError('binding_successor_unapproved')

def _controller_binding(value):
    try:
        return goal_authorization._controller_binding(value)
    except (ValueError, OSError) as error:
        raise ConfigError('binding_successor_unapproved') from error

def _load_authority(ref, observation, origin, store):
    _require_direct_json(ref, origin['grant_directory'])
    document = _read_json(ref)
    _mapping(document, AUTHORITY_KEYS)
    root = canonical_absolute(store.root)
    if (document['schema'] != AUTHORITY_SCHEMA
            or document['purpose'] != 'same_store_binding_successor'
            or canonical_absolute(_text(document['root'])) != root
            or canonical_absolute(origin['root']) != root
            or origin['author_id'] == origin['receiver_id']):
        raise ConfigError('binding_successor_unapproved')
    for key in ('project_id', 'author_id', 'receiver_id', 'controller_id'):
        _text(document[key])
    if (_file_ref(document['origin_authority_ref']) != observation['origin_authority_ref']
            or document['project_id'] != observation['project_id']
            or document['project_id'] != origin['project_id']
            or document['author_id'] == document['receiver_id']
            or ref == observation['origin_authority_ref']):
        raise ConfigError('binding_successor_unapproved')
    return {
        'root': root, 'project_id': document['project_id'],
        'author_id': document['author_id'], 'receiver_id': document['receiver_id'],
        'controller_id': document['controller_id'],
        'controller_binding': _controller_binding(document['controller_binding'])}

def _load_source_use(observation, authority, directory):
    _require_direct_json(observation['source_use_ref'], directory)
    document = _read_json(observation['source_use_ref'])
    _mapping(document, SOURCE_USE_KEYS)
    if (document['schema'] != SOURCE_USE_SCHEMA
            or document['decision'] != SOURCE_USE_DECISION
            or document['receiver_id'] != authority['receiver_id']
            or _text(document['source_head']) is None
            or _file_ref(document['origin_authority_ref']) != observation['origin_authority_ref']
            or _file_ref(document['authority_ref']) != observation['authority_ref']
            or document['allowed_operations'] != ['supersede_binding']
            or _file_set(document['document_refs']) != observation['document_refs']
            or _file_set(document['input_reception_refs']) != observation['input_reception_refs']
            or _file_ref_list(document['acceptance_refs']) != observation['acceptance_refs']):
        raise ConfigError('binding_successor_unapproved')
    forbidden = {canonical_absolute(observation['source_use_ref']['path']),
                 canonical_absolute(observation['grant_ref']['path'])}
    refs, admitted = document['source_refs'], {}
    if not isinstance(refs, list) or not refs:
        raise ConfigError('binding_successor_unapproved')
    for item in refs:
        ref = _file_ref(item)
        identity = canonical_absolute(ref['path'])
        if identity in forbidden or identity in admitted:
            raise ConfigError('binding_successor_unapproved')
        admitted[identity] = ref['sha256']
        binding.read_bytes(ref)
    binding.read_bytes(_file_ref(document['code_reception_ref']))
    return admitted

def _load_grant(observation, request, origin, authority, state):
    _require_direct_json(observation['grant_ref'], origin['grant_directory'])
    document = _read_json(observation['grant_ref'])
    _mapping(document, GRANT_KEYS)
    if (document['schema'] != GRANT_SCHEMA or document['decision'] != GRANT_DECISION
            or document['receiver_id'] != authority['receiver_id']
            or _file_ref(document['origin_authority_ref']) != observation['origin_authority_ref']
            or _file_ref(document['authority_ref']) != observation['authority_ref']
            or _file_ref(document['source_use_ref']) != observation['source_use_ref']
            or document['expected_config_digest'] != state['config_digest']
            or document['expected_revision'] != state['revision']):
        raise ConfigError('binding_successor_unapproved')
    _digest(document['expected_config_digest'])
    _revision(document['expected_revision'])
    preimage = copy.deepcopy(request)
    del preimage['observation']['grant_ref']
    reviews = document['change_review_refs']
    if (document['request_preimage'] != preimage
            or not isinstance(reviews, list) or not reviews):
        raise ConfigError('binding_successor_unapproved')
    for review in reviews:
        binding.read_bytes(_file_ref(review))

def _resolve_carriers(state, observation, next_revision):
    owner, data = observation['new_project_binding'], state.get('data') or {}
    registry = data.get('immutable_documents')
    if not isinstance(registry, dict):
        raise ConfigError('binding_successor_unapproved')
    documents, records = {}, []
    for kind, array, field in store_project_binding._PREPARED:
        rows = registry.get(array)
        found = [row for row in rows if isinstance(row, dict)
                 and row.get('document_digest') == owner.get(field)] \
            if isinstance(rows, list) else []
        if len(found) != 1:
            raise ConfigError('binding_successor_unapproved')
        documents[kind] = copy.deepcopy(found[0]['document'])
        if _read_json(observation['document_refs'][kind]) != documents[kind]:
            raise ConfigError('binding_successor_unapproved')
        records.append({'record_digest': found[0]['record_digest'],
                        'store_revision': found[0]['store_revision']})
    try:
        evidence, acceptance_records = store_project_binding._acceptance_records(
            data, documents['assignment'])
    except ConfigError as error:
        raise ConfigError('binding_successor_unapproved') from error
    by_id = {doc.get('evidence_id'): doc for doc in evidence}
    for ref in observation['acceptance_refs']:
        document = _read_json(ref)
        if by_id.get(document.get('evidence_id')) != document:
            raise ConfigError('binding_successor_unapproved')
    if len(by_id) != len(observation['acceptance_refs']):
        raise ConfigError('binding_successor_unapproved')
    if (any(record['store_revision'] >= next_revision for record in records)
            or any(record['store_revision'] >= records[2]['store_revision']
                   for record in acceptance_records)):
        raise ConfigError('binding_successor_unapproved')
    provenance = {
        'origin_authority_ref': observation['origin_authority_ref'],
        'authority_ref': observation['authority_ref'],
        'source_use_ref': observation['source_use_ref'],
        'grant_ref': observation['grant_ref'],
        'input_reception_refs': observation['input_reception_refs'],
        'document_records': records, 'acceptance_records': acceptance_records}
    return documents, evidence, provenance

def _transition_busy(state):
    from agent_coop.dispatch_block import writer_verdict
    try:
        return writer_verdict(state) != 'unbound'
    except (ValueError, OSError, KeyError, TypeError):
        return True

def _require_continuity(old, new):
    if (old.get('project_id') != new.get('project_id')
            or old.get('project_root') != new.get('project_root')
            or old.get('coordination_root') != new.get('coordination_root')):
        raise ConfigError('binding_successor_conflict')
    old_roots = old.get('registered_read_roots') or []
    new_roots = new.get('registered_read_roots')
    if not isinstance(new_roots, list) or new_roots[:len(old_roots)] != old_roots:
        raise ConfigError('binding_successor_conflict')
    for item in new_roots[len(old_roots):]:
        try:
            canonical_absolute(item['path'])
        except (ValueError, KeyError, TypeError):
            raise ConfigError('binding_successor_conflict')

def _subject(state, authority, observation, request):
    return {
        'axis': AXIS, 'root': authority['root'],
        'store_identity': state['config']['store_identity'],
        'project_id': observation['project_id'],
        'previous_registration_record_digest': observation['previous_registration_record_digest'],
        'new_binding_digest': observation['new_binding_digest'],
        'revision': state['revision'], 'config_digest': state['config_digest'],
        'request_digest': canonical_digest(request),
        'origin_authority_ref': observation['origin_authority_ref'],
        'authority_ref': observation['authority_ref'],
        'source_use_ref': observation['source_use_ref'],
        'grant_ref': observation['grant_ref']}

def _invoke(controller_check, authority, observation, subject, admitted):
    from agent_coop import resource_policy
    if not callable(controller_check):
        raise ConfigError('binding_successor_unapproved')
    try:
        actual = resource_policy.controller_binding(controller_check)
    except (ValueError, TypeError):
        raise ConfigError('binding_successor_unapproved')
    # 回调前：actual 的 canonical path/SHA 须仍是本次 SourceUse 冻结源集。
    if (actual != authority['controller_binding']
            or admitted.get(canonical_absolute(actual['path'])) != actual['sha256']):
        raise ConfigError('binding_successor_unapproved')
    proof = controller_check(AXIS, copy.deepcopy(subject))
    if (not isinstance(proof, dict) or set(proof) != PROOF_KEYS
            or proof['scope_complete'] is not True
            or proof['subject_digest'] != canonical_digest(subject)
            or proof['controller_id'] != authority['controller_id']
            or proof['actor_id'] != authority['receiver_id']
            or _file_ref(proof['issuer_authority_ref']) != observation['authority_ref']
            or _file_ref(proof['origin_authority_ref']) != observation['origin_authority_ref']
            or _file_ref(proof['source_use_ref']) != observation['source_use_ref']
            or _file_ref(proof['grant_ref']) != observation['grant_ref']):
        raise ConfigError('binding_successor_unapproved')
    return proof

def _build_record(request, observation, bundle, provenance, next_revision):
    record = {
        'schema': RECORD_SCHEMA, 'idempotency_key': request['idempotency_key'],
        'request_digest': canonical_digest(request), 'store_revision': next_revision,
        'previous_registration_record_digest': observation['previous_registration_record_digest'],
        'request': copy.deepcopy(request), 'bundle': bundle, 'provenance': provenance}
    record['record_digest'] = canonical_digest(record)
    return record

def apply_successor(state, next_revision, request, controller_check, *, store):
    """原 LC proceed 的 axis 钩子：返回冲突码或 None；成功时追加新注册行。

    LC same-key/digest/receipt/CAS 分类由原 store_lifecycle 先行，本函数只承接
    proceed；LC 信封仍由原 LC 在同一 CAS 追加，本模块不提交第二个事务。
    """
    raw = copy.deepcopy(request)
    observation = validate_request(copy.deepcopy(request))['observation']
    _revision(next_revision)
    config = state.get('config')
    if (not isinstance(config, dict)
            or canonical_digest(config) != state.get('config_digest')):
        raise ConfigError('binding_successor_unapproved')
    anchor = config.get('goal_authority_ref')
    if anchor is None or observation['origin_authority_ref'] != _file_ref(anchor):
        raise ConfigError('binding_successor_unapproved')
    origin = _load_origin(anchor)
    authority = _load_authority(observation['authority_ref'], observation, origin, store)
    if raw['source'] != authority['receiver_id']:
        raise ConfigError('binding_successor_unapproved')
    chain = _linear_chain(_registry_rows(state))
    if chain is None:
        raise ConfigError('binding_successor_unapproved')
    head = chain[-1]
    if head['bundle']['store_identity'] != config.get('store_identity'):
        raise ConfigError('binding_successor_unapproved')
    if observation['previous_registration_record_digest'] != head['record_digest']:
        return 'binding_predecessor_stale'
    if observation['new_binding_digest'] in {
            row['bundle']['binding_digest'] for row in chain}:
        return 'binding_successor_conflict'
    if _transition_busy(state):
        return 'binding_transition_busy'
    _require_continuity(head['bundle']['project_binding'], observation['new_project_binding'])
    admitted = _load_source_use(observation, authority, origin['grant_directory'])
    _load_grant(observation, raw, origin, authority, state)
    documents, acceptance, provenance = _resolve_carriers(state, observation, next_revision)
    bundle = binding.build_bundle(
        observation['new_project_binding'], documents, acceptance,
        store_identity=head['bundle']['store_identity'], store_revision=next_revision)
    binding.require_consistent_bundle(bundle)
    binding.require_configuration_set(documents, acceptance)
    binding._require_capability_baseline_supported(documents)
    _invoke(controller_check, authority, observation,
            _subject(state, authority, observation, raw), admitted)
    record = _build_record(raw, observation, bundle, provenance, next_revision)
    state.setdefault('data', {}).setdefault(COLLECTION, []).append(record)
    return None
