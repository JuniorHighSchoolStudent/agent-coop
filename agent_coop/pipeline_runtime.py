"""Production pipeline execution and verification entry points."""
import copy
import hashlib
import importlib
import json
from pathlib import Path

from agent_coop import adapters, runtime
from agent_coop import terminal_provenance as provenance
from agent_coop.pipeline_acceptance_contracts import validate_policy
from agent_coop.store import canonical_digest

MODEL = 'model'
VERIFICATION_COMMAND = 'verification_command'
PERMIT_KEYS = frozenset({'permit_record', 'launch_manifest', 'work_spec'})


def _reader(module, attr):
    try:
        loaded = importlib.import_module('agent_coop.' + module)
        function = getattr(loaded, attr, None)
    except ImportError as error:
        raise ValueError('formal_reader_unavailable: ' + module) from error
    if not callable(function):
        raise ValueError('formal_reader_unavailable: ' + module + '.' + attr)
    return function


def _state(store, expected_revision):
    if isinstance(expected_revision, bool) or type(expected_revision) is not int:
        raise ValueError('expected_revision_invalid')
    state = store.read()
    if state.get('revision') != expected_revision:
        raise ValueError('revision_conflict')
    return state


def _document(record):
    if not isinstance(record, dict):
        raise ValueError('record_invalid')
    return record['document'] if isinstance(record.get('document'), dict) else record


def _permit(store, permit_record_digest):
    if not provenance.is_digest(permit_record_digest):
        raise ValueError('permit_digest_invalid')
    value = _reader('project_execution', 'read_permit')(store, permit_record_digest)
    if not isinstance(value, dict) or set(value) != PERMIT_KEYS:
        raise ValueError('permit_shape_invalid')
    permit, manifest, work_spec = (value[key] for key in (
        'permit_record', 'launch_manifest', 'work_spec'))
    if not all(isinstance(item, dict) for item in (permit, manifest, work_spec)):
        raise ValueError('permit_shape_invalid')
    return permit, manifest, work_spec


def _permit_observation(permit):
    observation = _document(permit).get('observation')
    if not isinstance(observation, dict):
        raise ValueError('permit_observation_invalid')
    return observation


def _goal_gate(store, state, permit):
    context = _permit_observation(permit).get('goal_context')
    if not isinstance(context, dict):
        raise ValueError('goal_context_missing')
    result = _reader('goal_authorization', 'require_action')(
        store, state, copy.deepcopy(context))
    if not isinstance(result, dict) or result.get('decision') != 'scope_eligible':
        raise ValueError('goal_action_denied')


def _file_bytes(ref):
    from agent_coop import resource_policy
    return resource_policy.read_ref(provenance.file_ref(ref))


def _strict_json(ref, code, require_dict=False):
    if code == 'environment_spec_invalid' and require_dict:
        return _reader('profile_launch_runtime', 'environment_from_spec')(ref)
    from agent_coop.goal_authorization import _loads
    try:
        value = _loads(_file_bytes(ref).decode('utf-8'))
    except (OSError, ValueError, UnicodeDecodeError) as error:
        raise ValueError(code) from error
    if require_dict and not isinstance(value, dict):
        raise ValueError(code)
    return value


def _verification_budget(work_spec):
    common = work_spec.get('input_bundle_ref')
    found = []
    for item in work_spec.get('input_refs') or []:
        if not isinstance(item, dict) or item.get('category') != 'input_bundle':
            continue
        ref = item.get('ref')
        if (isinstance(common, dict) and isinstance(ref, dict)
                and ref.get('path') == common.get('path')
                and ref.get('sha256') == common.get('sha256')):
            continue
        if not _file_bytes(ref).lstrip().startswith(b'{'):
            continue
        value = _strict_json(ref, 'budget_json_invalid')
        if isinstance(value, dict) and ('timeout_seconds' in value
                                       or 'output_limit_bytes' in value):
            found.append(value)
    if len(found) != 1:
        raise ValueError('budget_unconfigured' if not found else 'budget_ambiguous')
    value = found[0]
    if set(value) != {'timeout_seconds', 'output_limit_bytes'}:
        raise ValueError('budget_shape_invalid')
    timeout, limit = value['timeout_seconds'], value['output_limit_bytes']
    runtime._validate_budget(timeout, limit)
    return timeout, limit


def _row_digest(row):
    body = {key: value for key, value in row.items() if key != 'record_digest'}
    if row.get('record_digest') != canonical_digest(body):
        raise ValueError('record_digest_invalid')
    return row['record_digest']


def _author_terminal(state, policy):
    rows = (state.get('data') or {}).get('typed_terminals')
    if not isinstance(rows, list):
        raise ValueError('terminal_state_invalid')
    found = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('terminal_state_invalid')
        _row_digest(row)
        if (isinstance(row.get('document'), dict)
                and row['document'].get('work_ref') == policy['author_work_ref']):
            found.append(row)
    if len(found) != 1:
        raise ValueError('author_terminal_unbound')
    return found[0]


def _categories_proven(work_spec):
    return provenance.required_categories(work_spec)


def _formal_stop(store, digest):
    return _stop_evidence(store, digest)


def run_verification(store, permit_record_digest, *, expected_revision):
    state = _state(store, expected_revision)
    permit, manifest, work_spec = _permit(store, permit_record_digest)
    if work_spec.get('execution_kind') != VERIFICATION_COMMAND:
        raise ValueError('execution_kind_mismatch')
    _goal_gate(store, state, permit)
    provenance.require_host_runtime(manifest.get('host_interpreter_ref'))
    policy = validate_policy(_reader('project_execution', 'read_pipeline_policy')(
        store, permit_record_digest))
    matches = [item for item in policy['verification_checks']
               if item['check_id'] == work_spec.get('verification_check_id')]
    if len(matches) != 1:
        raise ValueError('verification_check_unbound')
    check = matches[0]
    terminal = _author_terminal(state, policy)
    timeout, limit = _verification_budget(work_spec)
    compiled = _reader('profile_launch_runtime', 'compile_verification')(
        policy, work_spec, argv=manifest['argv'],
        environment=_strict_json(manifest.get('environment_spec_ref'),
                                 'environment_spec_invalid', True),
        host_interpreter_ref=manifest['host_interpreter_ref'])
    keys = {'argv', 'environment', 'command_digest', 'producer_binding'}
    if not isinstance(compiled, dict) or set(compiled) != keys:
        raise ValueError('compiled_verification_invalid')
    if (compiled['command_digest'] != check['command_digest']
            or compiled['producer_binding'] != check['producer_binding']):
        raise ValueError('verification_policy_mismatch')
    custody = _Custody(store, permit_record_digest, manifest['host_interpreter_ref'])
    bundle = runtime.run_bounded(
        compiled['argv'], manifest['cwd'], manifest['log_dir'], timeout, limit,
        env=compiled['environment'], custody=custody)
    if custody.digest is None:
        raise ValueError('verification_stop_missing')
    _observation, snapshot, capture, native = _formal_stop(store, custody.digest)
    if native['exit_code'] != bundle['exit_code'] or native['exit_code'] != 0:
        raise ValueError('verification_exit_unproven')
    for key in ('stdout', 'stderr'):
        if hashlib.sha256(_file_bytes(capture[key + '_ref'])).hexdigest() != capture[key + '_sha256']:
            raise ValueError(key + '_hash_mismatch')
    document = terminal['document']
    result = provenance.validate_verification({
        'schema': provenance.VERIFICATION_SCHEMA, 'check_id': check['check_id'],
        'delivery_record_digest': terminal['record_digest'],
        'subject_sha256': document['subject_sha256'],
        'input_digest': document['input_digest'], 'source_refs': snapshot['source_refs'],
        'command_digest': compiled['command_digest'],
        'process_receipt_digest': custody.digest, 'exit_code': native['exit_code'],
        'artifact_refs': snapshot['artifact_refs'],
        'producer_binding': copy.deepcopy(compiled['producer_binding'])})
    path = Path(manifest['log_dir']) / 'verification-result.json'
    _write_exclusive(path, result, lambda item: (
        json.loads(Path(item).read_text(encoding='utf-8')), None))
    ref = {'path': str(path),
           'sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest()}
    return {'schema': 'pipeline-verification-delivery/1', 'decision': 'appended',
            'result': result, 'verification_result_ref': ref,
            'execution_receipt_digest': custody.digest}


def _verify_result(store, state, result, policy, terminal):
    matches = [item for item in policy['verification_checks']
               if item['check_id'] == result['check_id']]
    if len(matches) != 1:
        raise ValueError('verification_policy_mismatch')
    check = matches[0]
    if (result['command_digest'] != check['command_digest']
            or result['producer_binding'] != check['producer_binding']):
        raise ValueError('verification_policy_mismatch')
    document = terminal['document']
    if (result['delivery_record_digest'] != terminal['record_digest']
            or result['subject_sha256'] != document.get('subject_sha256')
            or result['input_digest'] != document.get('input_digest')):
        raise ValueError('verification_binding_mismatch')
    observation, snapshot, capture, native = _formal_stop(
        store, result['process_receipt_digest'])
    if (result['source_refs'] != snapshot['source_refs']
            or result['artifact_refs'] != snapshot['artifact_refs']):
        raise ValueError('verification_evidence_mismatch')
    if observation.get('producer_binding') != check['producer_binding']:
        raise ValueError('verification_producer_mismatch')
    if native['exit_code'] != result['exit_code'] or native['exit_code'] != 0:
        raise ValueError('verification_exit_unproven')
    for key in ('stdout', 'stderr'):
        if hashlib.sha256(_file_bytes(capture[key + '_ref'])).hexdigest() != capture[key + '_sha256']:
            raise ValueError(key + '_hash_mismatch')
    for ref in result['source_refs'] + result['artifact_refs']:
        _file_bytes(ref)


def read_verification_evidence(store, refs, policy, terminal):
    policy = validate_policy(policy)
    state = store.read()
    managed = _author_terminal(state, policy)
    if not isinstance(terminal, dict) or terminal.get('record_digest') != managed['record_digest']:
        raise ValueError('caller_terminal_untrusted')
    if not isinstance(refs, list) or not refs:
        raise ValueError('verification_refs_missing')
    by_check = {}
    for ref in refs:
        result = provenance.validate_verification(
            _strict_json(ref, 'verification_ref_invalid', True))
        if result['check_id'] in by_check:
            raise ValueError('verification_duplicate')
        _verify_result(store, state, result, policy, managed)
        by_check[result['check_id']] = result
    expected = {item['check_id'] for item in policy['verification_checks']}
    if set(by_check) != expected:
        raise ValueError('verification_incomplete')
    return [copy.deepcopy(by_check[item['check_id']])
            for item in policy['verification_checks']]


from agent_coop.pipeline_runtime_custody import (
    ProductionCustody, _Custody, _append_typed, _build_seal, _prompt_bytes,
    _review_origin, _stop_evidence, _write_exclusive, resume_terminal, run_model,
)
