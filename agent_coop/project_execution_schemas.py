"""Closed execution schemas and scalar validators."""
import sys
from agent_coop.authority_guard import ConfigError

WORK_SPEC_SCHEMA = 'project-work-spec/1'
REGISTRATION_SCHEMA = 'work-dispatch-request/1'
EXECUTION_SCHEMA = 'project-execution-request/1'
LAUNCH_MANIFEST_SCHEMA = 'project-launch-manifest/1'
SNAPSHOT_SCHEMA = 'project-execution-snapshot/1'
EXECUTION_ROOT_SCHEMA = 'execution-root-ref/1'
WORK_SPEC_KEYS = frozenset('schema project_id work_ref execution_kind candidate_ref handler_ref input_bundle_ref input_refs required_categories write_paths role_instance_id execution_root_ref acceptance_ref review_children verification_check_id'.split())
EXECUTION_ROOT_KEYS = frozenset('schema binding_digest root_kind root_ref workspace_root'.split())
KINDS = frozenset({'model', 'verification_command', 'review_control'})
INPUT_CATEGORIES = frozenset({'candidate_source', 'input_bundle', 'delivery', 'verification'})
AUTHOR_CATEGORIES = ('candidate_source', 'input_bundle')
REVIEW_CATEGORIES = ('candidate_source', 'input_bundle', 'delivery', 'verification')
CHILD_KEYS = frozenset({'work_ref', 'role_instance_id', 'permission_set_id'})
ABORT_OPERATION = 'abort_reservation'
AMEND_OPERATION = 'amend_registration'
SETTINGS_SUCCESSOR_OPERATION = 'settings_successor'
SETTINGS_SUCCESSOR_OBS_KEYS = frozenset('operation project_id previous_record_digest settings_ref adoption_ref binding_digest goal_context authority_ref source_use_ref grant_ref'.split())
VERIFICATION_RECOVERY_OPERATION = 'recover_verification'
VERIFICATION_RECOVERY_ACTIONS = frozenset({'authorize', 'consume'})
VERIFICATION_RECOVERY_OBS_KEYS = frozenset('operation action authority_ref source_use_ref grant_ref registration_record_digest work_spec_ref attempt_id claim_id epoch permit_record_digest start_record_digest execution_receipt_digest release_record_digest failed_revision unknown_record_digest policy_ref author_terminal_digest capture_ref capture_contract_ref result_path verification_result_ref archive_producer_binding goal_context previous_recovery_digest'.split())
RETRY_VERIFICATION_OPERATION = 'retry_verification'
RETRY_VERIFICATION_ACTIONS = frozenset({'authorize', 'consume'})
RETRY_VERIFICATION_OBS_KEYS = frozenset('operation action registration_record_digest work_spec_ref old_attempt_id claim_id epoch permit_record_digest start_record_digest stop_record_digest release_record_digest failed_revision unknown_record_digest author_terminal_digest previous_policy_ref successor_policy_ref successor_work_spec_ref new_attempt_id new_session_id new_prompt_ref successor_manifest_ref repair_ref goal_ref authority_ref source_use_ref grant_ref previous_recovery_digest'.split())
DELIVERY_RECOVERY_OPERATION = 'recover_delivery'
RECOVERY_CONSUME_OPERATIONS = frozenset({'recover_prestart', DELIVERY_RECOVERY_OPERATION, VERIFICATION_RECOVERY_OPERATION, RETRY_VERIFICATION_OPERATION})
DELIVERY_RECOVERY_ACTIONS = frozenset({'authorize', 'consume'})
DELIVERY_RECOVERY_OBS_KEYS = frozenset('operation action registration_record_digest work_spec_ref attempt_id claim_id epoch permit_record_digest start_record_digest stop_record_digest release_record_digest failed_revision unknown_record_digest capture_ref raw_stdout_ref raw_final_verbatim_ref output_snapshot_refs successor_attempt_id successor_session_id successor_prompt_ref goal_context authority_ref source_use_ref grant_ref previous_recovery_digest'.split())
ABORT_OBS_KEYS = frozenset('operation registration_record_digest reservation_record_digest work_spec_ref attempt_id claim_id epoch expected_claim_record_digest goal_context authority_ref source_use_ref grant_ref reason'.split())
AMEND_OBS_KEYS = frozenset('operation successors pipeline_policy_ref goal_context authority_ref source_use_ref grant_ref'.split())
SUCCESSOR_KEYS = frozenset('work_ref previous_registration_record_digest previous_work_spec_ref successor_work_spec_ref'.split())
LC_KEYS = frozenset('schema idempotency_key receipt_id work_ref axis source parent_work_ref evidence_refs observation'.split())
GOAL_CONTEXT_KEYS = frozenset('goal_id project_id binding_digest work_ref action plan_ref write_paths acceptance_ref role_resource_ref'.split())
REG_OBS_KEYS = frozenset('operation work_spec_refs pipeline_policy_ref goal_context authority_ref source_use_ref grant_ref'.split())
CAPTURE_KEYS = frozenset('reader_eof drained failure stdout_ref stderr_ref stdout_sha256 stderr_sha256 utf8_valid'.split())
MANIFEST_KEYS = frozenset('schema execution_kind resolved_work_spec_ref session_id prompt_ref input_bundle_ref argv environment_spec_ref environment_digest cwd log_dir resolved_profile_digest artifact_refs host_interpreter_ref pre_head_identity verification_check_id'.split())
SNAPSHOT_KEYS = frozenset('schema execution_root_ref head_identity source_refs artifact_refs input_digest'.split())
MODEL_ARTIFACTS = frozenset({'executable', 'entry', 'package', 'config', 'agent_artifact'})
VERIFICATION_ARTIFACTS = frozenset({'executable', 'producer'})
_REF_KEYS = frozenset({'path', 'sha256'})
_CODE_KEYS = frozenset({'path', 'sha256', 'code_sha256'})
_HEX = frozenset('0123456789abcdef')
_ZERO = '0' * 64
_MAX_PATH = 4096
AMENDABLE_FIELDS = frozenset({'input_bundle_ref', 'input_refs'})


def _owner():
    return sys.modules['agent_coop.project_execution_contracts']


def _text(value, limit=512):
    if (not isinstance(value, str) or not value or len(value) > limit
            or '\n' in value or '\r' in value):
        raise ConfigError('type_invalid')
    try:
        value.encode('utf-8')
    except UnicodeEncodeError as error:
        raise ConfigError('type_invalid') from error
    return value


def _argv_text(value):
    if not isinstance(value, str) or not value or '\x00' in value:
        raise ConfigError('type_invalid')
    try:
        value.encode('utf-8')
    except UnicodeEncodeError as error:
        raise ConfigError('type_invalid') from error
    return value


def _digest(value):
    owner_module = _owner()
    if (not isinstance(value, str) or len(value) != 64 or value == owner_module._ZERO
            or any(char not in owner_module._HEX for char in value)):
        raise ConfigError('type_invalid')
    return value


def _git_sha(value):
    if (not isinstance(value, str) or len(value) not in (40, 64)
            or any(char not in _owner()._HEX for char in value) or set(value) == {'0'}):
        raise ConfigError('type_invalid')
    return value


def _revision(value):
    if isinstance(value, bool) or type(value) is not int or value < 0:
        raise ConfigError('type_invalid')
    return value


def _mapping(value, keys):
    if not isinstance(value, dict):
        raise ConfigError('type_invalid')
    if set(value) != keys:
        raise ConfigError('missing_field' if keys - set(value) else 'unknown_field')
    return value


def _ref(value):
    owner_module = _owner()
    owner_module._mapping(value, owner_module._REF_KEYS)
    return {'path': owner_module._text(value['path'], owner_module._MAX_PATH),
            'sha256': owner_module._digest(value['sha256'])}


def _code(value):
    owner_module = _owner()
    owner_module._mapping(value, owner_module._CODE_KEYS)
    return {'path': owner_module._text(value['path'], owner_module._MAX_PATH),
            'sha256': owner_module._digest(value['sha256']),
            'code_sha256': owner_module._digest(value['code_sha256'])}


def _refs(value, limit=64):
    if not isinstance(value, list) or len(value) > limit:
        raise ConfigError('type_invalid')
    return [_owner()._ref(item) for item in value]


def _paths(value):
    if not isinstance(value, list):
        raise ConfigError('type_invalid')
    paths = []
    for item in value:
        path = _owner()._text(item, _owner()._MAX_PATH)
        if '*' in path or '?' in path:
            raise ConfigError('type_invalid')
        paths.append(path)
    if len(set(paths)) != len(paths):
        raise ConfigError('identity_conflict')
    return paths


def _goal_context(value, require_step=True):
    owner_module = _owner()
    owner_module._mapping(value, owner_module.GOAL_CONTEXT_KEYS)
    work_ref = owner_module._text(value['work_ref'])
    if require_step and not work_ref.startswith('step:'):
        raise ConfigError('type_invalid')
    return {'goal_id': owner_module._text(value['goal_id']),
            'project_id': owner_module._text(value['project_id']),
            'binding_digest': owner_module._digest(value['binding_digest']),
            'work_ref': work_ref, 'action': owner_module._text(value['action']),
            'plan_ref': owner_module._ref(value['plan_ref']),
            'write_paths': owner_module._paths(value['write_paths']),
            'acceptance_ref': owner_module._ref(value['acceptance_ref']),
            'role_resource_ref': owner_module._ref(value['role_resource_ref'])}


def _bool(value):
    if type(value) is not bool:
        raise ConfigError('type_invalid')
    return value


def _head_identity(value):
    owner_module = _owner()
    owner_module._mapping(value, frozenset({'commit', 'tree'}))
    return {'commit': owner_module._git_sha(value['commit']),
            'tree': owner_module._git_sha(value['tree'])}
