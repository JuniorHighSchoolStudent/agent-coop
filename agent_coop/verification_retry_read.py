"""失败 verification 后继只读资格：原执行/作者/新输入/历史授权。

具名 Native 后继作者；原 Grok 18turn 无写交付不迁票。候选未接收。
仅读取已收 LC 与准确冻结 Ref；不写 Store/文件、不启动进程、不缓存跨次判定。
"""
import copy

from agent_coop import project_execution_contracts as contracts
from agent_coop import project_execution_read as reader, work_dispatch as dispatch
from agent_coop import pipeline_acceptance_contracts as policy_contracts
from agent_coop import terminal_provenance as provenance, resource_policy
from agent_coop.authority_guard import ConfigError
from agent_coop.store import Store, canonical_digest

OPERATION = contracts.RETRY_VERIFICATION_OPERATION
_FRAME = ('schema', 'axis', 'work_ref', 'source', 'parent_work_ref', 'evidence_refs')
_INHERITED = frozenset({'action', 'previous_recovery_digest', 'grant_ref'})


def _rows(state):
    from agent_coop import store_lifecycle
    rows = store_lifecycle._load_rows(state)[1]
    if any(row['store_revision'] > state['revision'] for row in rows):
        raise ConfigError('verification_retry_future_receipt')
    return rows


def _request(row):
    value = contracts.validate_execution_request({
        'schema': contracts.EXECUTION_SCHEMA,
        'idempotency_key': row['idempotency_key'], **reader.document(row)})
    if canonical_digest(value) != row['request_digest']:
        raise ConfigError('verification_retry_receipt_unproven')
    return value


def _policy(ref):
    return policy_contracts.validate_policy(reader.read_json_ref(ref))


def _step(state, work_ref, status):
    matches = [x for x in state.get('steps') or [] if x.get('name') == work_ref[5:]]
    if len(matches) != 1 or matches[0].get('status') != status:
        raise ConfigError('verification_retry_stage_unproven')
    return matches[0]


def _accepted_author(store, state, policy, *, terminal_digest=None, spec_ref=None):
    from agent_coop import pipeline_runtime, delivery_view, reconciliation
    terminal = pipeline_runtime._author_terminal(state, policy)
    document = terminal['document']
    if terminal_digest is not None and terminal['record_digest'] != terminal_digest:
        raise ConfigError('verification_retry_author_mismatch')
    if document.get('work_ref') != policy['author_work_ref']:
        raise ConfigError('verification_retry_author_mismatch')
    _step(state, document['work_ref'], 'done')
    context = delivery_view._author(store, terminal['record_digest'])
    if context['document'] != document:
        raise ConfigError('verification_retry_author_mismatch')
    receipt = reader.read_execution_receipt(store, document['execution_receipt_digest'])
    stopped = reader.document(receipt)['observation']
    permit = reader.permit_context(store, state, stopped['permit_record_digest'], True)
    registered = dispatch.read_registered_work(store, state, document['work_ref'])
    actual_ref = permit['launch_manifest']['resolved_work_spec_ref']
    if (registered['work_spec_ref'] != actual_ref
            or (spec_ref is not None and actual_ref != spec_ref)
            or permit['work_spec']['execution_kind'] != 'model'
            or permit['attempt_id'] != document['attempt_id']
            or permit['launch_manifest']['session_id'] != document['session_id']
            or not reconciliation.qualified_release_pair(state, permit['claim'])):
        raise ConfigError('verification_retry_author_binding')
    release = [row for row in reader.project_rows(state, 'release')
               if reader.document(row)['observation'].get('execution_receipt_digest')
               == receipt['record_digest']]
    if len(release) != 1:
        raise ConfigError('verification_retry_author_release')
    for item in permit['work_spec']['input_refs']:
        resource_policy.read_ref(item['ref'])
    for ref in stopped['execution_snapshot']['source_refs'] + stopped[
            'execution_snapshot']['artifact_refs']:
        resource_policy.read_ref(ref)
    return terminal


def author_policy_carry(store, state, previous_ref, successor_ref,
                        old_policy_ref, new_policy_ref):
    """只允许完全同一原作者 Ref；历史已接收执行不因新 policy 重写或重执行。"""
    if contracts._ref(previous_ref) != contracts._ref(successor_ref):
        raise ConfigError('verification_retry_author_ref_changed')
    spec = reader.validated(previous_ref, contracts.validate_work_spec, 'work_spec_invalid')
    old, new = _policy(old_policy_ref), _policy(new_policy_ref)
    policy_contracts.validate_policy_successor(old, new)
    if spec['work_ref'] != old['author_work_ref']:
        raise ConfigError('verification_retry_author_work_mismatch')
    _accepted_author(store, state, old, spec_ref=previous_ref)
    return True


def _stopped(store, state, obs, spec):
    from agent_coop import reconciliation, execution_capture, project_execution
    permit = reader.permit_context(store, state, obs['permit_record_digest'], True)
    permit_obs = reader.document(permit['permit_record'])['observation']
    reserved, _spec, registration, _document = project_execution._reserve_for_permit(
        state, permit_obs)
    if (reserved['registration_record_digest'] != obs['registration_record_digest']
            or registration['record_digest'] != obs['registration_record_digest']):
        raise ConfigError('verification_retry_registration_mismatch')
    manifest = permit['launch_manifest']
    if (permit['work_ref'] != spec['work_ref'] or permit['work_spec'] != spec
            or permit['attempt_id'] != obs['old_attempt_id']
            or permit['claim_id'] != obs['claim_id'] or permit['epoch'] != obs['epoch']
            or permit['start_record_digest'] != obs['start_record_digest']
            or manifest['resolved_work_spec_ref'] != obs['work_spec_ref']):
        raise ConfigError('verification_retry_execution_mismatch')
    claim = permit['claim']
    if not reconciliation.qualified_release_pair(state, claim):
        raise ConfigError('verification_retry_release_unproven')
    stop = reader.signed_envelope(reader.by_digest(state, obs['stop_record_digest']))
    stopped = _request(stop)['observation']
    if (stopped['operation'] not in reader.STOP_OPERATIONS
            or stopped['permit_record_digest'] != obs['permit_record_digest']
            or stopped['start_record_digest'] != obs['start_record_digest']
            or stopped['claim_id'] != obs['claim_id'] or stopped['epoch'] != obs['epoch']
            or stopped['attempt_id'] != obs['old_attempt_id']):
        raise ConfigError('verification_retry_stop_unproven')
    native = reader.native_stop(state, stopped['stop_observation_digest'])['observation']
    if not execution_capture.release_complete(stopped['capture'], native):
        raise ConfigError('verification_retry_capture_incomplete')
    release = reader.signed_envelope(reader.execution_op(
        state, obs['release_record_digest'], 'release'))
    released = _request(release)['observation']
    if (released['execution_receipt_digest'] != stop['record_digest']
            or released['permit_record_digest'] != obs['permit_record_digest']
            or released['claim_id'] != obs['claim_id'] or released['epoch'] != obs['epoch']
            or released['attempt_id'] != obs['old_attempt_id']
            or released['reason'] != 'original_process_stopped'
            or not permit['permit_record']['store_revision'] < stop['store_revision']
            <= release['store_revision'] <= state['revision']):
        raise ConfigError('verification_retry_release_unproven')
    return permit, claim, stop, release


def _successor(state, obs, spec, old_policy, new_policy, old_manifest, *, fresh=True):
    from agent_coop import profile_launch_runtime as bridge, project_execution_custody
    successor = reader.validated(obs['successor_work_spec_ref'],
                                contracts.validate_work_spec, 'work_spec_invalid')
    contracts.validate_amendment_specs(spec, successor)
    policy_contracts.validate_policy_successor(old_policy, new_policy)
    manifest = reader.validated(obs['successor_manifest_ref'],
                               contracts.validate_launch_manifest, 'launch_manifest_invalid')
    if (successor == spec or obs['successor_work_spec_ref'] == obs['work_spec_ref']
            or obs['old_attempt_id'] == obs['new_attempt_id']
            or old_manifest['session_id'] == obs['new_session_id']
            or manifest['resolved_work_spec_ref'] != obs['successor_work_spec_ref']
            or manifest['execution_kind'] != 'verification_command'
            or manifest['session_id'] != obs['new_session_id']
            or manifest['prompt_ref'] != obs['new_prompt_ref']
            or manifest['input_bundle_ref'] != successor['input_bundle_ref']
            or manifest['cwd'] != successor['execution_root_ref']['workspace_root']
            or manifest['log_dir'] == old_manifest['log_dir']):
        raise ConfigError('verification_retry_successor_mismatch')
    for row in reader.project_rows(state, 'reserve') if fresh else []:
        if reader.document(row)['observation'].get('attempt_id') == obs['new_attempt_id']:
            raise ConfigError('verification_retry_attempt_used')
    project_execution_custody.host_binding(manifest)
    for ref in (obs['new_prompt_ref'], obs['repair_ref'], obs['goal_ref']):
        resource_policy.read_ref(ref)
    for item in successor['input_refs']:
        resource_policy.read_ref(item['ref'])
    bridge.compile_verification(new_policy, successor, argv=manifest['argv'],
        environment=bridge.environment_from_spec(manifest['environment_spec_ref']),
        host_interpreter_ref=manifest['host_interpreter_ref'])
    return successor, manifest


def verify_subject(store, state, request, obs):
    """新 authorize/consume 同样重核失败链；不授权、不改变状态或历史。"""
    from agent_coop import project_execution, project_delivery_recovery as delivery
    from agent_coop import verification_capture
    normalized = contracts.validate_execution_request(request)
    if normalized['observation'] != obs or obs['operation'] != OPERATION:
        raise ConfigError('verification_retry_shape')
    _rows(state)
    if obs['action'] == 'consume':
        authorize = reader.signed_envelope(reader.by_digest(
            state, obs['previous_recovery_digest']))
        authorized = _request(authorize)
        if (authorized['observation']['operation'] != OPERATION
                or authorized['observation']['action'] != 'authorize'):
            raise ConfigError('verification_retry_authorization_missing')
        _historical_grant(state, authorize, authorized)
    spec = reader.validated(obs['work_spec_ref'], contracts.validate_work_spec,
                            'work_spec_invalid')
    if spec['execution_kind'] != 'verification_command' or spec['work_ref'] != request['work_ref']:
        raise ConfigError('verification_retry_work_mismatch')
    leaf = dispatch.read_registered_work(store, state, request['work_ref'])
    if (leaf['work_spec_ref'] != obs['work_spec_ref']
            or leaf['registration_record']['record_digest'] != obs['registration_record_digest']
            or leaf['pipeline_policy_ref'] != obs['previous_policy_ref']):
        raise ConfigError('verification_retry_registration_mismatch')
    project_execution._verify_mode(store, state, leaf['registration_record'])
    project_execution._check_chain(state, request, None, spec)
    delivery._check_no_conflict(state, request['work_ref'])
    fact = delivery._verify_failed_process(state, request, obs)
    unknown = reader.by_digest(state, obs['unknown_record_digest'])
    if unknown['store_revision'] < obs['failed_revision']:
        raise ConfigError('verification_retry_unknown_stale')
    facts = [x for x in state.get('work_facts') or [] if x.get('work_ref')
             == request['work_ref'] and x.get('semantic_key') == 'process']
    if facts != [fact]:
        raise ConfigError('verification_retry_process_ambiguous')
    from agent_coop import goal_authorization
    context = reader.read_json_ref(obs['goal_ref'])
    if (not isinstance(context, dict) or context.get('project_id') != spec['project_id']
            or context.get('binding_digest') != spec['execution_root_ref']['binding_digest']):
        raise ConfigError('verification_retry_goal_binding')
    goal_authorization.require_begin(store, state, request['work_ref'][5:], context)
    project_execution.require_current_mode(store, state, request['work_ref'])
    old_policy, new_policy = _policy(obs['previous_policy_ref']), _policy(obs['successor_policy_ref'])
    permit, claim, stop, release = _stopped(store, state, obs, spec)
    check = verification_capture._check(old_policy, spec)
    stopped = reader.document(stop)['observation']
    if stopped['producer_binding'] != check['producer_binding']:
        raise ConfigError('verification_retry_producer_mismatch')
    verification_capture._verify_compiled(old_policy, spec, permit['launch_manifest'], check)
    terminal = _accepted_author(store, state, old_policy,
                                terminal_digest=obs['author_terminal_digest'])
    author_snapshot = provenance.validate_snapshot(reader.document(
        reader.read_execution_receipt(store, terminal['document']['execution_receipt_digest'])
    )['observation']['execution_snapshot'])
    snapshot = provenance.validate_snapshot(stopped['execution_snapshot'])
    from agent_coop import project_execution_custody
    if (snapshot['source_refs'] != project_execution_custody.source_refs(spec)
            or snapshot['head_identity'] != author_snapshot['head_identity']
            or snapshot['execution_root_ref'] != spec['execution_root_ref']
            or snapshot['input_digest'] != project_execution_custody.input_digest(spec)):
        raise ConfigError('verification_retry_author_subject_mismatch')
    for ref in snapshot['source_refs'] + snapshot['artifact_refs']:
        resource_policy.read_ref(ref)
    successor, manifest = _successor(state, obs, spec, old_policy, new_policy,
                                      permit['launch_manifest'])
    return {'work_spec': spec, 'fact': fact, 'author_terminal': terminal,
            'old_policy': old_policy, 'new_policy': new_policy,
            'new_work_spec': successor, 'new_manifest': manifest, 'claim': claim,
            'stop': stop, 'release': release, 'manifest': permit['launch_manifest']}


def _historical_grant(state, row, request):
    obs = request['observation']
    authority = dispatch._load_authority(obs['authority_ref'])
    dispatch._load_source_use(obs['source_use_ref'], obs['authority_ref'], authority, OPERATION)
    grant = dispatch._load_grant(obs['grant_ref'], obs['authority_ref'],
                                 obs['source_use_ref'], authority)
    spec = reader.validated(obs['work_spec_ref'], contracts.validate_work_spec, 'work_spec_invalid')
    preimage = copy.deepcopy(request)
    preimage['observation'].pop('grant_ref', None)
    if (grant['expected_revision'] != row['store_revision'] - 1
            or grant['expected_config_digest'] != state['config_digest']
            or grant['request_preimage'] != preimage
            or authority['project_id'] != spec['project_id']
            or authority['binding_digest'] != spec['execution_root_ref']['binding_digest']
            or request['source'] != authority['receiver_id']):
        raise ConfigError('verification_retry_grant_unproven')
    return authority


def consumed_successor(state, work_ref):
    """仅准确已消费、当前相关末叶的后继；原观察正文返回，不增加协议键。"""
    rows = _rows(state)
    candidates = [row for row in rows if reader.document(row).get('axis') == 'project_execution'
                  and reader.document(row).get('work_ref') == work_ref
                  and reader.document(row)['observation'].get('operation') == OPERATION
                  and reader.document(row)['observation'].get('action') == 'consume']
    if not candidates:
        return None
    consume = max(candidates, key=lambda row: row['store_revision'])
    request = _request(consume)
    obs = request['observation']
    authorizes = [row for row in rows if row['record_digest'] == obs['previous_recovery_digest']]
    if len(authorizes) != 1:
        raise ConfigError('verification_retry_authorization_missing')
    authorize = authorizes[0]
    authorized = _request(authorize)
    prior = authorized['observation']
    if (prior['operation'] != OPERATION or prior['action'] != 'authorize'
            or not authorize['store_revision'] < consume['store_revision']
            or any(request[k] != authorized[k] for k in _FRAME)
            or any(obs[k] != prior[k] for k in obs if k not in _INHERITED)):
        raise ConfigError('verification_retry_consume_mismatch')
    if len([row for row in candidates if reader.document(row)['observation'].get(
            'previous_recovery_digest') == obs['previous_recovery_digest']]) != 1:
        raise ConfigError('verification_retry_duplicate_consume')
    _historical_grant(state, authorize, authorized)
    authority = _historical_grant(state, consume, request)
    leaf = dispatch._chain_leaves(state).get(work_ref)
    if leaf is None or leaf['spec_ref'] not in (obs['work_spec_ref'], obs['successor_work_spec_ref']):
        raise ConfigError('verification_retry_stale_successor')
    spec = reader.validated(obs['work_spec_ref'], contracts.validate_work_spec, 'work_spec_invalid')
    # 已消费历史不要求原失败步复活；旧证据与新冻结输入仍逐次复核。
    permit, _claim, stop, _release = _stopped(None, state, obs, spec)
    old, new = _policy(obs['previous_policy_ref']), _policy(obs['successor_policy_ref'])
    _accepted_author(Store(authority['root']), state, old,
                     terminal_digest=obs['author_terminal_digest'])
    from agent_coop import verification_capture
    check = verification_capture._check(old, spec)
    if reader.document(stop)['observation']['producer_binding'] != check['producer_binding']:
        raise ConfigError('verification_retry_producer_mismatch')
    verification_capture._verify_compiled(old, spec, permit['launch_manifest'], check)
    for item in spec['input_refs']:
        resource_policy.read_ref(item['ref'])
    _successor(state, obs, spec, old, new, permit['launch_manifest'], fresh=False)
    return copy.deepcopy(obs)
