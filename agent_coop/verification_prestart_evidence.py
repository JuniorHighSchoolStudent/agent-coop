"""verification prestart successor 证明 owner：capture/proof/identity/successor 闭集校验。

只服务 ``recover_prestart`` 的 ``recovery_kind='verification_prestart_successor'``：
原 capture JSON 仅是 runtime_capture opaque DTO：复算字节/摘要/生产者/custody root+permit，
再与原 signed reserve/permit/start 及真实 manifest argv/cwd/log_dir 逐值连接；不接受任意
dict、caller bool、伪 opaque 或伪 native stop。身份同链 root/config/project/binding/work/
attempt/claim/epoch/reg/reserve/permit/start；V-only 后继全新 spec/attempt/session/prompt/
manifest 与严格 policy successor。
"""
import hashlib
import json

from agent_coop.authority_guard import ConfigError

PROOF_SCHEMA = 'verification-prestart-successor/1'
PROOF_KIND = 'bounded_verification_prestart_successor'
CAPTURE_SCHEMA = 'project-prestart-capture/1'
DECISION = 'ACCEPT_VERIFICATION_PRESTART_SUCCESSOR'
BOUNDARY, CONCLUSION = 'before_popen_call', 'not_started'
PROOF_KEYS = frozenset({
    'schema', 'proof_kind', 'root', 'store_identity', 'config_digest',
    'project_id', 'binding_digest', 'work_ref', 'attempt_id', 'claim_id', 'epoch',
    'registration_record_digest', 'reservation_record_digest',
    'permit_record_digest', 'start_record_digest', 'failed_revision',
    'unknown_record_digest', 'manifest_ref', 'capture_ref', 'capture_digest',
    'store_root_digest', 'producer_binding', 'composition_ref',
    'previous_work_spec_ref', 'successor_work_spec_ref', 'previous_policy_ref',
    'successor_policy_ref', 'successor_manifest_ref', 'new_attempt_id',
    'new_session_id', 'new_prompt_ref', 'original_result_ref', 'attestor_id',
    'source_refs', 'input_refs', 'boundary', 'conclusion', 'subject_digest',
    'review_refs', 'supervision_ref'})
_CAPTURE_KEYS = frozenset({
    'schema', 'boundary', 'conclusion', 'custody', 'producer_binding',
    'argv_digest', 'cwd_digest', 'log_dir_digest', 'exception_type',
    'exception_frame', 'capture_digest'})
_CUSTODY_KEYS = frozenset({
    'kind', 'type', 'permit_record_digest', 'store_root_digest'})


def _digest_text(value):
    return hashlib.sha256(str(value).encode('utf-8')).hexdigest()


def _capture_digest(payload):
    body = {key: value for key, value in payload.items() if key != 'capture_digest'}
    encoded = json.dumps(body, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


def _payload(proof):
    """原 opaque capture 真实正文：字节/闭集/摘要/生产者/custody root+permit 全校验。"""
    from pathlib import Path
    from agent_coop import project_execution_contracts as contracts, resource_policy
    try:
        payload = json.loads(resource_policy.read_ref(contracts._ref(proof['capture_ref'])))
    except (TypeError, ValueError) as exc:
        raise ConfigError('verification_prestart_capture') from exc
    contracts._mapping(payload, _CAPTURE_KEYS)
    if (payload['schema'] != CAPTURE_SCHEMA or payload['boundary'] != BOUNDARY
            or payload['conclusion'] != CONCLUSION
            or _capture_digest(payload) != contracts._digest(payload['capture_digest'])
            or payload['capture_digest'] != proof['capture_digest']):
        raise ConfigError('verification_prestart_capture')
    custody = payload['custody']
    contracts._mapping(custody, _CUSTODY_KEYS)
    if (custody['kind'] not in ('c4', 'm_wrapper')
            or not isinstance(custody['type'], str)
            or custody['permit_record_digest'] != proof['permit_record_digest']
            or custody['store_root_digest'] != proof['store_root_digest']
            or proof['store_root_digest'] != _digest_text(proof['root'])):
        raise ConfigError('verification_prestart_custody')
    producer = contracts._code(proof['producer_binding'])
    if contracts._code(payload['producer_binding']) != producer:
        raise ConfigError('verification_prestart_producer')
    resource_policy.read_ref({'path': producer['path'], 'sha256': producer['sha256']})
    for key in ('argv_digest', 'cwd_digest', 'log_dir_digest'):
        contracts._digest(payload[key])
    frame = payload['exception_frame']
    if (not isinstance(payload['exception_type'], str)
            or not isinstance(frame, dict)
            or set(frame) != {'path', 'sha256', 'function', 'line'}
            or not isinstance(frame['function'], str)
            or type(frame['line']) is not int or frame['line'] < 0):
        raise ConfigError('verification_prestart_frame')
    contracts._digest(frame['sha256'])
    try:
        data = Path(contracts._text(frame['path'], 4096)).read_bytes()
    except OSError as exc:
        raise ConfigError('verification_prestart_frame') from exc
    if hashlib.sha256(data).hexdigest() != frame['sha256']:
        raise ConfigError('verification_prestart_frame')
    return payload


def _reviews(proof):
    """复用既有两席内容票 + SUP 模板；绑定本 kind decision 与 subject。"""
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_prestart_evidence as evidence
    refs = proof['review_refs']
    if not isinstance(refs, list) or len(refs) != 2:
        raise ConfigError('verification_prestart_review_count')
    subject, attestor = proof['subject_digest'], contracts._text(proof['attestor_id'])
    seen = set()
    for ref in refs:
        evidence.verified_ref(ref)
        opinion = evidence.read(ref)
        contracts._mapping(opinion, evidence.REVIEW_KEYS)
        if (opinion['schema'] != evidence.REVIEW_SCHEMA
                or opinion['decision'] != DECISION or opinion['role'] != 'content'
                or contracts._digest(opinion['subject_digest']) != subject):
            raise ConfigError('verification_prestart_review')
        reviewer = contracts._text(opinion['reviewer_id'])
        if reviewer == attestor or reviewer in seen:
            raise ConfigError('verification_prestart_review_independence')
        seen.add(reviewer)
    evidence.verified_ref(proof['supervision_ref'])
    supervision = evidence.read(proof['supervision_ref'])
    contracts._mapping(supervision, evidence.SUPERVISION_KEYS)
    supervisor = contracts._text(supervision['supervisor_id'])
    if (supervision['schema'] != evidence.SUPERVISION_SCHEMA
            or supervision['decision'] != evidence.SUPERVISION_DECISION
            or contracts._digest(supervision['subject_digest']) != subject
            or supervisor in seen or supervisor == attestor):
        raise ConfigError('verification_prestart_supervision')


def _runtime_sources(anchor, active, memo):
    """本次调用内遍历准确 runtime 继承图；所有 component 字节复核，循环拒绝。"""
    from agent_coop import project_execution_contracts as contracts, resource_policy
    from agent_coop import project_execution_read as reader
    from agent_coop.paths import canonical_absolute
    anchor = contracts._ref(anchor)
    path = canonical_absolute(anchor['path'])
    identity = (path, anchor['sha256'])
    if path in active:
        raise ConfigError('verification_prestart_runtime_cycle')
    if identity in memo:
        return memo[identity]
    active.add(path)
    document = reader.read_json_ref(anchor)
    components = document.get('component_refs')
    parents = document.get('inherited_runtime_refs', [])
    if not isinstance(components, list) or not isinstance(parents, list):
        raise ConfigError('verification_prestart_runtime')
    sources = set()
    for item in components:
        ref = contracts._ref(item)
        resource_policy.read_ref(ref)
        sources.add((canonical_absolute(ref['path']), ref['sha256']))
    for name in ('parent_runtime_ref', 'inherited_runtime_ref'):
        if document.get(name) is not None:
            parents = parents + [document[name]]
    if document.get('dependency_custody_ref') is not None:
        resource_policy.read_ref(contracts._ref(document['dependency_custody_ref']))
    for parent in parents:
        sources.update(_runtime_sources(parent, active, memo))
    active.remove(path)
    memo[identity] = sources
    return sources


def _effective_producer(runtime, producer, sources):
    """按 descriptor 明示 package_paths 顺序找有效 owner；不 import/execute 源码。"""
    from pathlib import Path
    from agent_coop.paths import canonical_absolute
    from agent_coop import project_execution_contracts as contracts, resource_policy
    roots = runtime.get('package_paths')
    if not isinstance(roots, list) or not roots:
        raise ConfigError('verification_prestart_runtime_paths')
    roots = [Path(canonical_absolute(contracts._text(p, contracts._MAX_PATH))) for p in roots]
    target = Path(canonical_absolute(producer['path']))
    relative = set()
    for root in roots:
        try:
            relative.add(target.relative_to(root))
        except ValueError:
            continue
    if len(relative) != 1:
        raise ConfigError('verification_prestart_producer_owner')
    name = relative.pop()
    for root in roots:
        path = Path(canonical_absolute(root / name))
        if path.is_file():
            ref = {'path': path.as_posix(), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
            resource_policy.read_ref(ref)
            if ((ref['path'], ref['sha256']) not in sources
                    or path != target or ref['sha256'] != producer['sha256']):
                raise ConfigError('verification_prestart_producer_owner')
            return
    raise ConfigError('verification_prestart_producer_owner')


def _modern_producer(store, state, proof):
    """只认原 signed registration 的现代 SourceUse/旧 Root grant 与已收有效 runtime。"""
    from agent_coop import project_execution as execution, work_dispatch as dispatch
    from agent_coop import project_execution_read as reader, project_prestart_evidence as evidence
    from agent_coop import project_execution_contracts as contracts
    from agent_coop.paths import canonical_absolute
    registration = reader.signed_envelope(reader.by_digest(state, proof['registration_record_digest']))
    document = reader.document(registration)
    observation = document['observation']
    if (document['axis'] != 'work_dispatch'
            or observation.get('source_use_ref') != contracts._ref(proof['composition_ref'])):
        raise ConfigError('verification_prestart_original_source')
    authority = execution._verify_mode(store, state, registration)
    if (canonical_absolute(authority['root']) != canonical_absolute(store.root)
            or authority['project_id'] != proof['project_id']
            or authority['binding_digest'] != proof['binding_digest']
            or document['source'] != authority['receiver_id']):
        raise ConfigError('verification_prestart_original_authority')
    source = reader.read_json_ref(proof['composition_ref'])
    dispatch._load_source_use(proof['composition_ref'], observation['authority_ref'],
                              authority, observation['operation'])
    evidence.validate_code_reception(source['code_reception_ref'],
                                     authority['receiver_id'], source['source_head'])
    code = reader.read_json_ref(source['code_reception_ref'])
    runtime_ref = contracts._ref(code.get('runtime_ref'))
    if runtime_ref not in source['source_refs']:
        raise ConfigError('verification_prestart_runtime_membership')
    runtime = reader.read_json_ref(runtime_ref)
    if runtime.get('source_head') != source['source_head']:
        raise ConfigError('verification_prestart_runtime_head')
    sources = _runtime_sources(runtime_ref, set(), {})
    _effective_producer(runtime, contracts._code(proof['producer_binding']), sources)


def _producer(store, state, proof):
    from agent_coop import project_prestart_evidence as evidence, work_dispatch
    document = evidence.read(proof['composition_ref'])
    if isinstance(document, dict) and document.get('schema') == work_dispatch.SOURCE_USE_SCHEMA:
        _modern_producer(store, state, proof)
    else:
        evidence._legacy_producer(proof)


def _identity(store, state, request, observation, proof):
    """原 root/config/project/binding/work/attempt/claim/epoch/reg/reserve/permit/start 同链。"""
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_execution_read as reader
    from agent_coop.paths import canonical_absolute
    config = state.get('config') or {}
    if (canonical_absolute(proof['root']) != canonical_absolute(store.root)
            or _digest_text(store.root) != proof['store_root_digest']):
        raise ConfigError('verification_prestart_root')
    if (proof['store_identity'] != config.get('store_identity')
            or proof['config_digest'] != state.get('config_digest')):
        raise ConfigError('verification_prestart_config')
    context = reader.permit_context(None, state, proof['permit_record_digest'], False)
    permit_obs = reader.document(context['permit_record'])['observation']
    reserve = reader.execution_op(state, permit_obs['reservation_record_digest'], 'reserve')
    reserved = reader.document(reserve)['observation']
    spec = context['work_spec']
    if (spec['execution_kind'] != 'verification_command'
            or spec['work_ref'] != request['work_ref']
            or proof['work_ref'] != request['work_ref']
            or proof['attempt_id'] != context['attempt_id']
            or proof['claim_id'] != context['claim_id']
            or proof['epoch'] != context['epoch']
            or proof['project_id'] != spec['project_id']
            or proof['binding_digest'] != spec['execution_root_ref']['binding_digest']
            or proof['registration_record_digest'] != reserved['registration_record_digest']
            or proof['registration_record_digest'] != observation['registration_record_digest']
            or proof['reservation_record_digest'] != permit_obs['reservation_record_digest']
            or proof['start_record_digest'] != context['start_record_digest']
            or proof['failed_revision'] != observation['failed_revision']
            or proof['unknown_record_digest'] != observation['unknown_record_digest']):
        raise ConfigError('verification_prestart_identity')
    unknown = reader.document(reader.by_digest(state, observation['unknown_record_digest']))
    if (unknown.get('axis') != 'process'
            or unknown.get('work_ref') != request['work_ref']
            or (unknown.get('observation') or {}).get('exit_code') is not None):
        raise ConfigError('verification_prestart_unknown')
    manifest = reader.validated(proof['manifest_ref'],
                                contracts.validate_launch_manifest,
                                'launch_manifest_invalid')
    if manifest != context['launch_manifest']:
        raise ConfigError('verification_prestart_manifest')
    return {'spec': spec, 'manifest': manifest, 'reserve': reserve}


def _successor(proof, old_spec, old_manifest):
    """V-only 后继：全新 spec/attempt/session/prompt/manifest 与严格 policy successor。"""
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_execution_custody as custody
    from agent_coop import project_execution_read as reader, resource_policy
    from agent_coop import pipeline_acceptance_contracts as policies
    successor = reader.validated(proof['successor_work_spec_ref'],
                                 contracts.validate_work_spec, 'work_spec_invalid')
    contracts.validate_amendment_specs(old_spec, successor)
    old_policy = policies.validate_policy(reader.read_json_ref(proof['previous_policy_ref']))
    new_policy = policies.validate_policy(reader.read_json_ref(proof['successor_policy_ref']))
    policies.validate_policy_successor(old_policy, new_policy)
    if (successor == old_spec
            or proof['successor_work_spec_ref'] == proof['previous_work_spec_ref']
            or proof['new_attempt_id'] == proof['attempt_id']
            or old_manifest['session_id'] == proof['new_session_id']
            or new_policy['author_work_ref'] != old_policy['author_work_ref']):
        raise ConfigError('verification_prestart_successor')
    manifest = reader.validated(proof['successor_manifest_ref'],
                                contracts.validate_launch_manifest,
                                'launch_manifest_invalid')
    if (successor['execution_kind'] != 'verification_command'
            or manifest['execution_kind'] != 'verification_command'
            or manifest['resolved_work_spec_ref']
            != contracts._ref(proof['successor_work_spec_ref'])
            or manifest['session_id'] != proof['new_session_id']
            or manifest['prompt_ref'] != proof['new_prompt_ref']
            or manifest['input_bundle_ref'] != successor['input_bundle_ref']
            or manifest['cwd'] != successor['execution_root_ref']['workspace_root']
            or manifest['log_dir'] == old_manifest['log_dir']):
        raise ConfigError('verification_prestart_successor')
    custody.host_binding(manifest)
    resource_policy.read_ref(proof['new_prompt_ref'])
    for item in successor['input_refs']:
        resource_policy.read_ref(item['ref'])


def validate_proof(store, state, request, observation):
    """历史可重核：不要求旧 failed/claim 当前复活；逐值复核 capture/original/new。"""
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_prestart_evidence as evidence
    from agent_coop.store import canonical_digest
    proof = evidence.read(observation['evidence_ref'])
    contracts._mapping(proof, PROOF_KEYS)
    if proof['schema'] != PROOF_SCHEMA or proof['proof_kind'] != PROOF_KIND:
        raise ConfigError('verification_prestart_proof_kind')
    if proof['boundary'] != BOUNDARY or proof['conclusion'] != CONCLUSION:
        raise ConfigError('verification_prestart_boundary')
    body = {key: value for key, value in proof.items()
            if key not in ('subject_digest', 'review_refs', 'supervision_ref')}
    if contracts._digest(proof['subject_digest']) != canonical_digest(body):
        raise ConfigError('verification_prestart_subject')
    payload = _payload(proof)
    linked = _identity(store, state, request, observation, proof)
    manifest = linked['manifest']
    argument_digest = hashlib.sha256(json.dumps(
        manifest['argv'], sort_keys=True,
        separators=(',', ':')).encode('utf-8')).hexdigest()
    if (payload['cwd_digest'] != _digest_text(manifest['cwd'])
            or payload['log_dir_digest'] != _digest_text(manifest['log_dir'])
            or payload['argv_digest'] != argument_digest):
        raise ConfigError('verification_prestart_launch')
    _producer(store, state, proof)
    _successor(proof, linked['spec'], manifest)
    for ref in (proof['composition_ref'], proof['original_result_ref']):
        evidence.verified_ref(ref)
    for group in (proof['source_refs'], proof['input_refs']):
        if not isinstance(group, list) or not group:
            raise ConfigError('verification_prestart_refs')
        for item in group:
            evidence.verified_ref(item)
    _reviews(proof)
    return proof
