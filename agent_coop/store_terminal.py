"""Typed terminal：唯一 producer 捕获重算并持久化终态信封。

v1 不变；v2 委托 terminal_provenance 核 receipt→permit→work_spec，C4/seal
producer_binding 各核来源；v2 来源绑定与信封写入见 store_terminal_v2。
"""
import copy
import hashlib
from pathlib import Path

from agent_coop import adapters
from agent_coop import terminal_provenance as prov
from agent_coop.authority_guard import ConfigError
from agent_coop.paths import checked
from agent_coop.runtime import SEAL_NAME, resolve_log_dir
from agent_coop.store import canonical_digest
from agent_coop.store_transactions import (
    WRITE_RESULT_SCHEMA, mutate_managed_transaction)

REQUEST_SCHEMA = 'typed-terminal-request/1'
REQUEST_SCHEMA_V2 = 'typed-terminal-request/2'
ENVELOPE_SCHEMA = 'typed-terminal-store-record/1'
ENVELOPE_SCHEMA_V2 = 'typed-terminal-store-record/2'
V2_SCOPES = frozenset({'pipeline_execution'})
COLLECTION = 'typed_terminals'
REQUEST_KEYS = frozenset({
    'schema', 'idempotency_key', 'work_ref', 'log_dir', 'authority_scope'})
_HEX = frozenset('0123456789abcdef')

def _text(value):
    return (isinstance(value, str) and bool(value) and len(value) <= 512
            and '\n' not in value and '\r' not in value)

def _digest(value):
    return (isinstance(value, str) and len(value) == 64
            and all(char in _HEX for char in value))

def _reason(exc, default):
    return exc.args[0] if exc.args else default

def _result(decision, code, item_digest, request_digest, revision):
    return {'schema': WRITE_RESULT_SCHEMA, 'decision': decision, 'code': code,
            'collection': COLLECTION, 'item_digest': item_digest,
            'request_digest': request_digest, 'store_revision': revision}

def _no_write(store, request, code):
    request_digest = canonical_digest(request) if isinstance(request, dict) else None
    return _result('rejected', code, None, request_digest,
                   store.read()['revision'])

def _leaf(root, relative, name):
    try:
        return checked(root, relative / name)
    except (OSError, TypeError, ValueError):
        return None

def _check_profile(store, seal):
    work_ref = seal['work_ref']
    if not work_ref.startswith('step:') or len(work_ref) == 5:
        return None, 'profile_unbound'
    config = store.read()['config']
    profiles = config.get('profiles') if isinstance(config, dict) else None
    if not isinstance(profiles, dict) or work_ref[5:] not in profiles:
        return None, 'profile_unbound'
    store_pin, code = adapters.profile_pin(
        profiles[work_ref[5:]], 'profile_unbound')
    if code is not None:
        return None, code
    seal_pin, code = adapters.profile_pin(seal.get('profile'), 'profile_invalid')
    if code is not None:
        return None, code
    if not adapters.same_profile_pin(store_pin, seal_pin):
        return None, 'profile_identity_mismatch'
    return {key: seal['profile'][key] for key in seal_pin}, None

def _check_stage(seal, root):
    cwd = seal.get('cwd')
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return 'provenance_invalid'
    try:
        actual = adapters.canonical_path(cwd)
        expected = adapters.canonical_path(root)
    except (OSError, TypeError, ValueError):
        return 'provenance_invalid'
    return None if actual == expected else 'stage_root_mismatch'

def _read_input(root, relative, seal):
    path = _leaf(root, relative, 'input.txt')
    if path is None:
        return None, 'provenance_invalid'
    if not path.exists():
        return None, 'input_capture_missing'
    try:
        data = path.read_bytes()
        data.decode('utf-8')
    except (OSError, UnicodeDecodeError):
        return None, 'input_capture_invalid'
    observed = hashlib.sha256(data).hexdigest()
    if observed != seal['input_digest']:
        return None, 'input_hash_mismatch'
    return observed, None

def _v1_capture(seal, stdout_path):
    try:
        data = stdout_path.read_bytes()
    except OSError:
        return None, None, None, 'capture_missing'
    if hashlib.sha256(data).hexdigest() != seal['stdout_sha256']:
        return None, None, None, 'stdout_hash_mismatch'
    _parsed, values, coverage, observed, code = adapters.parse_required_reads(
        seal['profile'], data, seal['session_id'], seal['seal_final_sha256'],
        seal['required_reads'])
    if code is not None:
        return None, None, None, code
    return values, coverage, observed, None

def _document(seal, receipt, observed_final, values, coverage, observed_input,
              pin, scope, derived_read_proofs=None,
              read_evidence_package_ref=None):
    document = {
        'receipt_id': f'terminal:{receipt}:{seal["attempt_id"]}',
        'attempt_id': seal['attempt_id'], 'actor_id': seal['actor_id'],
        'session_id': seal['session_id'], 'subject_sha256': seal['subject_sha256'],
        'input_digest': seal['input_digest'],
        'observed_input_digest': observed_input,
        'head_identity': seal['head_identity'], 'profile': copy.deepcopy(pin),
        'process_receipt_id': receipt, 'work_ref': seal['work_ref'],
        'stdout_sha256': seal['stdout_sha256'],
        'seal_final_sha256': seal['seal_final_sha256'],
        'observed_final_sha256': observed_final,
        'observed_tool_results': values, 'coverage_status': coverage,
        'required_read_proven': coverage == 'supported' or bool(derived_read_proofs),
        'authority_scope': scope,
        'required_reads': [dict(item) for item in seal['required_reads']]}
    if scope != 'stage_store':
        document['execution_receipt_digest'] = receipt
    if derived_read_proofs is not None:
        document['derived_read_proofs'] = copy.deepcopy(derived_read_proofs)
    if read_evidence_package_ref is not None:
        document['read_evidence_package_ref'] = copy.deepcopy(
            read_evidence_package_ref)
    return document

def _check_process(state, seal):
    receipt_id = f'invoke:{seal["session_id"]}'
    document = next((row['document'] for row in (
        state.get('data') or {}).get('lifecycle_receipts') or []
        if isinstance(row, dict) and isinstance(row.get('document'), dict)
        and row['document'].get('receipt_id') == receipt_id), None)
    if document is None:
        return 'process_receipt_missing'
    if document.get('axis') != 'process' or document.get('source') != 'runtime.invoke':
        return 'process_receipt_invalid'
    if document.get('work_ref') != seal['work_ref']:
        return 'work_ref_mismatch'
    observation = document.get('observation')
    if not isinstance(observation, dict):
        return 'process_receipt_invalid'
    exit_code = observation.get('exit_code')
    if isinstance(exit_code, bool) or type(exit_code) is not int:
        return 'process_exit_missing'
    if exit_code != seal['process_exit_code']:
        return 'process_exit_mismatch'
    if exit_code != 0:
        return 'process_exit_failed'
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

def _v2_launch(store, request):
    """保留原模块符号；v2 来源绑定实现在 store_terminal_v2。"""
    from agent_coop import store_terminal_v2
    return store_terminal_v2.v2_launch(store, request)

def _prepare_v2(store, request):
    """typed-terminal-request/2：M 形状 + 正式 receipt/permit/来源逐项绑定。"""
    from agent_coop import store_terminal_v2
    return store_terminal_v2.prepare_v2(store, request)

def _prepare(store, request):
    code = _validate_request(request)
    if code is not None:
        return None, code
    if request['schema'] == REQUEST_SCHEMA_V2:
        return _prepare_v2(store, request)
    log_text = request['log_dir']
    if not Path(log_text).is_absolute():
        return None, 'provenance_invalid'
    try:
        log_dir = resolve_log_dir(store.root, log_text)
        if Path(log_dir) != Path(adapters.canonical_path(log_text)):
            return None, 'provenance_invalid'
        relative = Path(log_dir).relative_to(store.root)
    except (OSError, TypeError, ValueError):
        return None, 'provenance_invalid'
    seal_path = _leaf(store.root, relative, SEAL_NAME)
    if seal_path is None:
        return None, 'provenance_invalid'
    seal, code = prov.load_seal(seal_path)
    if code is not None:
        return None, code
    if seal is None:
        return None, 'capture_missing'
    code = prov.seal_v1_error(seal)
    if code is not None:
        return None, code
    if request['work_ref'] != seal['work_ref']:
        return None, 'work_ref_mismatch'
    if seal['config_digest'] != store.read()['config_digest']:
        return None, 'config_digest_mismatch'
    code = _check_stage(seal, store.root)
    if code is not None:
        return None, code
    pin, code = _check_profile(store, seal)
    if code is not None:
        return None, code
    observed_input, code = _read_input(store.root, relative, seal)
    if code is not None:
        return None, code
    stdout_path = _leaf(store.root, relative, 'stdout.log')
    if stdout_path is None:
        return None, 'provenance_invalid'
    values, coverage, observed, code = _v1_capture(seal, stdout_path)
    if code is not None:
        return None, code
    process_receipt_id = f'invoke:{seal["session_id"]}'
    return {'seal': seal, 'process_receipt_id': process_receipt_id,
            'document': _document(
                seal, process_receipt_id, observed, values, coverage,
                observed_input, pin, 'stage_store')}, None

def append_typed_terminal_transaction(store, request, *, expected_revision):
    if isinstance(expected_revision, bool) or type(expected_revision) is not int:
        raise ConfigError('type_invalid')
    prepared, code = _prepare(store, request)
    if code is not None:
        return copy.deepcopy(_no_write(store, request, code))
    request_digest = canonical_digest(request)
    from agent_coop import store_terminal_v2
    return copy.deepcopy(mutate_managed_transaction(
        store, lambda state, next_revision: store_terminal_v2.apply_v2(
            state, next_revision, request, prepared, request_digest,
            expected_revision)))
