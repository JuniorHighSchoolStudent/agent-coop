"""v2 terminal 来源绑定（receipt/permit/manifest）与受管信封写入。"""
import copy
import hashlib
import json
from pathlib import Path

from agent_coop import adapters
from agent_coop import store_terminal
from agent_coop import terminal_provenance as prov
from agent_coop.authority_guard import ConfigError
from agent_coop.store import canonical_digest
from agent_coop.store_transactions import classify_managed_write
from agent_coop.work_fact import apply_fact

READ_KEYS = ('tool', 'owner_path', 'owner', 'revision', 'sha256', 'category')

def _v2_subject(store, seal, observation, work_spec, snapshot):
    from agent_coop import project_execution
    try:
        _, stage = prov.required_categories(work_spec)
        if stage == 'author':
            return (None if seal['subject_sha256']
                    == prov.subject_from_snapshot(snapshot) else 'subject_unbound')
        origin = project_execution.review_origin(
            store, observation['permit_record_digest'])
        author = origin['terminal']['document']
        source = prov.validate_snapshot(
            origin['execution_receipt']['document']['observation']
            ['execution_snapshot'])
        common = prov.candidate_refs(source)
    except ValueError as exc:
        return store_terminal._reason(exc, 'review_origin_unproven')
    except Exception:
        return 'review_origin_unproven'
    group = [item['ref'] for item in work_spec['input_refs']
             if item['category'] == 'candidate_source']
    if not prov.same_refs(group, common):
        return 'review_candidate_mismatch'
    if not prov.same_refs(snapshot['source_refs'], common):
        return 'review_source_mismatch'
    if (seal['subject_sha256'] != author.get('subject_sha256')
            or seal['head_identity'] != author.get('head_identity')
            or seal['input_digest'] != author.get('input_digest')):
        return 'review_origin_mismatch'
    if author.get('subject_sha256') != prov.subject_from_snapshot(source):
        return 'author_subject_unbound'
    return None

def _v2_reads(work_spec, seal, parsed, raw, package_ref, cwd):
    try:
        categories, _ = prov.required_categories(work_spec)
        expected = prov.build_required_reads(work_spec, categories)
        wanted = sorted(tuple(item[key] for key in READ_KEYS)
                        for item in expected)
        actual = sorted(tuple(item[key] for key in READ_KEYS)
                        for item in seal['required_reads'])
    except (ValueError, KeyError, TypeError) as exc:
        return None, None, None, store_terminal._reason(
            exc, 'required_read_mismatch')
    if actual != wanted:
        return None, None, None, 'required_read_mismatch'
    return adapters.prove_required_reads_v2(
        seal['profile'], raw, parsed, expected, cwd=cwd, package_ref=package_ref)

def v2_launch(store, request):
    from agent_coop import project_execution, resource_policy
    log_text = request['log_dir']
    if not Path(log_text).is_absolute():
        return None, 'provenance_invalid'
    seal, code = prov.load_seal(Path(log_text) / prov.SEAL_NAME)
    if code is not None or seal is None:
        return None, code or 'capture_missing'
    try:
        prov.validate_seal_v2(seal)
    except ValueError as exc:
        return None, store_terminal._reason(exc, 'seal_invalid')
    if request['work_ref'] != seal['work_ref']:
        return None, 'work_ref_mismatch'
    try:
        receipt = project_execution.read_execution_receipt(
            store, seal['execution_receipt_digest'])
        observation = receipt['document']['observation']
        permit = project_execution.read_permit(
            store, observation['permit_record_digest'])
    except Exception:
        return None, 'process_receipt_missing'
    captures = observation.get('capture')
    try:
        prov.validate_capture(captures)
    except ValueError as exc:
        return None, store_terminal._reason(exc, 'capture_invalid')
    for key in ('stdout', 'stderr'):
        try:
            data = resource_policy.read_ref(captures[key + '_ref'])
        except (OSError, ValueError, TypeError):
            return None, key + '_capture_missing'
        if hashlib.sha256(data).hexdigest() != captures[key + '_sha256']:
            return None, key + '_hash_mismatch'
    manifest, work_spec = permit['launch_manifest'], permit['work_spec']
    if (manifest['session_id'] != seal['session_id']
            or manifest['resolved_profile_digest'] != seal['launch_profile_digest']
            or manifest['prompt_ref'] != seal['prompt_ref']
            or manifest['cwd'] != seal['cwd']
            or manifest['input_bundle_ref'] != work_spec['input_bundle_ref']
            or seal['execution_root_ref'] != work_spec['execution_root_ref']
            or observation.get('attempt_id') != seal['attempt_id']
            or seal['config_digest'] != store.read()['config_digest']
            or seal['producer_binding'] != work_spec.get('handler_ref')):
        return None, 'seal_manifest_mismatch'
    producer = (project_execution.record_original_reconcile
                if observation.get('operation') == 'reconcile'
                else project_execution.record_original_stop)
    try:
        expected = resource_policy.controller_binding(producer)
    except (OSError, TypeError, ValueError):
        return None, 'process_producer_unproven'
    if observation.get('producer_binding') != expected:
        return None, 'process_producer_mismatch'
    pin, code = adapters.profile_pin(seal.get('profile'), 'profile_invalid')
    if code is not None or not adapters.same_profile_pin(pin, seal['profile']):
        return None, 'profile_invalid'
    try:
        prompt = resource_policy.read_ref(seal['prompt_ref'])
        bundle = json.loads(resource_policy.read_ref(work_spec['input_bundle_ref']))
        snapshot = prov.validate_snapshot(observation.get('execution_snapshot'))
    except (OSError, ValueError, TypeError) as exc:
        return None, store_terminal._reason(exc, 'input_unavailable')
    if hashlib.sha256(prompt).hexdigest() != seal['prompt_sha256']:
        return None, 'prompt_hash_mismatch'
    if canonical_digest(bundle) != seal['input_digest']:
        return None, 'input_hash_mismatch'
    if (snapshot['execution_root_ref'] != seal['execution_root_ref']
            or snapshot['input_digest'] != seal['input_digest']
            or snapshot['head_identity'] != seal['head_identity']):
        return None, 'snapshot_mismatch'
    code = _v2_subject(store, seal, observation, work_spec, snapshot)
    if code is not None:
        return None, code
    return {'seal': seal, 'receipt': receipt, 'capture': captures,
            'work_spec': work_spec, 'manifest': manifest}, None

def prepare_v2(store, request):
    """typed-terminal-request/2：复核 capture 后装配 v2 终态文档。"""
    from agent_coop import resource_policy
    launch, code = store_terminal._v2_launch(store, request)
    if code is not None:
        return None, code
    seal, receipt = launch['seal'], launch['receipt']
    captures, work_spec = launch['capture'], launch['work_spec']
    raw = resource_policy.read_ref(captures['stdout_ref'])
    try:
        parsed = adapters.parse(
            seal['profile'], raw.decode('utf-8'), seal['session_id'])
    except (OSError, ValueError, TypeError):
        return None, 'capture_invalid'
    final = parsed.get('raw_text')
    if parsed.get('session_id') != seal['session_id']:
        return None, 'session_mismatch'
    if (not isinstance(final, str)
            or hashlib.sha256(final.encode('utf-8')).hexdigest()
            != seal['seal_final_sha256']):
        return None, 'final_hash_mismatch'
    try:
        package_ref = launch['manifest']['artifact_refs']['package']
    except (KeyError, TypeError):
        return None, 'required_read_unproven'
    values, proofs, coverage, code = _v2_reads(work_spec, seal, parsed, raw,
                                              package_ref, seal['cwd'])
    if code is not None:
        return None, code
    final_digest = hashlib.sha256(final.encode('utf-8')).hexdigest()
    return {'seal': seal, 'process_receipt_id': seal['execution_receipt_digest'],
            'authority_scope': 'pipeline_execution', 'execution_receipt': receipt,
            'document': store_terminal._document(
                seal, seal['execution_receipt_digest'], final_digest,
                values, coverage, seal['input_digest'], seal['profile'],
                'pipeline_execution', proofs, package_ref)}, None

def _load_rows(state):
    data = state.get('data')
    if not isinstance(data, dict):
        raise ConfigError('type_invalid')
    rows = data.get(store_terminal.COLLECTION, [])
    if not isinstance(rows, list):
        raise ConfigError('type_invalid')
    by_key, by_id = {}, {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('document'), dict):
            raise ConfigError('type_invalid')
        body = {key: value for key, value in row.items()
                if key != 'record_digest'}
        if row.get('record_digest') != canonical_digest(body):
            raise ConfigError('digest_invalid')
        key = row.get('idempotency_key')
        receipt_id = row['document'].get('receipt_id')
        if not store_terminal._text(key) or not store_terminal._text(receipt_id):
            raise ConfigError('type_invalid')
        if key in by_key or receipt_id in by_id:
            raise ConfigError('identity_conflict')
        by_key[key] = row
        by_id[receipt_id] = row
    return data, rows, by_key, by_id

def apply_v2(state, next_revision, request, prepared, request_digest,
             expected_revision):
    scope = prepared.get('authority_scope', 'stage_store')
    if (scope == 'stage_store'
            and state['config'].get('authority_scope') != 'stage_store'):
        return False, store_terminal._result(
            'rejected', 'production_authority_unproven', None, request_digest,
            state['revision'])
    if scope != 'stage_store':
        observation = prepared['execution_receipt']['document'].get('observation')
        code = (None if isinstance(observation, dict)
                and observation.get('operation') in ('stop', 'reconcile')
                else 'process_receipt_invalid')
    else:
        code = store_terminal._check_process(state, prepared['seal'])
    if code is not None:
        return False, store_terminal._result(
            'rejected', code, None, request_digest, state['revision'])
    data, rows, by_key, by_id = _load_rows(state)
    schema = (store_terminal.ENVELOPE_SCHEMA_V2 if scope != 'stage_store'
              else store_terminal.ENVELOPE_SCHEMA)
    idem = by_key.get(request['idempotency_key'])
    identity = by_id.get(prepared['document']['receipt_id'])
    proposed = None
    if identity is not None:
        proposed = canonical_digest({
            'schema': schema, 'idempotency_key': identity['idempotency_key'],
            'request_digest': identity['request_digest'],
            'store_revision': identity['store_revision'],
            'document': prepared['document']})
    kind = classify_managed_write(
        idempotency_match=idem, identity_match=identity,
        request_digest=request_digest, proposed_record_digest=proposed,
        expected_revision=expected_revision, loaded_revision=state['revision'])
    outcome = kind['outcome']
    if outcome == 'revision_conflict':
        return False, store_terminal._result(
            'conflict', kind['code'], None, request_digest, state['revision'])
    if outcome in ('replay', 'content_replay'):
        stored = idem if outcome == 'replay' else identity
        return False, store_terminal._result(
            'idempotent', kind['code'], stored['record_digest'],
            stored['request_digest'], stored['store_revision'])
    if outcome in ('digest_conflict', 'identity_conflict'):
        stored = idem if outcome == 'digest_conflict' else identity
        return False, store_terminal._result(
            'conflict', kind['code'], stored['record_digest'], request_digest,
            state['revision'])
    if outcome != 'proceed':
        return False, store_terminal._result(
            'rejected', kind['code'], None, request_digest, state['revision'])
    seal = prepared['seal']
    if any(row['document'].get('session_id') == seal['session_id']
           and row['document'].get('attempt_id') != seal['attempt_id']
           for row in rows):
        return False, store_terminal._result(
            'conflict', 'session_reuse_unsupported', None, request_digest,
            state['revision'])
    row = {'schema': schema, 'idempotency_key': request['idempotency_key'],
           'request_digest': request_digest, 'store_revision': next_revision,
           'document': copy.deepcopy(prepared['document'])}
    row['record_digest'] = canonical_digest(row)
    rows.append(row)
    data[store_terminal.COLLECTION] = rows
    document = prepared['document']
    apply_fact(state, {
        'work_ref': document['work_ref'],
        'semantic_key': f'terminal:{document["attempt_id"]}',
        'disposition': 'active', 'owner': 'unknown', 'freshness': 'recorded'})
    return True, store_terminal._result(
        'appended', 'appended', row['record_digest'], request_digest,
        next_revision)
