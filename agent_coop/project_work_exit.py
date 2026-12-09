"""失败逻辑工作技术退出：受权 Root LC/CAS，不产生业务完成或接收。

唯一新 kind 沿 recover_prestart 承接旧失败与完整已停组；authorizer 只给许可，
consumer 在原事务中退休准确事实并归约 stage。原执行、票据、产物与失败 LC 不改。
"""
import copy

from agent_coop.authority_guard import ConfigError
from agent_coop import project_execution_contracts as contracts
from agent_coop import project_execution_read as reader
from agent_coop.store import canonical_digest

KIND = 'failed_logical_work_exit'
SCHEMA = 'project-work-exit-proof/1'
CONSUME_KEY = 'project-execution:work-exit:consume:'
OBS_KEYS = frozenset({
    'operation', 'action', 'recovery_kind', 'registration_record_digest',
    'failed_revision', 'evidence_ref', 'previous_recovery_digest',
    'goal_context', 'authority_ref', 'source_use_ref', 'grant_ref'})


def validate_observation(value):
    contracts._mapping(value, OBS_KEYS)
    if (value['operation'] != 'recover_prestart'
            or value['recovery_kind'] != KIND
            or value['action'] not in {'authorize', 'consume'}):
        raise ConfigError('work_exit_shape')
    result = copy.deepcopy(value)
    previous = value['previous_recovery_digest']
    if value['action'] == 'authorize':
        if previous is not None:
            raise ConfigError('work_exit_previous')
    else:
        result['previous_recovery_digest'] = contracts._digest(previous)
    for key in ('authority_ref', 'source_use_ref', 'grant_ref', 'evidence_ref'):
        result[key] = contracts._ref(value[key])
    result['registration_record_digest'] = contracts._digest(
        value['registration_record_digest'])
    result['failed_revision'] = contracts._revision(value['failed_revision'])
    result['goal_context'] = contracts._goal_context(value['goal_context'])
    return result


def _group(store, state, work_ref):
    from agent_coop import project_execution, work_dispatch
    registered = work_dispatch.read_registered_work(store, state, work_ref)
    project_execution._verify_mode(store, state, registered['registration_record'])
    spec = registered['work_spec']
    if spec['execution_kind'] != 'review_control':
        raise ConfigError('work_exit_logical_kind')
    refs = [work_ref] + [item['work_ref'] for item in spec['review_children']]
    if len(set(refs)) != len(refs):
        raise ConfigError('work_exit_group')
    # 每个 child 都必须是本父的准确登记成员；不从 caller 传组清单。
    for child in spec['review_children']:
        actual = work_dispatch.read_registered_work(store, state, child['work_ref'])
        if actual['work_spec']['role_instance_id'] != child['role_instance_id']:
            raise ConfigError('work_exit_group')
    return registered, refs


def _settlements(state, refs):
    from agent_coop import reconciliation
    for fact in state.get('work_facts') or []:
        if (fact.get('semantic_key') == 'process'
                and fact.get('disposition') == 'active'
                and fact.get('freshness') == 'unknown'
                and fact.get('work_ref') not in refs):
            raise ConfigError('work_exit_foreign_unknown')
    loaded = reconciliation._registry(state)
    if loaded is None:
        raise ConfigError('work_exit_registry')
    claims, observations = loaded
    if any(not reconciliation.qualified_release_pair(state, item)
           for item in claims):
        raise ConfigError('work_exit_writer')
    selected = [item for item in claims if item['work_ref'] in refs]
    ids = {item['claim_id'] for item in selected}
    return {'claims': copy.deepcopy(selected),
            'native_observations': copy.deepcopy([
                item for item in observations if item['claim_id'] in ids])}


def _goal(store, state, context, refs, successors):
    from agent_coop import goal_authorization, goal_scope
    if context.get('action') != 'advance' or context.get('work_ref') != refs[0]:
        raise ConfigError('work_exit_goal')
    goal_authorization.require_action(store, state, context)
    row = goal_scope.latest_row(state, context['goal_id'])
    scope = row['document']['observation']['scope']
    entries = {item['work_ref']: item for item in scope['work_scopes']}
    if any(set(entries.get(ref, {}).get('actions', []))
           & {'claim', 'permit', 'dispatch', 'accept'} for ref in refs):
        raise ConfigError('work_exit_old_scope_live')
    for successor in successors:
        item = entries.get(successor)
        if item is None or 'dispatch' not in item['actions']:
            raise ConfigError('work_exit_successor_scope')
        successor_context = dict(context, **{
            key: copy.deepcopy(item[key]) for key in (
                'work_ref', 'write_paths', 'acceptance_ref', 'role_resource_ref')},
            action='dispatch')
        goal_authorization.require_action(store, state, successor_context)
    return row['record_digest']


def _policy(state, ref):
    from agent_coop import pipeline_acceptance
    policy = reader.validated(ref, pipeline_acceptance.validate_policy,
                              'work_exit_policy')
    selected = pipeline_acceptance.select_current_adoption(state, policy)
    if selected['status'] not in {'none', 'revoked'}:
        raise ConfigError('work_exit_policy_live')
    return {'policy_ref': copy.deepcopy(ref), 'status': selected['status'],
            'policy_digest': policy['policy_digest']}


def _typed_fact(state, fact):
    from agent_coop import pipeline_acceptance as acceptance, work_fact
    terminal = fact['semantic_key'].startswith('terminal:')
    collection = 'typed_terminals' if terminal else 'typed_opinions'
    rows = (state.get('data') or {}).get(collection)
    if not isinstance(rows, list) or any(not acceptance._row_digest_ok(row) for row in rows):
        raise ConfigError('work_exit_typed_rows')
    matches = []
    for row in rows:
        document = row.get('document') if terminal else row
        if not isinstance(document, dict) or document.get('work_ref') != fact['work_ref']:
            continue
        semantic = ('terminal:' + str(document.get('attempt_id')) if terminal
                    else 'opinion:' + str(row.get('opinion_id')))
        if semantic == fact['semantic_key']:
            matches.append((row, document))
    if len(matches) != 1:
        raise ConfigError('work_exit_typed_fact')
    row, document = matches[0]
    if not terminal:
        own, code = acceptance._managed_terminal(state, row)
        if code is not None:
            raise ConfigError('work_exit_typed_terminal')
        _terminal, document = own
    stopped = reader.signed_envelope(reader.by_digest(
        state, document['execution_receipt_digest']))
    obs = reader.document(stopped)['observation']
    context = reader.permit_context(None, state, obs['permit_record_digest'], True)
    if (reader.document(stopped)['work_ref'] != fact['work_ref']
            or obs.get('operation') not in {'stop', 'reconcile'}
            or obs.get('claim_id') != context['claim_id']
            or obs.get('epoch') != context['epoch']
            or obs.get('attempt_id') != document.get('attempt_id')
            or document.get('session_id') != context['launch_manifest']['session_id']):
        raise ConfigError('work_exit_typed_stop')
    expected = work_fact.normalize_fact({
        'work_ref': fact['work_ref'], 'semantic_key': fact['semantic_key'],
        'disposition': 'active', 'owner': 'unknown', 'freshness': 'recorded'})
    if fact != expected:
        raise ConfigError('work_exit_typed_fact')
    return row['record_digest']


def _facts(state, refs, failed_revision):
    from agent_coop import work_fact, store_lifecycle
    result, typed = [], []
    for raw in state.get('work_facts') or []:
        fact = work_fact.normalize_fact(raw)
        if fact['work_ref'] not in refs or fact['disposition'] != 'active':
            continue
        semantic = fact['semantic_key']
        if (fact.get('finding_id') or fact.get('constraint_id')
                or not (semantic == 'process' or semantic.startswith(
                    ('terminal:', 'opinion:')))):
            continue
        if semantic != 'process':
            typed.append(_typed_fact(state, fact))
        else:
            rows = [row for row in reader.envelopes(state)
                    if reader.document(row).get('axis') == 'process'
                    and reader.document(row).get('work_ref') == fact['work_ref']]
            if not rows:
                raise ConfigError('work_exit_process_unproven')
            latest = max(rows, key=lambda row: row['store_revision'])
            expected = work_fact.normalize_fact(
                store_lifecycle._derive_fact(reader.document(latest)))
            if fact != expected:
                raise ConfigError('work_exit_process_binding')
            if (fact['work_ref'] == refs[0]
                    and latest['store_revision'] < failed_revision):
                raise ConfigError('work_exit_failure_episode')
        result.append(fact)
    return result, typed


def capture_evidence(store, state, work_ref, *, disposition,
                     successor_work_refs, goal_context):
    """纯读重算候选；此结果没有授权效力，必须在 authorize/consume 两次重核。"""
    from agent_coop import project_execution_recovery as recovery, stage_state
    from agent_coop.paths import canonical_absolute
    if disposition not in {'superseded', 'withdrawn'}:
        raise ConfigError('work_exit_disposition')
    if (not isinstance(successor_work_refs, list) or not successor_work_refs
            or any(not isinstance(ref, str) or not ref.startswith('step:')
                   for ref in successor_work_refs)
            or len(set(successor_work_refs)) != len(successor_work_refs)):
        raise ConfigError('work_exit_successors')
    entry = recovery._failed_entry(state, work_ref)
    failed_revision = contracts._revision(entry.get('terminal_revision'))
    if (state.get('current_step') is not None
            or any(item.get('status') not in stage_state.STAGE_STATUSES
                   or item.get('status') == 'running' for item in state['steps'])):
        raise ConfigError('work_exit_concurrent')
    registered, refs = _group(store, state, work_ref)
    if set(refs) & set(successor_work_refs):
        raise ConfigError('work_exit_successors')
    # 所有信封逐件复算；损坏或未知归属不能在空集合闭包中被跳过。
    signed = [reader.signed_envelope(row) for row in reader.envelopes(state)]
    related = [row['record_digest'] for row in signed
               if reader.document(row).get('work_ref') in refs]
    facts, typed = _facts(state, refs, failed_revision)
    if len([fact for fact in facts if fact['work_ref'] == work_ref
            and fact['semantic_key'] == 'process']) != 1:
        raise ConfigError('work_exit_failure_process_missing')
    return {
        'schema': SCHEMA, 'root': canonical_absolute(store.root),
        'config_digest': state['config_digest'], 'work_ref': work_ref,
        'registration_record_digest': registered['registration_record']['record_digest'],
        'failed_revision': failed_revision, 'failure_error_digest': canonical_digest(
            state.get('error')), 'disposition': disposition,
        'successor_work_refs': list(successor_work_refs), 'group_work_refs': refs,
        'goal_record_digest': _goal(store, state, goal_context, refs,
                                    successor_work_refs),
        'policy': _policy(state, registered['pipeline_policy_ref']),
        'settlements': _settlements(state, refs),
        'retired_facts': facts, 'typed_record_digests': typed,
        'receipt_record_digests': related}


def _proof(store, state, request, observation):
    value = reader.read_json_ref(observation['evidence_ref'])
    if not isinstance(value, dict):
        raise ConfigError('work_exit_proof')
    expected = capture_evidence(
        store, state, request['work_ref'], disposition=value.get('disposition'),
        successor_work_refs=value.get('successor_work_refs'),
        goal_context=observation['goal_context'])
    # 自身 authorize/consume 行不是原执行证明；重核时从相关闭包中剔除自身 kind。
    ignored = {row['record_digest'] for row in reader.project_rows(state, 'recover_prestart')
               if reader.document(row)['observation'].get('recovery_kind') == KIND}
    expected['receipt_record_digests'] = [item for item in
        expected['receipt_record_digests'] if item not in ignored]
    if (value != expected or value['failed_revision'] != observation['failed_revision']
            or value['registration_record_digest']
            != observation['registration_record_digest']):
        raise ConfigError('work_exit_proof_binding')
    return value


def _source(store, state, request, observation):
    from agent_coop import work_dispatch, resource_policy, stage_state, work_fact
    from agent_coop import project_prestart_evidence
    from agent_coop.paths import canonical_absolute
    authority = work_dispatch._load_authority(observation['authority_ref'])
    if canonical_absolute(authority['root']) != canonical_absolute(store.root):
        raise ConfigError('work_exit_source')
    source = work_dispatch._load_source_use(observation['source_use_ref'],
        observation['authority_ref'], authority, 'recover_prestart')
    document = work_dispatch._read_json(observation['source_use_ref'])
    project_prestart_evidence.validate_code_reception(
        document['code_reception_ref'], authority['receiver_id'], document['source_head'])
    from agent_coop import project_execution_recovery, dispatch_block
    for function in (apply_receipt, project_execution_recovery.apply_receipt,
                     stage_state.transition, work_fact.facts_from_steps,
                     dispatch_block.writer_verdict, type(store).resume):
        binding = resource_policy.controller_binding(function)
        target = canonical_absolute(binding['path'])
        if not any(canonical_absolute(ref['path']) == target
                   and ref['sha256'] == binding['sha256']
                   for ref in source['source_refs']):
            raise ConfigError('work_exit_writer_source')
    grant = work_dispatch._load_grant(observation['grant_ref'],
        observation['authority_ref'], observation['source_use_ref'], authority)
    preimage = copy.deepcopy(request)
    preimage['observation'].pop('grant_ref')
    if (grant['request_preimage'] != preimage
            or grant['expected_revision'] != state['revision']
            or grant['expected_config_digest'] != state['config_digest']):
        raise ConfigError('work_exit_grant')


def _consume(state, request, observation):
    from agent_coop import project_execution_recovery as recovery
    from agent_coop import review_prepared_recovery as prepared
    row = recovery._authorize_row(state, observation['previous_recovery_digest'])
    original = recovery._reconstruct_request(row)
    old = original['observation']
    if old.get('recovery_kind') != KIND:
        raise ConfigError('work_exit_authorize')
    prepared._same_consume(observation, old, row['record_digest'])
    recovery._check_frame(request, original)
    key = CONSUME_KEY + row['record_digest']
    if request['idempotency_key'] != key or request['receipt_id'] != key:
        raise ConfigError('work_exit_consume_key')
    prepared._no_duplicate_consume(state, row['record_digest'])


def apply_receipt(store, state, next_revision, request, controller_check):
    """在原 Store LC 写事务内受权退出；无独立事务、模型调用或调度器。"""
    from agent_coop import project_execution_recovery as recovery
    from agent_coop import stage_state, work_fact
    from agent_coop.store import PausedError
    observation = validate_observation(request['observation'])
    if state.get('paused') and observation['action'] == 'consume':
        raise PausedError('paused; work exit withheld')
    if observation['action'] == 'authorize' and any(
            reader.document(row).get('work_ref') == request['work_ref']
            and reader.document(row)['observation'].get('recovery_kind') == KIND
            for row in reader.project_rows(state, 'recover_prestart')):
        raise ConfigError('work_exit_authorize_fork')
    if observation['action'] == 'consume':
        _consume(state, request, observation)
    proof = _proof(store, state, request, observation)
    _source(store, state, request, observation)
    recovery._verify(store, state, request, observation, controller_check, current=True)
    if observation['action'] == 'authorize':
        return None
    refs = [observation['evidence_ref'], observation['grant_ref']]
    for original in proof['retired_facts']:
        fact = copy.deepcopy(original)
        fact.update(disposition=proof['disposition'],
                    superseded_by=proof['successor_work_refs'][0])
        fact['evidence_refs'].extend(ref for ref in refs if ref not in fact['evidence_refs'])
        work_fact.apply_fact(state, fact)
    stage_state.transition(state, request['work_ref'][5:], 'exit_failed_work', {
        'disposition': proof['disposition'],
        'successor_work_refs': proof['successor_work_refs'],
        'evidence_refs': refs, 'request_digest': canonical_digest(request)})
    return None
