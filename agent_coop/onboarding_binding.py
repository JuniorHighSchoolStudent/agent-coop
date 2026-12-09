"""C1 绑定合同的闭合类型、文件来源、摘要与 A/O3/B 授权校验。

纯校验层：不初始化、不事务、不发布。十三键 bundle 与八键 binding 仍只由
profile_launch_contracts 维护，本模块只组装并调用既有 facade 校验。
"""
import copy
import hashlib
import json
import re
from pathlib import PureWindowsPath

from agent_coop.authority_guard import ConfigError
from agent_coop.global_config_set import validate_configuration_set
from agent_coop.paths import canonical_absolute
from agent_coop.profile_launch_policy import validate_admitted_bundle
from agent_coop.resource_policy import controller_binding, read_ref
from agent_coop.store import canonical_digest

SCOPE = 'new_nonproduction_c1'
WRITE_PATHS = ('c1-bootstrap-intent.json', 'c1-bootstrap-receipt.json', '.runtime/')
PLAN_KEYS = frozenset({
    'schema', 'project_binding', 'store_identity', 'initial_config', 'steps',
    'documents', 'acceptance_documents', 'write_paths',
    'excluded_store_digests', 'plan_digest'})
AUTHORITY_KEYS = frozenset({
    'schema', 'plan_digest', 'root', 'store_identity', 'author_id',
    'receiver_id', 'controller_id', 'controller_binding', 'approval_ref',
    'scope'})
DRY_RUN_KEYS = frozenset({
    'schema', 'plan_digest', 'authority_ref', 'store_identity',
    'target_observations', 'write_paths', 'verified_input_refs',
    'producer_binding', 'proof_digest'})
EXECUTION_KEYS = frozenset({
    'schema', 'plan_digest', 'authority_ref', 'dry_run_ref', 'executor_ref',
    'receiver_id', 'controller_id', 'controller_binding', 'approval_ref',
    'scope'})
REQUEST_KEYS = frozenset({
    'schema', 'idempotency_key', 'project_id', 'binding_digest', 'plan_ref',
    'authority_ref', 'dry_run_ref', 'execution_authority_ref'})
DOCUMENT_KEYS = frozenset({'global_config', 'role_spec', 'assignment'})
EXECUTOR_KEYS = frozenset({'commit', 'source_refs'})
CONTROLLER_KEYS = frozenset({'path', 'sha256', 'code_sha256'})
PROVENANCE_KEYS = frozenset({
    'plan_ref', 'authority_ref', 'dry_run_ref', 'execution_authority_ref',
    'document_records', 'acceptance_records'})
RECORD_KEYS = frozenset({
    'schema', 'idempotency_key', 'request_digest', 'store_revision', 'request',
    'bundle', 'provenance', 'record_digest'})
READBACK_KEYS = frozenset({
    'schema', 'project_id', 'binding_digest', 'store_identity',
    'registered_revision', 'observed_revision', 'registration_record_digest',
    'bundle', 'provenance'})
INTENT_KEYS = frozenset({
    'schema', 'request_digest', 'plan_digest', 'store_identity', 'actor_id',
    'authority_ref', 'execution_authority_ref', 'write_paths', 'recovery'})
RECEIPT_KEYS = frozenset({
    'schema', 'request_digest', 'store_identity', 'binding_digest',
    'registration_record_digest', 'registered_revision', 'intent_ref'})
_CONTROLLER_PROOF_KEYS = frozenset({
    'controller_id', 'subject_digest', 'actor_id', 'scope_complete'})
_DIGEST = re.compile(r'^[0-9a-f]{64}$')
_IDENTITY = re.compile(r'^store:[0-9a-f]{32}$')
_COMMIT = re.compile(r'^[0-9a-f]{40}$')


def _object(value, keys):
    if not isinstance(value, dict):
        raise ConfigError('type_invalid')
    if keys - set(value):
        raise ConfigError('missing_field')
    if set(value) - keys:
        raise ConfigError('unknown_field')


def require_id(value):
    if (not isinstance(value, str) or not value or '\n' in value
            or len(value) > 512):
        raise ConfigError('type_invalid')
    return value


def require_digest(value):
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise ConfigError('type_invalid')
    return value


def require_file_ref(ref):
    _object(ref, {'path', 'sha256'})
    if (not isinstance(ref['path'], str) or not ref['path']
            or not PureWindowsPath(ref['path']).is_absolute()):
        raise ConfigError('type_invalid')
    require_digest(ref['sha256'])
    try:
        canonical_absolute(ref['path'])
    except ValueError:
        raise ConfigError('ownership_conflict')
    return ref


def read_bytes(ref):
    require_file_ref(ref)
    try:
        return read_ref(ref)
    except (ValueError, OSError):
        raise ConfigError('source_ref_invalid')


def read_json_ref(ref):
    data = read_bytes(ref)
    try:
        return json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ConfigError('type_invalid')


def file_ref(path):
    path = canonical_absolute(path)
    from pathlib import Path
    sha256 = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    return {'path': path, 'sha256': sha256}


def require_controller_binding(binding):
    _object(binding, CONTROLLER_KEYS)
    require_digest(binding['code_sha256'])
    read_bytes({'path': binding['path'], 'sha256': binding['sha256']})
    return binding


def build_bundle(project_binding, documents, acceptance, *, store_identity,
                 store_revision):
    return {
        'schema': 'admitted-binding-bundle/1',
        'store_identity': store_identity,
        'store_revision': store_revision,
        'project_id': project_binding.get('project_id'),
        'binding_digest': canonical_digest(project_binding),
        'project_binding': copy.deepcopy(project_binding),
        'global_config_digest': project_binding.get('global_config_digest'),
        'role_spec_digest': project_binding.get('role_spec_digest'),
        'assignment_digest': project_binding.get('assignment_digest'),
        'global_config': copy.deepcopy(documents.get('global_config')),
        'role_spec': copy.deepcopy(documents.get('role_spec')),
        'assignment': copy.deepcopy(documents.get('assignment')),
        'acceptance_evidence': copy.deepcopy(acceptance),
    }


def require_consistent_bundle(bundle):
    verdict = validate_admitted_bundle(bundle)
    if verdict.get('decision') != 'match':
        raise ConfigError(verdict.get('code') or 'bundle_consistency_invalid')
    return bundle


def require_configuration_set(documents, acceptance):
    validate_configuration_set(
        documents['global_config'], documents['role_spec'],
        documents['assignment'], acceptance)


def validate_request(request):
    _object(request, REQUEST_KEYS)
    if request['schema'] != 'project-bind-request/1':
        raise ConfigError('schema_unknown')
    require_id(request['idempotency_key'])
    require_id(request['project_id'])
    require_digest(request['binding_digest'])
    for key in ('plan_ref', 'authority_ref', 'dry_run_ref',
                'execution_authority_ref'):
        require_file_ref(request[key])
    return request


def _require_capability_baseline_supported(documents):
    """W0 不实现 capability 入库：任一 baseline 非空在写前固定拒绝。"""
    profiles = documents['global_config'].get('agent_capability_profiles')
    for profile in profiles or ():
        if profile.get('baseline_evidence_refs'):
            raise ConfigError('capability_provenance_unsupported')


def _require_not_excluded(plan):
    """排除名单按三文档与每份接受的规范摘要准入，不用 raw 文件 SHA。"""
    excluded = set(plan['excluded_store_digests'])
    if not excluded:
        return
    documents = plan['documents']
    for kind in ('global_config', 'role_spec', 'assignment'):
        if canonical_digest(documents[kind]) in excluded:
            raise ConfigError('admission_provenance_invalid')
    for evidence in plan['acceptance_documents']:
        if canonical_digest(evidence) in excluded:
            raise ConfigError('admission_provenance_invalid')


def validate_plan(plan):
    _object(plan, PLAN_KEYS)
    if plan['schema'] != 'c1-bind-plan/1':
        raise ConfigError('schema_unknown')
    body = {key: value for key, value in plan.items() if key != 'plan_digest'}
    if plan['plan_digest'] != canonical_digest(body):
        raise ConfigError('plan_digest_mismatch')
    if _IDENTITY.fullmatch(plan['store_identity']) is None:
        raise ConfigError('type_invalid')
    if not isinstance(plan['project_binding'], dict):
        raise ConfigError('type_invalid')
    _object(plan['documents'], DOCUMENT_KEYS)
    steps = plan['steps']
    if (not isinstance(steps, list) or not steps
            or len(set(steps)) != len(steps)
            or any(not isinstance(step, str) or not step for step in steps)):
        raise ConfigError('type_invalid')
    if list(plan['write_paths']) != list(WRITE_PATHS):
        raise ConfigError('ownership_conflict')
    if not isinstance(plan['initial_config'], dict):
        raise ConfigError('type_invalid')
    if not isinstance(plan['acceptance_documents'], list) or not plan[
            'acceptance_documents']:
        raise ConfigError('type_invalid')
    if not isinstance(plan['excluded_store_digests'], list):
        raise ConfigError('type_invalid')
    for digest in plan['excluded_store_digests']:
        require_digest(digest)
    bundle = build_bundle(
        plan['project_binding'], plan['documents'], plan['acceptance_documents'],
        store_identity=plan['store_identity'], store_revision=0)
    require_consistent_bundle(bundle)
    require_configuration_set(plan['documents'], plan['acceptance_documents'])
    _require_capability_baseline_supported(plan['documents'])
    _require_not_excluded(plan)
    return plan


def validate_authority(authority, plan):
    _object(authority, AUTHORITY_KEYS)
    if authority['schema'] != 'c1-bind-authority/1':
        raise ConfigError('schema_unknown')
    for key in ('root', 'author_id', 'receiver_id', 'controller_id'):
        require_id(authority[key])
    if authority['plan_digest'] != plan['plan_digest']:
        raise ConfigError('plan_digest_mismatch')
    if authority['store_identity'] != plan['store_identity']:
        raise ConfigError('ownership_conflict')
    if authority['scope'] != SCOPE:
        raise ConfigError('plan_unapproved')
    if authority['receiver_id'] == authority['author_id']:
        raise ConfigError('plan_unapproved')
    try:
        if canonical_absolute(authority['root']) != authority['root']:
            raise ConfigError('ownership_conflict')
    except ValueError:
        raise ConfigError('ownership_conflict')
    require_controller_binding(authority['controller_binding'])
    approval = read_json_ref(authority['approval_ref'])
    if isinstance(approval, dict):
        if 'plan_digest' in approval and approval['plan_digest'] != plan[
                'plan_digest']:
            raise ConfigError('plan_unapproved')
        if 'receiver_id' in approval and approval['receiver_id'] != authority[
                'receiver_id']:
            raise ConfigError('plan_unapproved')
    return authority


def validate_dry_run(dry_run, plan, authority_ref, *, producer_binding=None):
    _object(dry_run, DRY_RUN_KEYS)
    if dry_run['schema'] != 'c1-bind-dry-run/1':
        raise ConfigError('schema_unknown')
    if dry_run['plan_digest'] != plan['plan_digest']:
        raise ConfigError('plan_digest_mismatch')
    if dry_run['store_identity'] != plan['store_identity']:
        raise ConfigError('ownership_conflict')
    if dry_run['authority_ref'] != authority_ref:
        raise ConfigError('plan_unapproved')
    if producer_binding is not None and dry_run[
            'producer_binding'] != producer_binding:
        raise ConfigError('dry_run_unproven')
    require_controller_binding(dry_run['producer_binding'])
    body = {key: value for key, value in dry_run.items() if key != 'proof_digest'}
    if dry_run['proof_digest'] != canonical_digest(body):
        raise ConfigError('dry_run_unproven')
    if list(dry_run['write_paths']) != list(plan['write_paths']):
        raise ConfigError('ownership_conflict')
    observations = dry_run['target_observations']
    if not isinstance(observations, list) or not observations:
        raise ConfigError('type_invalid')
    for item in observations:
        _object(item, {'path', 'state'})
        if item['state'] != 'absent':
            raise ConfigError('ownership_conflict')
    refs = dry_run['verified_input_refs']
    if not isinstance(refs, list) or not refs:
        raise ConfigError('type_invalid')
    for ref in refs:
        read_bytes(ref)
    return dry_run


def validate_retained_producer(dry_run, executor_ref):
    """重放/只读消费：保留历史 producer 的原 {path,sha256} 必须已收在
    executor.source_refs 内且原字节仍有效。

    复用闭合 controller 形状与 code_sha256 校验；成员缺失为 dry_run_unproven，
    原字节漂移沿 read_bytes 的 source_ref_invalid 拒绝。不导入/执行历史文件，
    不拿 consumer 当前 binding 代历史生产者。
    """
    producer = dry_run['producer_binding']
    _object(producer, CONTROLLER_KEYS)
    require_digest(producer['code_sha256'])
    original = {'path': producer['path'], 'sha256': producer['sha256']}
    require_file_ref(original)
    refs = executor_ref.get('source_refs') if isinstance(executor_ref, dict) else None
    if not isinstance(refs, list) or original not in refs:
        raise ConfigError('dry_run_unproven')
    read_bytes(original)
    return producer


def validate_executor(executor):
    _object(executor, EXECUTOR_KEYS)
    if not isinstance(executor['commit'], str) or _COMMIT.fullmatch(
            executor['commit']) is None:
        raise ConfigError('executor_unreceived')
    refs = executor['source_refs']
    if not isinstance(refs, list) or not refs:
        raise ConfigError('executor_unreceived')
    for ref in refs:
        read_bytes(ref)
    return executor


def validate_execution_authority(execution, plan, request, *, dry_run,
                                 expected_executor=None):
    _object(execution, EXECUTION_KEYS)
    if execution['schema'] != 'c1-bind-execution-authority/1':
        raise ConfigError('schema_unknown')
    if execution['plan_digest'] != plan['plan_digest']:
        raise ConfigError('plan_digest_mismatch')
    if execution['authority_ref'] != request['authority_ref']:
        raise ConfigError('plan_unapproved')
    if execution['dry_run_ref'] != request['dry_run_ref']:
        raise ConfigError('plan_unapproved')
    if execution['scope'] != SCOPE:
        raise ConfigError('plan_unapproved')
    require_id(execution['receiver_id'])
    require_id(execution['controller_id'])
    validate_executor(execution['executor_ref'])
    if (expected_executor is not None
            and execution['executor_ref'] != expected_executor):
        raise ConfigError('executor_unreceived')
    require_controller_binding(execution['controller_binding'])
    approval = read_json_ref(execution['approval_ref'])
    if isinstance(approval, dict):
        if ('actual_o3_digest' in approval
                and approval['actual_o3_digest'] != canonical_digest(dry_run)):
            raise ConfigError('dry_run_unproven')
        if ('producer_binding' in approval
                and approval['producer_binding'] != dry_run['producer_binding']):
            raise ConfigError('dry_run_unproven')
        if ('executor_ref' in approval
                and approval['executor_ref'] != execution['executor_ref']):
            raise ConfigError('executor_unreceived')
    return execution


def controller_subject(action, *, root, store_identity, plan_digest,
                       authority_ref, request_digest=None, dry_run_ref=None,
                       execution_authority_ref=None, executor_ref=None):
    return {
        'action': action,
        'root': root,
        'store_identity': store_identity,
        'plan_digest': plan_digest,
        'request_digest': request_digest,
        'authority_ref': authority_ref,
        'dry_run_ref': dry_run_ref,
        'execution_authority_ref': execution_authority_ref,
        'executor_ref': executor_ref,
    }


def invoke_controller(callback, action, subject, *, declared_binding,
                      controller_id, actor_id):
    try:
        actual = controller_binding(callback)
    except (ValueError, TypeError):
        raise ConfigError('plan_unapproved')
    if actual != declared_binding:
        raise ConfigError('plan_unapproved')
    proof = callback(action, copy.deepcopy(subject))
    _object(proof, _CONTROLLER_PROOF_KEYS)
    if (proof['controller_id'] != controller_id
            or proof['actor_id'] != actor_id
            or proof['scope_complete'] is not True
            or proof['subject_digest'] != canonical_digest(subject)):
        raise ConfigError('plan_unapproved')
    return proof
