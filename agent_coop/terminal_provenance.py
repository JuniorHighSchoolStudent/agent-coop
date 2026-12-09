"""Typed terminal 的 seal 构建、宿主与执行来源校验唯一 owner。

执行体在 terminal_provenance_seals；本模块重导出全部原顶层符号。
"""
import copy
import hashlib
import sys
from pathlib import Path

from agent_coop.paths import canonical_absolute
from agent_coop.store import canonical_digest
from agent_coop.terminal_provenance_seals import (
    AUTHOR_CATEGORIES, CAPTURE_KEYS, CODE_KEYS, FILE_REF_KEYS, HEAD_KEYS,
    NATIVE_SCHEMA, ORIGIN_KEYS, READ_KEYS_V1, READ_KEYS_V2, REVIEW_CATEGORIES,
    SEAL_NAME, SEAL_V1_KEYS, SEAL_V1_SCHEMA, SEAL_V2_EXTRA_KEYS, SEAL_V2_KEYS,
    SEAL_V2_SCHEMA, SNAPSHOT_KEYS, SNAPSHOT_SCHEMA, VERIFICATION_KEYS,
    VERIFICATION_SCHEMA, VERIFICATION_V2_EXTRA_KEYS, VERIFICATION_V2_KEYS,
    VERIFICATION_V2_SCHEMA, _HEX, _base_error, _checked_text, _digest, _key,
    _reads_error, _refs, _text, file_ref, is_digest, load_seal,
    required_categories, same_refs, seal_v1_error, seal_v2_error,
    validate_capture, validate_execution_root_ref, validate_head,
    validate_native_stop, validate_seal_v2, validate_snapshot)

def candidate_refs(snapshot):
    value = validate_snapshot(snapshot)
    refs, seen = [], {}
    for ref in value['source_refs'] + value['artifact_refs']:
        if ref['path'] in seen:
            if seen[ref['path']] != ref['sha256']:
                raise ValueError('candidate_hash_conflict')
            continue
        seen[ref['path']] = ref['sha256']
        refs.append(ref)
    if not refs:
        raise ValueError('candidate_missing')
    return refs


def _candidate_group(work_spec):
    inputs = work_spec.get('input_refs')
    if not isinstance(inputs, list):
        raise ValueError('required_read_source_invalid')
    return [file_ref(item['ref']) for item in inputs
            if isinstance(item, dict) and item.get('category') == 'candidate_source']


def build_required_reads(work_spec, categories):
    work_ref = work_spec.get('work_ref')
    inputs = work_spec.get('input_refs')
    if not _text(work_ref) or not isinstance(inputs, list):
        raise ValueError('required_read_source_invalid')
    reads = []
    for category in categories:
        group = [item for item in inputs
                 if isinstance(item, dict) and item.get('category') == category]
        if not group:
            raise ValueError('required_read_missing')
        for item in group:
            ref = file_ref(item.get('ref'))
            reads.append({
                'tool': 'Read', 'owner_path': ref['path'], 'owner': work_ref,
                'revision': ref['sha256'], 'sha256': ref['sha256'],
                'category': category})
    return reads


def subject_from_snapshot(snapshot):
    value = validate_snapshot(snapshot)
    if not value['artifact_refs']:
        raise ValueError('subject_unbound')
    return canonical_digest(sorted(value['artifact_refs'],
                                   key=lambda item: (item['path'], item['sha256'])))


def _origin(origin):
    if not isinstance(origin, dict) or set(origin) != ORIGIN_KEYS:
        raise ValueError('review_origin_invalid')
    if not is_digest(origin['subject_sha256']) or not is_digest(origin['input_digest']):
        raise ValueError('review_origin_invalid')
    return {'subject_sha256': origin['subject_sha256'],
            'head_identity': validate_head(origin['head_identity'], False),
            'input_digest': origin['input_digest'],
            'candidate_refs': [file_ref(item) for item in origin['candidate_refs']]}


def _review_values(work_spec, origin, snapshot):
    if origin is None:
        raise ValueError('review_origin_missing')
    origin = _origin(origin)
    common = origin['candidate_refs']
    if not common or len(common) != len({item['path'] for item in common}):
        raise ValueError('review_candidate_mismatch')
    if not same_refs(_candidate_group(work_spec), common):
        raise ValueError('review_candidate_mismatch')
    if not same_refs(snapshot['source_refs'], common):
        raise ValueError('review_source_mismatch')
    if (snapshot['input_digest'] != origin['input_digest']
            or snapshot['head_identity'] != origin['head_identity']):
        raise ValueError('review_origin_mismatch')
    return origin


def build_stage_seal(work_spec, manifest, permit_observation, config_digest,
                     snapshot, *, stdout_sha256, exit_code, final_sha256,
                     profile, execution_receipt_digest, producer_binding,
                     prompt_data, origin=None):
    # permit_observation is the Core-verified own stop identity context, not a permit DTO.
    snapshot = validate_snapshot(snapshot)
    categories, stage = required_categories(work_spec)
    if type(exit_code) is not int or exit_code != 0:
        raise ValueError('process_exit_failed')
    prompt_ref = manifest.get('prompt_ref')
    if prompt_digest(prompt_data) != file_ref(prompt_ref)['sha256']:
        raise ValueError('prompt_hash_mismatch')
    if stage == 'review':
        values = _review_values(work_spec, origin, snapshot)
        subject, head, input_digest = (values['subject_sha256'],
                                       values['head_identity'],
                                       values['input_digest'])
    else:
        subject, head, input_digest = (subject_from_snapshot(snapshot),
                                       snapshot['head_identity'],
                                       snapshot['input_digest'])
    value = {
        'schema': SEAL_V2_SCHEMA,
        'attempt_id': _checked_text(permit_observation.get('attempt_id')),
        'session_id': _checked_text(manifest.get('session_id')),
        'actor_id': _checked_text(work_spec.get('role_instance_id')),
        'subject_sha256': subject, 'input_digest': input_digest,
        'config_digest': config_digest, 'work_ref': _checked_text(work_spec.get('work_ref')),
        'cwd': _checked_text(manifest.get('cwd')),
        'required_reads': build_required_reads(work_spec, categories),
        'stdout_sha256': stdout_sha256, 'process_exit_code': exit_code,
        'seal_final_sha256': final_sha256, 'head_identity': head,
        'profile': copy.deepcopy(profile),
        'execution_root_ref': copy.deepcopy(snapshot['execution_root_ref']),
        'launch_profile_digest': manifest.get('resolved_profile_digest'),
        'execution_receipt_digest': execution_receipt_digest,
        'producer_binding': copy.deepcopy(producer_binding),
        'prompt_ref': file_ref(prompt_ref),
        'prompt_sha256': prompt_digest(prompt_data)}
    return validate_seal_v2(value)


build_author_seal = build_stage_seal


def host_interpreter_ref():
    path = canonical_absolute(sys.executable)
    return {'path': path,
            'sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest()}


def require_host_runtime(expected_ref):
    from agent_coop import process_observation
    supported = getattr(process_observation, '_supported_runtime', None)
    if not callable(supported) or not supported():
        raise ValueError('host_runtime_unsupported')
    actual = host_interpreter_ref()
    expected = file_ref(expected_ref)
    if (actual['path'], actual['sha256']) != (expected['path'], expected['sha256']):
        raise ValueError('host_interpreter_mismatch')
    return actual


def execution_receipt_digest(result):
    if not isinstance(result, dict):
        raise ValueError('stop_result_invalid')
    if result.get('decision') not in (None, 'appended', 'idempotent'):
        raise ValueError('stop_result_invalid')
    digest = result.get('item_digest')
    if not is_digest(digest):
        raise ValueError('execution_receipt_digest_invalid')
    return digest


def verification_error(value):
    if not isinstance(value, dict) or set(value) != VERIFICATION_KEYS:
        return 'verification_shape_invalid'
    if value.get('schema') != VERIFICATION_SCHEMA or not _text(value.get('check_id')):
        return 'verification_shape_invalid'
    for key in ('delivery_record_digest', 'subject_sha256', 'input_digest',
                'command_digest', 'process_receipt_digest'):
        if not _digest(value.get(key)):
            return 'verification_shape_invalid'
    if not isinstance(value['source_refs'], list) or not value['source_refs']:
        return 'verification_source_missing'
    if not isinstance(value['artifact_refs'], list) or not value['artifact_refs']:
        return 'verification_artifact_missing'
    for ref in value['source_refs'] + value['artifact_refs']:
        try:
            file_ref(ref)
        except ValueError:
            return 'verification_shape_invalid'
    if type(value['exit_code']) is not int or value['exit_code'] != 0:
        return 'verification_exit_failed'
    if not isinstance(value['producer_binding'], dict) or not value['producer_binding']:
        return 'verification_shape_invalid'
    return None


def validate_verification(value):
    if isinstance(value, dict) and value.get('schema') == VERIFICATION_V2_SCHEMA:
        return validate_verification_v2(value)
    code = verification_error(value)
    if code is not None:
        raise ValueError(code)
    return copy.deepcopy(value)


def _code_binding(value):
    if not isinstance(value, dict) or set(value) != CODE_KEYS:
        return False
    try:
        if not _text(value['path']) or not Path(value['path']).is_absolute():
            return False
        return bool(_digest(value['sha256']) and _digest(value['code_sha256']))
    except ValueError:
        return False


def verification_v2_error(value):
    """纯 v2 DTO：原十一键原义 + 四个归档/授权键；不读 producer、不发行证据。"""
    if not isinstance(value, dict) or set(value) != VERIFICATION_V2_KEYS:
        return 'verification_shape_invalid'
    if (value.get('schema') != VERIFICATION_V2_SCHEMA
            or not _text(value.get('check_id'))):
        return 'verification_shape_invalid'
    for key in ('delivery_record_digest', 'subject_sha256', 'input_digest',
                'command_digest', 'process_receipt_digest',
                'authorization_record_digest'):
        if not is_digest(value.get(key)):
            return 'verification_shape_invalid'
    if not isinstance(value['source_refs'], list) or not value['source_refs']:
        return 'verification_source_missing'
    if not isinstance(value['artifact_refs'], list):
        return 'verification_shape_invalid'
    capture = value['capture_result_refs']
    if not isinstance(capture, list) or not capture:
        return 'verification_capture_missing'
    for ref in list(value['source_refs']) + list(value['artifact_refs']) + list(capture):
        try:
            file_ref(ref)
        except ValueError:
            return 'verification_shape_invalid'
    try:
        file_ref(value['capture_contract_ref'])
    except ValueError:
        return 'verification_shape_invalid'
    if not _code_binding(value['archive_producer_binding']):
        return 'verification_shape_invalid'
    if type(value['exit_code']) is not int or value['exit_code'] != 0:
        return 'verification_exit_failed'
    if not isinstance(value['producer_binding'], dict) or not value['producer_binding']:
        return 'verification_shape_invalid'
    return None


def validate_verification_v2(value):
    code = verification_v2_error(value)
    if code is not None:
        raise ValueError(code)
    return copy.deepcopy(value)


def verify_typed_bindings(document, seal):
    if not isinstance(document, dict) or not isinstance(seal, dict):
        raise ValueError('typed_binding_invalid')
    if seal.get('schema') == SEAL_V1_SCHEMA:
        return
    if seal.get('schema') != SEAL_V2_SCHEMA:
        raise ValueError('seal_invalid')
    validate_seal_v2(seal)
    for key in ('execution_receipt_digest', 'input_digest', 'subject_sha256',
                'head_identity', 'actor_id', 'session_id'):
        if key not in document or document[key] != seal[key]:
            raise ValueError('typed_binding_mismatch')
    for key in ('attempt_id', 'work_ref', 'profile'):
        if key in document and document[key] != seal[key]:
            raise ValueError('typed_binding_mismatch')


def prompt_digest(data):
    if isinstance(data, str):
        data = data.encode('utf-8')
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ValueError('prompt_invalid')
    return hashlib.sha256(bytes(data)).hexdigest()
