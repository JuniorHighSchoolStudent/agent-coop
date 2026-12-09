"""C1 绑定生命周期入口：纯 plan、零写 O3、intent/bootstrap/receipt 与 orphan。

只编排既有公开门面；校验、来源与授权判断全部委派 onboarding_binding。
"""
import copy
import json
import uuid
from pathlib import Path

from agent_coop import onboarding_binding as binding
from agent_coop.authority_guard import ConfigError
from agent_coop.paths import canonical_absolute, write_json
from agent_coop.resource_policy import controller_binding
from agent_coop.store import Store, canonical_digest

INTENT_NAME = 'c1-bootstrap-intent.json'
RECEIPT_NAME = 'c1-bootstrap-receipt.json'
RUNTIME_NAME = '.runtime'


def plan_binding(project_binding, documents, acceptance_documents,
                 initial_config, steps, *, excluded_store_digests):
    """纯函数：一次 opaque identity，不触碰 Store 或文件。"""
    if not isinstance(project_binding, dict):
        raise ConfigError('type_invalid')
    binding._object(documents, binding.DOCUMENT_KEYS)
    if not isinstance(acceptance_documents, list) or not acceptance_documents:
        raise ConfigError('type_invalid')
    if not isinstance(initial_config, dict):
        raise ConfigError('type_invalid')
    if not isinstance(steps, (list, tuple)):
        raise ConfigError('type_invalid')
    if not isinstance(excluded_store_digests, list):
        raise ConfigError('type_invalid')
    if initial_config.get('authority_scope') != 'stage_store':
        raise ConfigError('plan_unapproved')
    if 'resource_reclaim_policy' in initial_config:
        raise ConfigError('plan_unapproved')
    for key in ('store_identity', 'c1_binding_authority_ref'):
        if key in initial_config:
            raise ConfigError('unknown_field')
    plan = {
        'schema': 'c1-bind-plan/1',
        'project_binding': copy.deepcopy(project_binding),
        'store_identity': 'store:' + uuid.uuid4().hex,
        'initial_config': copy.deepcopy(initial_config),
        'steps': [step for step in steps],
        'documents': copy.deepcopy(documents),
        'acceptance_documents': copy.deepcopy(acceptance_documents),
        'write_paths': list(binding.WRITE_PATHS),
        'excluded_store_digests': list(excluded_store_digests),
    }
    plan['plan_digest'] = canonical_digest(plan)
    return binding.validate_plan(plan)


def _controller_binding(callback):
    try:
        return controller_binding(callback)
    except (ValueError, TypeError):
        raise ConfigError('plan_unapproved')


def _observations(root):
    base = Path(root)
    result = []
    for name in (INTENT_NAME, RECEIPT_NAME, RUNTIME_NAME):
        path = canonical_absolute(base / name)
        if Path(path).exists():
            raise ConfigError('ownership_conflict')
        result.append({'path': path, 'state': 'absent'})
    return result


def _collect(value):
    if isinstance(value, dict):
        if set(value) == {'path', 'sha256'}:
            yield value
        for item in value.values():
            yield from _collect(item)
    elif isinstance(value, list):
        for item in value:
            yield from _collect(item)


def _verified_refs(plan_ref, authority_ref, approval_ref):
    approval = binding.read_json_ref(approval_ref)
    refs = [plan_ref, authority_ref, approval_ref] + list(_collect(approval))
    out, seen = [], set()
    for ref in refs:
        binding.read_bytes(ref)
        key = (ref['path'], ref['sha256'])
        if key not in seen:
            seen.add(key)
            out.append(copy.deepcopy(ref))
    return out


def dry_run_binding(plan_ref, authority_ref, *, controller_check):
    """零写 O3：只读核 plan/A/原件与目标全 absent，返回结构化观察。"""
    plan = binding.read_json_ref(plan_ref)
    binding.validate_plan(plan)
    authority = binding.read_json_ref(authority_ref)
    binding.validate_authority(authority, plan)
    observations = _observations(authority['root'])
    subject = binding.controller_subject(
        'c1_dry_run', root=authority['root'],
        store_identity=plan['store_identity'],
        plan_digest=plan['plan_digest'], authority_ref=authority_ref)
    binding.invoke_controller(
        controller_check, 'c1_dry_run', subject,
        declared_binding=authority['controller_binding'],
        controller_id=authority['controller_id'],
        actor_id=authority['receiver_id'])
    dry_run = {
        'schema': 'c1-bind-dry-run/1',
        'plan_digest': plan['plan_digest'],
        'authority_ref': copy.deepcopy(authority_ref),
        'store_identity': plan['store_identity'],
        'target_observations': observations,
        'write_paths': list(plan['write_paths']),
        'verified_input_refs': _verified_refs(
            plan_ref, authority_ref, authority['approval_ref']),
        'producer_binding': controller_binding(dry_run_binding),
    }
    dry_run['proof_digest'] = canonical_digest(dry_run)
    return dry_run


def _require_request_plan(request, plan):
    if (request['binding_digest'] != canonical_digest(plan['project_binding'])
            or request['project_id'] != plan['project_binding'].get(
                'project_id')):
        raise ConfigError('plan_digest_mismatch')


def _intent(request, plan, authority):
    return {
        'schema': 'c1-bind-intent/1',
        'request_digest': canonical_digest(request),
        'plan_digest': plan['plan_digest'],
        'store_identity': plan['store_identity'],
        'actor_id': authority['author_id'],
        'authority_ref': copy.deepcopy(request['authority_ref']),
        'execution_authority_ref': copy.deepcopy(
            request['execution_authority_ref']),
        'write_paths': list(plan['write_paths']),
        'recovery': 'preserve_objects_and_stop',
    }


def _receipt(request, plan, result, intent_path):
    return {
        'schema': 'c1-bind-receipt/1',
        'request_digest': canonical_digest(request),
        'store_identity': plan['store_identity'],
        'binding_digest': request['binding_digest'],
        'registration_record_digest': result['item_digest'],
        'registered_revision': result['store_revision'],
        'intent_ref': binding.file_ref(intent_path),
    }


def _key(prefix, plan_digest, suffix=None):
    value = prefix + '-' + plan_digest[:24]
    if suffix is not None:
        value += '-' + str(suffix)
    return value[:128]


def _prepare(store, kind, document, plan_digest):
    store.prepare_release(
        {'schema': 'release-prepare-request/1',
         'idempotency_key': _key('c1-' + kind, plan_digest),
         'object_kind': kind,
         'document': copy.deepcopy(document)},
        expected_revision=store.read()['revision'], existing_only=True)


def _append(store, evidence, plan_digest):
    store.append_acceptance_evidence(
        {'schema': 'acceptance-evidence-request/1',
         'idempotency_key': _key(
             'c1-acceptance', plan_digest, evidence['evidence_id']),
         'document': copy.deepcopy(evidence)},
        expected_revision=store.read()['revision'], existing_only=True)


def _replay(request, plan, receipt_path):
    try:
        receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
        binding._object(receipt, binding.RECEIPT_KEYS)
    except (OSError, ValueError, ConfigError):
        raise ConfigError('ownership_conflict')
    if (receipt.get('schema') != 'c1-bind-receipt/1'
            or receipt.get('request_digest') != canonical_digest(request)
            or receipt.get('store_identity') != plan['store_identity']
            or receipt.get('binding_digest') != request['binding_digest']):
        raise ConfigError('ownership_conflict')
    binding.read_bytes(receipt['intent_ref'])
    state = Store(receipt_path.parent).read()
    records = (state.get('data') or {}).get('project_bindings') or []
    found = [record for record in records if record.get('record_digest')
             == receipt.get('registration_record_digest')]
    if (len(found) != 1 or found[0].get('store_revision')
            != receipt.get('registered_revision')):
        raise ConfigError('ownership_conflict')
    return {
        'schema': 'store-managed-write-result/1',
        'decision': 'idempotent',
        'code': 'idempotent_same_digest',
        'collection': 'project_bindings',
        'item_digest': receipt['registration_record_digest'],
        'request_digest': canonical_digest(request),
        'store_revision': receipt['registered_revision'],
    }


def _authorize_register(request, plan, authority, execution, controller_check):
    """首写前复用 register 主体动态授权；拒绝时零文件/零 SQLite/零 lock。"""
    subject = binding.controller_subject(
        'c1_register', root=authority['root'],
        store_identity=plan['store_identity'],
        plan_digest=plan['plan_digest'],
        request_digest=canonical_digest(request),
        authority_ref=request['authority_ref'],
        dry_run_ref=request['dry_run_ref'],
        execution_authority_ref=request['execution_authority_ref'],
        executor_ref=execution['executor_ref'])
    binding.invoke_controller(
        controller_check, 'c1_register', subject,
        declared_binding=execution['controller_binding'],
        controller_id=execution['controller_id'],
        actor_id=execution['receiver_id'])


def apply_binding(request, *, executor_ref, controller_check):
    """固定链：只读复核→intent→唯一 initialize→载体→register→receipt。"""
    binding.validate_request(request)
    plan = binding.read_json_ref(request['plan_ref'])
    binding.validate_plan(plan)
    _require_request_plan(request, plan)
    authority = binding.read_json_ref(request['authority_ref'])
    binding.validate_authority(authority, plan)
    dry_run = binding.read_json_ref(request['dry_run_ref'])
    binding.validate_dry_run(
        dry_run, plan, request['authority_ref'],
        producer_binding=controller_binding(dry_run_binding))
    execution = binding.read_json_ref(request['execution_authority_ref'])
    binding.validate_execution_authority(
        execution, plan, request, dry_run=dry_run,
        expected_executor=executor_ref)
    actual = _controller_binding(controller_check)
    if (authority['controller_binding'] != actual
            or execution['controller_binding'] != actual):
        raise ConfigError('plan_unapproved')
    root = Path(authority['root'])
    receipt_path = root / RECEIPT_NAME
    intent_path = root / INTENT_NAME
    store = Store(root)
    if receipt_path.exists():
        return _replay(request, plan, receipt_path)
    if (intent_path.exists() or (root / RUNTIME_NAME).exists()
            or store.db_path.exists()):
        raise ConfigError('bootstrap_orphan')
    _authorize_register(request, plan, authority, execution, controller_check)
    write_json(intent_path, _intent(request, plan, authority), exclusive=True)
    config = copy.deepcopy(plan['initial_config'])
    config['c1_binding_authority_ref'] = copy.deepcopy(request['authority_ref'])
    config['store_identity'] = plan['store_identity']
    store.initialize(config, list(plan['steps']))
    _prepare(store, 'global-config-revision',
             plan['documents']['global_config'], plan['plan_digest'])
    _prepare(store, 'project-role-spec-revision',
             plan['documents']['role_spec'], plan['plan_digest'])
    for evidence in plan['acceptance_documents']:
        _append(store, evidence, plan['plan_digest'])
    _prepare(store, 'assignment-revision',
             plan['documents']['assignment'], plan['plan_digest'])
    result = store.register_project_binding(
        request, expected_revision=store.read()['revision'],
        controller_check=controller_check)
    if result.get('decision') not in ('appended', 'idempotent'):
        raise ConfigError('ownership_conflict')
    write_json(receipt_path, _receipt(request, plan, result, intent_path),
               exclusive=True)
    return result
