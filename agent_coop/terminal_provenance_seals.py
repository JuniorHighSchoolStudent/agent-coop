"""Typed terminal seal 的 v1/v2 常量、原语与 seal 读取基础层。

从 terminal_provenance 拆出；纯逻辑，不写 Store。
"""
import copy
import json
from pathlib import Path

SEAL_NAME = 'terminal-seal.json'
SEAL_V1_SCHEMA = 'typed-terminal-seal/1'
SEAL_V2_SCHEMA = 'typed-terminal-seal/2'
SNAPSHOT_SCHEMA = 'project-execution-snapshot/1'
VERIFICATION_SCHEMA = 'pipeline-verification-result/1'
NATIVE_SCHEMA = 'owned-process-observation/1'

SEAL_V1_KEYS = frozenset({
    'schema', 'attempt_id', 'session_id', 'actor_id', 'subject_sha256',
    'input_digest', 'config_digest', 'work_ref', 'cwd', 'required_reads',
    'stdout_sha256', 'process_exit_code', 'seal_final_sha256', 'head_identity',
    'profile'})
SEAL_V2_EXTRA_KEYS = frozenset({
    'execution_root_ref', 'launch_profile_digest', 'execution_receipt_digest',
    'producer_binding', 'prompt_ref', 'prompt_sha256'})
SEAL_V2_KEYS = frozenset(set(SEAL_V1_KEYS) | set(SEAL_V2_EXTRA_KEYS))
SNAPSHOT_KEYS = frozenset({
    'schema', 'execution_root_ref', 'head_identity', 'source_refs',
    'artifact_refs', 'input_digest'})
CAPTURE_KEYS = frozenset({
    'reader_eof', 'drained', 'failure', 'stdout_ref', 'stderr_ref',
    'stdout_sha256', 'stderr_sha256', 'utf8_valid'})
READ_KEYS_V1 = frozenset({'tool', 'owner_path', 'owner', 'revision', 'sha256'})
READ_KEYS_V2 = frozenset(set(READ_KEYS_V1) | {'category'})
VERIFICATION_KEYS = frozenset({
    'schema', 'check_id', 'delivery_record_digest', 'subject_sha256',
    'input_digest', 'source_refs', 'command_digest', 'process_receipt_digest',
    'exit_code', 'artifact_refs', 'producer_binding'})
VERIFICATION_V2_SCHEMA = 'pipeline-verification-result/2'
VERIFICATION_V2_EXTRA_KEYS = frozenset({
    'capture_result_refs', 'capture_contract_ref',
    'archive_producer_binding', 'authorization_record_digest'})
VERIFICATION_V2_KEYS = frozenset(
    set(VERIFICATION_KEYS) | set(VERIFICATION_V2_EXTRA_KEYS))
CODE_KEYS = frozenset({'path', 'sha256', 'code_sha256'})
HEAD_KEYS = frozenset({'commit', 'tree'})
FILE_REF_KEYS = frozenset({'path', 'sha256'})
AUTHOR_CATEGORIES = frozenset({'candidate_source', 'input_bundle'})
REVIEW_CATEGORIES = frozenset({
    'candidate_source', 'input_bundle', 'delivery', 'verification'})
ORIGIN_KEYS = frozenset({
    'subject_sha256', 'head_identity', 'input_digest', 'candidate_refs'})
_HEX = frozenset('0123456789abcdef')


def _text(value):
    return (isinstance(value, str) and bool(value) and len(value) <= 512
            and '\n' not in value and '\r' not in value)


def _checked_text(value, code='text_invalid'):
    if not _text(value):
        raise ValueError(code)
    return value


def _digest(value):
    return (isinstance(value, str) and len(value) == 64
            and all(char in _HEX for char in value))


def is_digest(value):
    return _digest(value) and value != '0' * 64


def file_ref(value):
    if not isinstance(value, dict) or set(value) != FILE_REF_KEYS:
        raise ValueError('file_ref_invalid')
    if not _text(value['path']) or not Path(value['path']).is_absolute():
        raise ValueError('file_ref_invalid')
    if not _digest(value['sha256']):
        raise ValueError('file_ref_invalid')
    return {'path': value['path'], 'sha256': value['sha256']}


def _key(ref):
    value = file_ref(ref)
    return (value['path'], value['sha256'])


def same_refs(left, right):
    if not isinstance(left, list) or not isinstance(right, list) or len(left) != len(right):
        return False
    return sorted(_key(item) for item in left) == sorted(_key(item) for item in right)


def validate_head(value, allow_none=True):
    if value is None:
        if allow_none:
            return None
        raise ValueError('head_required')
    if not isinstance(value, dict) or set(value) != HEAD_KEYS:
        raise ValueError('head_invalid')
    if not _text(value['commit']) or not _text(value['tree']):
        raise ValueError('head_invalid')
    return {'commit': value['commit'], 'tree': value['tree']}


def validate_execution_root_ref(value):
    if not isinstance(value, dict) or not value:
        raise ValueError('execution_root_ref_invalid')
    return file_ref(value) if set(value) == FILE_REF_KEYS else copy.deepcopy(value)


def _refs(value, code, allow_empty=False):
    if not isinstance(value, list) or (not value and not allow_empty):
        raise ValueError(code)
    return [file_ref(item) for item in value]


def validate_snapshot(value):
    if not isinstance(value, dict) or set(value) != SNAPSHOT_KEYS:
        raise ValueError('snapshot_shape_invalid')
    if value['schema'] != SNAPSHOT_SCHEMA:
        raise ValueError('snapshot_schema_invalid')
    if not is_digest(value['input_digest']):
        raise ValueError('snapshot_input_invalid')
    return {'schema': SNAPSHOT_SCHEMA,
            'execution_root_ref': validate_execution_root_ref(value['execution_root_ref']),
            'head_identity': validate_head(value['head_identity'], allow_none=False),
            'source_refs': _refs(value['source_refs'], 'snapshot_source_missing'),
            'artifact_refs': _refs(value['artifact_refs'], 'snapshot_artifact_invalid', True),
            'input_digest': value['input_digest']}


def validate_capture(value):
    if not isinstance(value, dict) or set(value) != CAPTURE_KEYS:
        raise ValueError('capture_shape_invalid')
    eof = value['reader_eof']
    if (not isinstance(eof, dict) or set(eof) != {'stdout', 'stderr'}
            or eof['stdout'] is not True or eof['stderr'] is not True):
        raise ValueError('capture_incomplete')
    if value['drained'] is not True or value['failure'] is not None:
        raise ValueError('capture_incomplete')
    if value['utf8_valid'] is not True:
        raise ValueError('capture_invalid')
    for key in ('stdout_ref', 'stderr_ref'):
        file_ref(value[key])
    for key in ('stdout_sha256', 'stderr_sha256'):
        if not _digest(value[key]):
            raise ValueError('capture_invalid')
    return copy.deepcopy(value)


def validate_native_stop(value):
    if (not isinstance(value, dict) or value.get('schema') != NATIVE_SCHEMA
            or value.get('source_kind') != 'original_popen_handle'):
        raise ValueError('native_stop_invalid')
    if (value.get('creation_time_status') != 'observed'
            or value.get('identity_error') is not None):
        raise ValueError('native_stop_unproven')
    if type(value.get('exit_code')) is not int:
        raise ValueError('native_exit_missing')
    if type(value.get('pid')) is not int or value['pid'] <= 0:
        raise ValueError('native_stop_invalid')
    if not _text(value.get('pid_creation_time')):
        raise ValueError('native_stop_invalid')
    return copy.deepcopy(value)


def _reads_error(reads, keys):
    if not isinstance(reads, list) or not reads:
        return 'required_read_missing'
    for item in reads:
        if not isinstance(item, dict) or set(item) != keys:
            return 'required_read_missing'
        if not all(_text(item[key]) for key in
                   ('tool', 'owner_path', 'owner', 'revision')):
            return 'required_read_missing'
        if not _digest(item['sha256']):
            return 'required_read_missing'
        if 'category' in keys and not _text(item['category']):
            return 'required_read_missing'
    return None


def _base_error(seal, read_keys=READ_KEYS_V1):
    for key in SEAL_V1_KEYS:
        if key not in seal:
            return 'seal_invalid'
    for key in ('attempt_id', 'session_id', 'actor_id', 'work_ref', 'cwd'):
        if not _text(seal.get(key)):
            return 'seal_invalid'
    for key in ('config_digest', 'stdout_sha256', 'seal_final_sha256'):
        if not _digest(seal.get(key)):
            return 'seal_invalid'
    if not _digest(seal.get('input_digest')) or seal['input_digest'] == '0' * 64:
        return 'input_invalid'
    subject = seal.get('subject_sha256')
    if subject is not None:
        if not _digest(subject):
            return 'subject_invalid'
        if subject == '0' * 64:
            return 'subject_placeholder_rejected'
    if not isinstance(seal.get('profile'), dict):
        return 'seal_invalid'
    return _reads_error(seal.get('required_reads'), read_keys)


def seal_v1_error(seal):
    if not isinstance(seal, dict) or set(seal) != SEAL_V1_KEYS:
        return 'seal_invalid'
    if seal.get('schema') != SEAL_V1_SCHEMA:
        return 'seal_invalid'
    code = _base_error(seal)
    if code is not None:
        return code
    exit_code = seal.get('process_exit_code')
    if isinstance(exit_code, bool) or type(exit_code) is not int:
        return 'seal_invalid'
    if exit_code != 0:
        return 'process_exit_failed'
    return None if seal.get('head_identity') is None else 'head_unsupported'


def seal_v2_error(seal):
    if not isinstance(seal, dict) or set(seal) != SEAL_V2_KEYS:
        return 'seal_invalid'
    if seal.get('schema') != SEAL_V2_SCHEMA:
        return 'seal_invalid'
    base = {key: seal[key] for key in SEAL_V1_KEYS}
    base['schema'] = SEAL_V1_SCHEMA
    code = _base_error(base, READ_KEYS_V2)
    if code is not None:
        return code
    if not is_digest(base['subject_sha256']):
        return 'subject_unbound'
    exit_code = base.get('process_exit_code')
    if isinstance(exit_code, bool) or type(exit_code) is not int:
        return 'seal_invalid'
    if exit_code != 0:
        return 'process_exit_failed'
    try:
        validate_head(base['head_identity'], allow_none=False)
        validate_execution_root_ref(seal['execution_root_ref'])
        file_ref(seal['prompt_ref'])
    except ValueError:
        return 'provenance_invalid'
    for key in ('launch_profile_digest', 'execution_receipt_digest',
                'prompt_sha256'):
        if not is_digest(seal[key]):
            return 'provenance_invalid'
    if not isinstance(seal['producer_binding'], dict) or not seal['producer_binding']:
        return 'provenance_invalid'
    return None if seal['prompt_sha256'] == seal['prompt_ref']['sha256'] else \
        'prompt_hash_mismatch'


def validate_seal_v2(seal):
    code = seal_v2_error(seal)
    if code is not None:
        raise ValueError(code)
    return copy.deepcopy(seal)


def load_seal(path):
    try:
        text = Path(path).read_text(encoding='utf-8')
    except FileNotFoundError:
        return None, 'capture_missing'
    except (OSError, UnicodeDecodeError):
        return None, 'seal_invalid'
    try:
        value = json.loads(text)
    except ValueError:
        return None, 'seal_invalid'
    return (value, None) if isinstance(value, dict) else (None, 'seal_invalid')


def required_categories(work_spec):
    cats = work_spec.get('required_categories')
    if (not isinstance(cats, list) or len(cats) != len(set(cats))
            or not all(_text(item) for item in cats)):
        raise ValueError('required_categories_invalid')
    if set(cats) == AUTHOR_CATEGORIES:
        return tuple(cats), 'author'
    if set(cats) == REVIEW_CATEGORIES:
        return tuple(cats), 'review'
    raise ValueError('required_categories_invalid')
