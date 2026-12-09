"""只读 owner：保留的原 stop/capture/contract 证据、预期 v2、可信 v1/v2 loader 与只读 readback。

范围：仅读取 Store 已收 LC/冻结文件，核原 stop/claim/release/native/两个 raw/permit/check/
author/head/input/source/project schema 与 orig argv/producer；构造预期 v2 值；严格加载已有
v1/v2 证据；只读 readback 复用 RLC 当前门。禁止写文件、开 Store 事务、Popen 或回调
materialize；历史 producer 只核 Root 已收 authorize/consume grant、SourceUse 与冻结 FileRef
原 SHA，不反射当前归档函数。writer（verification_recovery）显式依赖本 owner。
"""
import copy
import hashlib

from agent_coop import project_execution_contracts as contracts
from agent_coop import terminal_provenance as provenance
from agent_coop.authority_guard import ConfigError
from agent_coop.store import canonical_digest

OPERATION = contracts.VERIFICATION_RECOVERY_OPERATION
RESULT_SCHEMA = provenance.VERIFICATION_V2_SCHEMA
CAPTURE_READBACK_SCHEMA = 'root-public-capture-readback/1'
CAPTURE_READBACK_KEYS = frozenset({
    'schema', 'stop_record_digest', 'capture'})
CAPTURE_CONTRACT_SCHEMA = 'captured-verification-contract/1'
CAPTURE_CONTRACT_KEYS = frozenset({
    'schema', 'result_schema_ref', 'document_stream', 'artifact_streams'})
_ARTIFACT_STREAMS = frozenset({'stdout', 'stderr'})
_INHERITED_KEYS = frozenset({'action', 'previous_recovery_digest', 'grant_ref',
                             'verification_result_ref'})
_CONSUME_PREFIX = 'project-execution:recover-verification:consume:'


def verify_original_evidence(store, state, observation):
    """只读重核原 stop 全链与 capture/contract/stdout/schema；不含当前归档函数反射。"""
    from agent_coop import project_execution_read as reader, work_dispatch
    from agent_coop.pipeline_acceptance_contracts import validate_policy
    spec = reader.validated(observation['work_spec_ref'],
                            contracts.validate_work_spec, 'work_spec_invalid')
    if spec.get('execution_kind') != 'verification_command':
        raise ConfigError('verification_work_spec_mismatch')
    leaf = work_dispatch.read_registered_work(store, state, spec['work_ref'])
    if (leaf['registration_record']['record_digest']
            != observation['registration_record_digest']
            or leaf['work_spec_ref'] != observation['work_spec_ref']
            or leaf['pipeline_policy_ref'] != observation['policy_ref']):
        raise ConfigError('verification_registration_unproven')
    context = reader.permit_context(
        store, state, observation['permit_record_digest'], True)
    manifest = context['launch_manifest']
    if (context['work_ref'] != spec['work_ref']
            or canonical_digest(context['work_spec']) != canonical_digest(spec)
            or context['attempt_id'] != observation['attempt_id']
            or context['claim_id'] != observation['claim_id']
            or context['epoch'] != observation['epoch']
            or context['start_record_digest'] != observation['start_record_digest']
            or manifest['execution_kind'] != 'verification_command'
            or manifest['resolved_work_spec_ref'] != observation['work_spec_ref']
            or manifest.get('verification_check_id')
            != spec.get('verification_check_id')):
        raise ConfigError('verification_chain_unproven')
    permit_obs = reader.document(context['permit_record'])['observation']
    reserve = reader.execution_op(
        state, permit_obs['reservation_record_digest'], 'reserve')
    if (reader.document(reserve)['observation'].get('registration_record_digest')
            != observation['registration_record_digest']):
        raise ConfigError('verification_registration_unproven')
    claim = context['claim']
    if claim.get('occupancy') != 'released':
        raise ConfigError('verification_claim_unproven')
    policy = validate_policy(reader.read_json_ref(observation['policy_ref']))
    check = _check(policy, spec)
    stopped, snapshot, capture, native = _verify_stopped(
        store, state, observation, claim)
    if (stopped.get('producer_binding') != check['producer_binding']
            or snapshot['execution_root_ref'] != spec['execution_root_ref']):
        raise ConfigError('verification_producer_mismatch')
    from agent_coop import resource_policy
    for ref in snapshot['source_refs'] + snapshot['artifact_refs']:
        resource_policy.read_ref(ref)
    _verify_capture_ref(observation, capture)
    terminal = _verify_terminal(store, state, policy, observation, snapshot)
    contract = _capture_contract(reader.read_json_ref(
        observation['capture_contract_ref']))
    _verify_stdout(capture, contract)
    selected = _selected_capture_refs(capture, contract)
    _verify_compiled(policy, spec, manifest, check)
    return {'spec': spec, 'manifest': manifest, 'policy': policy,
            'check': check, 'terminal': terminal, 'snapshot': snapshot,
            'capture': capture, 'native': native, 'contract': contract,
            'selected': selected, 'observation': observation}


def verify_retained_authorization(store, request, observation):
    """只读核 Root 已收 authority/SourceUse/grant 与 archive Ref 域；无当前函数反射。"""
    from agent_coop import work_dispatch
    from agent_coop.paths import canonical_absolute
    authority = work_dispatch._load_authority(observation['authority_ref'])
    if canonical_absolute(store.root) != canonical_absolute(authority['root']):
        raise ConfigError('authority_root_mismatch')
    source = work_dispatch._load_source_use(
        observation['source_use_ref'], observation['authority_ref'], authority,
        OPERATION)
    archive = observation['archive_producer_binding']
    if not any(canonical_absolute(item['path']) == canonical_absolute(
                   archive['path']) and item['sha256'] == archive['sha256']
               for item in source['source_refs']):
        raise ConfigError('verification_source_ref_unproven')
    grant = work_dispatch._load_grant(
        observation['grant_ref'], observation['authority_ref'],
        observation['source_use_ref'], authority)
    preimage = copy.deepcopy(request)
    preimage['observation'].pop('grant_ref', None)
    if grant['request_preimage'] != preimage:
        raise ConfigError('verification_grant_preimage')
    return {'authority': authority, 'source': source, 'grant': grant}


def _check(policy, spec):
    check_id = spec.get('verification_check_id')
    matches = [item for item in policy['verification_checks']
               if item.get('check_id') == check_id]
    if len(matches) != 1:
        raise ConfigError('verification_check_unbound')
    return matches[0]


def _verify_stopped(store, state, observation, claim):
    from agent_coop import project_execution_custody as custody
    from agent_coop import project_execution_read as reader, reconciliation
    row = reader.signed_envelope(
        reader.by_digest(state, observation['execution_receipt_digest']))
    value = reader.document(row)
    stopped = reconstruct(row)['observation']
    if (value.get('axis') != 'project_execution'
            or not isinstance(stopped, dict)
            or stopped.get('operation') not in reader.STOP_OPERATIONS):
        raise ConfigError('verification_stop_unproven')
    if (stopped.get('permit_record_digest') != observation['permit_record_digest']
            or stopped.get('start_record_digest') != observation['start_record_digest']
            or stopped.get('claim_id') != observation['claim_id']
            or stopped.get('epoch') != observation['epoch']):
        raise ConfigError('verification_stop_unproven')
    capture = contracts._capture(stopped['capture'])
    if not custody.capture_complete(capture):
        raise ConfigError('capture_incomplete')
    custody.verify_raw(capture)
    native = reader.read_native_stop(
        store, observation['execution_receipt_digest'])
    if type(native.get('exit_code')) is not int or native['exit_code'] != 0:
        raise ConfigError('verification_exit_unproven')
    if not reconciliation.qualified_release_pair(state, claim):
        raise ConfigError('verification_release_unproven')
    release_row = reader.signed_envelope(reader.by_digest(
        state, observation['release_record_digest']))
    release = reconstruct(release_row)['observation']
    if (release.get('operation') != 'release'
            or release.get('execution_receipt_digest')
            != observation['execution_receipt_digest']
            or release.get('claim_id') != observation['claim_id']
            or release.get('epoch') != observation['epoch']
            or release.get('attempt_id') != observation['attempt_id']
            or release.get('reason') != 'original_process_stopped'):
        raise ConfigError('verification_release_unproven')
    snapshot = provenance.validate_snapshot(stopped['execution_snapshot'])
    return stopped, snapshot, capture, native


def _verify_capture_ref(observation, capture):
    from agent_coop import project_execution_read as reader
    document = reader.read_json_ref(observation['capture_ref'])
    if (not isinstance(document, dict)
            or set(document) != CAPTURE_READBACK_KEYS
            or document.get('schema') != CAPTURE_READBACK_SCHEMA
            or document.get('stop_record_digest')
            != observation['execution_receipt_digest']
            or not provenance.is_digest(document.get('stop_record_digest'))
            or document.get('capture') != capture):
        raise ConfigError('verification_capture_ref_mismatch')


def _verify_terminal(store, state, policy, observation, snapshot):
    from agent_coop import pipeline_runtime, project_execution_read as reader
    terminal = pipeline_runtime._author_terminal(state, policy)
    document = terminal.get('document')
    if (not isinstance(document, dict)
            or terminal['record_digest'] != observation['author_terminal_digest']
            or document.get('authority_scope') != 'pipeline_execution'
            or document.get('head_identity') != snapshot['head_identity']
            or document.get('input_digest') != snapshot['input_digest']
            or not provenance.is_digest(document.get('subject_sha256'))):
        raise ConfigError('verification_terminal_unproven')
    receipt = reader.read_execution_receipt(
        store, contracts._digest(document.get('execution_receipt_digest')))
    author = reader.document(receipt)['observation']
    author_snapshot = provenance.validate_snapshot(author['execution_snapshot'])
    if (author_snapshot['head_identity'] != snapshot['head_identity']
            or author_snapshot['input_digest'] != snapshot['input_digest']
            or document['subject_sha256']
            != provenance.subject_from_snapshot(author_snapshot)):
        raise ConfigError('verification_terminal_unproven')
    return terminal


def _capture_contract(value):
    if not isinstance(value, dict) or set(value) != CAPTURE_CONTRACT_KEYS:
        raise ConfigError('capture_contract_invalid')
    if (value['schema'] != CAPTURE_CONTRACT_SCHEMA
            or value['document_stream'] != 'stdout'):
        raise ConfigError('capture_contract_invalid')
    streams = value['artifact_streams']
    if (not isinstance(streams, list) or not streams
            or len(set(streams)) != len(streams)
            or any(item not in _ARTIFACT_STREAMS for item in streams)):
        raise ConfigError('capture_contract_invalid')
    return {'schema': CAPTURE_CONTRACT_SCHEMA,
            'result_schema_ref': contracts._ref(value['result_schema_ref']),
            'document_stream': 'stdout', 'artifact_streams': list(streams)}


def _verify_stdout(capture, contract):
    from agent_coop import output_schema, resource_policy
    raw = resource_policy.read_ref(capture['stdout_ref'])
    if hashlib.sha256(raw).hexdigest() != capture['stdout_sha256']:
        raise ConfigError('verification_stdout_hash')
    try:
        value = output_schema.strict_json(raw.decode('utf-8'))
    except UnicodeDecodeError as error:
        raise ConfigError('verification_stdout_encoding') from error
    if not isinstance(value, dict):
        raise ConfigError('verification_stdout_object')
    try:
        schema = output_schema.validate_schema(output_schema.strict_json(
            resource_policy.read_ref(
                contract['result_schema_ref']).decode('utf-8')))
    except UnicodeDecodeError as error:
        raise ConfigError('verification_schema_encoding') from error
    import jsonschema
    try:
        jsonschema.Draft7Validator(schema).validate(value)
    except jsonschema.exceptions.ValidationError as error:
        raise ConfigError('verification_stdout_invalid') from error


def _selected_capture_refs(capture, contract):
    refs = [contracts._ref(capture[stream + '_ref'])
            for stream in contract['artifact_streams']]
    if not refs:
        raise ConfigError('verification_capture_missing')
    return refs


def _verify_compiled(policy, spec, manifest, check):
    from agent_coop import profile_launch_runtime
    compiled = profile_launch_runtime.compile_verification(
        policy, spec, argv=manifest['argv'],
        environment=profile_launch_runtime.environment_from_spec(
            manifest['environment_spec_ref']),
        host_interpreter_ref=manifest['host_interpreter_ref'])
    if (not isinstance(compiled, dict)
            or compiled.get('command_digest') != check['command_digest']
            or compiled.get('producer_binding') != check['producer_binding']):
        raise ConfigError('verification_policy_mismatch')


def expected_result(evidence, authorize_digest, observation):
    result = {
        'schema': RESULT_SCHEMA, 'check_id': evidence['check']['check_id'],
        'delivery_record_digest': evidence['terminal']['record_digest'],
        'subject_sha256': evidence['terminal']['document']['subject_sha256'],
        'input_digest': evidence['terminal']['document']['input_digest'],
        'source_refs': copy.deepcopy(evidence['snapshot']['source_refs']),
        'command_digest': evidence['check']['command_digest'],
        'process_receipt_digest': observation['execution_receipt_digest'],
        'exit_code': evidence['native']['exit_code'],
        'artifact_refs': copy.deepcopy(evidence['snapshot']['artifact_refs']),
        'producer_binding': copy.deepcopy(evidence['check']['producer_binding']),
        'capture_result_refs': copy.deepcopy(evidence['selected']),
        'capture_contract_ref': contracts._ref(
            observation['capture_contract_ref']),
        'archive_producer_binding': copy.deepcopy(
            observation['archive_producer_binding']),
        'authorization_record_digest': authorize_digest}
    return provenance.validate_verification_v2(result)


def read_verification_evidence(store, refs, policy, terminal):
    """严格 loader：v1 保原 M 整 set 门；v2 全重核；混合逐项 unique/complete。"""
    from agent_coop import pipeline_runtime, project_execution_read as reader
    from agent_coop.pipeline_acceptance_contracts import validate_policy
    policy = validate_policy(policy)
    state = store.read()
    managed = pipeline_runtime._author_terminal(state, policy)
    if (not isinstance(terminal, dict)
            or terminal.get('record_digest') != managed['record_digest']):
        raise ConfigError('caller_terminal_untrusted')
    if not isinstance(refs, list) or not refs:
        raise ConfigError('verification_refs_missing')
    loaded = []
    for ref in refs:
        value = reader.read_json_ref(ref)
        kind = ('v2' if isinstance(value, dict)
                and value.get('schema') == RESULT_SCHEMA else 'v1')
        loaded.append((kind, contracts._ref(ref), value))
    if all(kind == 'v1' for kind, _ref, _value in loaded):
        return pipeline_runtime.read_verification_evidence(
            store, refs, policy, terminal)
    by_check = {}
    for kind, ref, value in loaded:
        if kind == 'v2':
            result = provenance.validate_verification_v2(value)
            verify_v2(store, state, result, ref, policy, managed)
        else:
            result = provenance.validate_verification(value)
            pipeline_runtime._verify_result(store, state, result, policy, managed)
        if result['check_id'] in by_check:
            raise ConfigError('verification_duplicate')
        by_check[result['check_id']] = result
    expected = {item['check_id'] for item in policy['verification_checks']}
    if set(by_check) != expected:
        raise ConfigError('verification_incomplete')
    return [copy.deepcopy(by_check[item['check_id']])
            for item in policy['verification_checks']]


def verify_v2(store, state, result, ref, policy, terminal):
    """v2 全重核：check/terminal/唯一 consume/历史 grant+SourceUse/原证据/预期值。"""
    from agent_coop import project_execution_read as reader
    matches = [item for item in policy['verification_checks']
               if item['check_id'] == result['check_id']]
    if len(matches) != 1:
        raise ConfigError('verification_policy_mismatch')
    check = matches[0]
    document = terminal['document']
    if (result['command_digest'] != check['command_digest']
            or result['producer_binding'] != check['producer_binding']
            or result['delivery_record_digest'] != terminal['record_digest']
            or result['subject_sha256'] != document.get('subject_sha256')
            or result['input_digest'] != document.get('input_digest')):
        raise ConfigError('verification_binding_mismatch')
    authorize_row = reader.signed_envelope(reader.by_digest(
        state, result['authorization_record_digest']))
    authorize_request = reconstruct(authorize_row)
    observation = authorize_request['observation']
    if observation['operation'] != OPERATION or observation['action'] != 'authorize':
        raise ConfigError('verification_authorize_unproven')
    consume = unique_consume(state, authorize_row['record_digest'], ref)
    verify_inherited(observation, consume['observation'])
    retained = verify_retained_authorization(store, authorize_request, observation)
    if retained['grant']['expected_revision'] != authorize_row['store_revision'] - 1:
        raise ConfigError('verification_grant_revision')
    used = verify_retained_authorization(
        store, consume['request'], consume['observation'])
    if used['grant']['expected_revision'] != consume['row']['store_revision'] - 1:
        raise ConfigError('verification_grant_revision')
    evidence = verify_original_evidence(store, state, observation)
    if canonical_digest(evidence['policy']) != canonical_digest(policy):
        raise ConfigError('verification_policy_mismatch')
    expected = expected_result(evidence, authorize_row['record_digest'], observation)
    if canonical_digest(expected) != canonical_digest(result):
        raise ConfigError('verification_result_mismatch')


def unique_consume(state, authorize_digest, ref):
    from agent_coop import project_execution_read as reader
    found = []
    for row in reader.envelopes(state):
        document = row.get('document') if isinstance(row, dict) else None
        observation = document.get('observation') if isinstance(document, dict) else None
        if (isinstance(observation, dict)
                and document.get('axis') == 'project_execution'
                and observation.get('operation') == OPERATION
                and observation.get('action') == 'consume'
                and observation.get('previous_recovery_digest') == authorize_digest):
            found.append(row)
    if len(found) != 1:
        raise ConfigError('verification_consume_unproven')
    row = reader.signed_envelope(found[0])
    request = reconstruct(row)
    key = _CONSUME_PREFIX + authorize_digest
    if request['idempotency_key'] != key or request['receipt_id'] != key:
        raise ConfigError('verification_consume_key')
    observation = request['observation']
    if not same_ref(observation['verification_result_ref'], ref):
        raise ConfigError('verification_result_ref_mismatch')
    return {'request': request, 'observation': observation, 'row': row}


def verify_inherited(authorize_obs, consume_obs):
    for key in authorize_obs:
        if key in _INHERITED_KEYS:
            continue
        if consume_obs.get(key) != authorize_obs[key]:
            raise ConfigError('verification_consume_mismatch')
    if consume_obs.get('grant_ref') == authorize_obs.get('grant_ref'):
        raise ConfigError('verification_consume_grant_replay')


def same_ref(left, right):
    from agent_coop.paths import canonical_absolute
    try:
        first, second = contracts._ref(left), contracts._ref(right)
    except (ConfigError, TypeError):
        return False
    return (canonical_absolute(first['path']) == canonical_absolute(second['path'])
            and first['sha256'] == second['sha256'])


def reconstruct(row):
    from agent_coop import project_execution_read as reader
    document = reader.document(row)
    request = {'schema': contracts.EXECUTION_SCHEMA,
               'idempotency_key': row['idempotency_key'], **document}
    normalized = contracts.validate_execution_request(request)
    if canonical_digest(normalized) != row.get('request_digest'):
        raise ConfigError('verification_authorize_unproven')
    return normalized


def readback_current(store, *, policy_ref, verification_refs,
                     acceptance_record_digest):
    """public 小 wrapper：真实只读验收实现在已准 RLC owner。"""
    from agent_coop import pipeline_acceptance_lifecycle as lifecycle
    return lifecycle.readback_current(
        store, policy_ref=policy_ref, verification_refs=verification_refs,
        acceptance_record_digest=acceptance_record_digest)


__all__ = ['OPERATION', 'RESULT_SCHEMA', 'CAPTURE_READBACK_SCHEMA',
           'CAPTURE_READBACK_KEYS', 'CAPTURE_CONTRACT_SCHEMA',
           'verify_original_evidence', 'verify_retained_authorization',
           'expected_result', 'read_verification_evidence',
           'verify_v2', 'unique_consume', 'verify_inherited', 'same_ref',
           'reconstruct', 'readback_current']
