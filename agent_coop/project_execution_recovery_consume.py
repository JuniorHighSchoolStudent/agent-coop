"""恢复消费、Runner 续跑上下文与前向候选收集；兼容入口归 recovery owner。"""
import copy

from agent_coop.authority_guard import ConfigError


def _owner():
    import importlib
    return importlib.import_module('agent_coop.project_execution_recovery')


def _check_frame(normalized, authorize_request):
    for key in ('schema', 'axis', 'work_ref', 'source', 'parent_work_ref', 'evidence_refs'):
        if normalized.get(key) != authorize_request.get(key):
            raise ConfigError('recovery_consume_frame')


def _consume_request(state, normalized, observation, *, partial=False):
    """校验消费预像、固定 key 与 frame；保持各分支的错误优先级。"""
    from agent_coop.store import PausedError
    if state.get('paused'):
        raise PausedError('paused; recovery consume withheld')
    row = _owner()._authorize_row(state, observation['previous_recovery_digest'])
    request = _owner()._reconstruct_request(row)
    original = request['observation']
    if partial:
        if original.get('recovery_kind') != _owner().PARTIAL_KIND:
            raise ConfigError('recovery_partial_authorize')
    elif original['action'] != 'authorize':
        raise ConfigError('recovery_authorize_unproven')
    expected = copy.deepcopy(original)
    expected['action'] = 'consume'
    expected['previous_recovery_digest'] = row['record_digest']
    if observation != expected:
        raise ConfigError('recovery_consume_mismatch')
    _owner()._check_frame(normalized, request)
    key = _owner()._CONSUME_KEY + row['record_digest']
    if normalized['idempotency_key'] != key or normalized['receipt_id'] != key:
        raise ConfigError('recovery_consume_key')
    return row, request, original, expected


def _join_current(store, state, request, observation, expected_failed):
    """核 claim 仍 held、registry 无 spawn/stop、无 typed、无其它 failed、当前 mode/Goal。"""
    from agent_coop import goal_authorization, project_execution, reconciliation
    from agent_coop import project_execution_read as reader
    claim = reader.claim(state, observation['claim_id'])
    if claim.get('occupancy') != 'held':
        raise ConfigError('recovery_claim_not_prestart')
    loaded = reconciliation._registry(state)
    if loaded is None:
        raise ConfigError('reconciliation_unproven')
    rows = [row for row in loaded[1] if row.get('claim_id') == claim['claim_id']]
    if any(row.get('spawn') is not None or row.get('stop') is not None for row in rows):
        raise ConfigError('recovery_process_seen')
    work_ref = request['work_ref']
    for row in (state.get('data') or {}).get('typed_terminals') or []:
        document = row.get('document') if isinstance(row, dict) else None
        if isinstance(document, dict) and document.get('work_ref') == work_ref:
            raise ConfigError('recovery_typed_seen')
    failed = [item['name'] for item in state.get('steps') or [] if item.get('status') == 'failed']
    if failed != expected_failed:
        raise ConfigError('recovery_failed_conflict')
    project_execution.require_current_mode(store, state, work_ref)
    if goal_authorization.ever_enforced(state):
        goal_authorization.require_action(store, state, observation['goal_context'])


def _consume(store, state, normalized, observation, controller_check):
    """consume 只复用原 authorize 预像/grant；仅两 obs 变，唯一未消费，且校验 Root 组合。"""
    row, request, original, expected = _consume_request(state, normalized, observation)
    for other in _owner()._recovery_rows(state):
        if (other.get('record_digest') != row['record_digest']
                and _owner()._document(other)['observation'].get('action') == 'consume'
                and _owner()._document(other)['observation'].get(
                    'previous_recovery_digest') == row['record_digest']):
            raise ConfigError('recovery_already_consumed')
    if expected.get('recovery_kind') == _owner().REVIEW_KIND:
        proof = _owner().evidence.validate_proof(store, state, request, expected)
        _owner()._join_review_chain(store, state, request, expected, proof)
    else:
        _owner()._join_permit_chain(state, request, expected)
        proof = None
    from agent_coop.runner import Runner
    _owner().evidence.validate_composition(
        store, state, original['source_use_ref'], Runner._run_locked)
    _owner()._join_current(store, state, request, expected, [])
    if proof is None:
        _owner().evidence.validate_proof(store, state, request, expected)
    _owner()._verify(store, state, request, expected, controller_check)


def append_consume(store, authorize_row):
    """由唯一 Runner 追加一次 consume LC；返回原 Store decision（appended/idempotent…）。"""
    from agent_coop import project_execution_contracts as contracts, work_dispatch
    original = _owner()._reconstruct_request(authorize_row)
    observation = copy.deepcopy(original['observation'])
    observation['action'] = 'consume'
    observation['previous_recovery_digest'] = authorize_row['record_digest']
    key = _owner()._CONSUME_KEY + authorize_row['record_digest']
    request = {
        'schema': contracts.EXECUTION_SCHEMA, 'idempotency_key': key,
        'receipt_id': key, 'work_ref': original['work_ref'],
        'axis': 'project_execution', 'source': original['source'],
        'parent_work_ref': original['parent_work_ref'],
        'evidence_refs': copy.deepcopy(original['evidence_refs']), 'observation': observation}
    gate = work_dispatch.ProjectExecutionGate(observation['authority_ref'], observation['source_use_ref'])
    result = store.append_lifecycle_receipt(
        request, expected_revision=store.read()['revision'], controller_check=gate)
    return result.get('decision')


def capture_candidate(store, state, work_ref, exc):
    """同次真实 prestart 异常→逐字节冻结 opaque payload 的 FileRef；非本 carrier/缺链→None。

    只消费 Capture owner 公共 prestart_payload（不复制解码/不伪造 stop/exit）；
    共享 runtime 目录内按 canonical 摘要内容寻址独占写，持久化失败返回 None=诚实 HOLD。
    """
    from pathlib import Path
    from agent_coop import project_execution_read as reader, runtime_capture
    from agent_coop.paths import write_json
    from agent_coop.store import canonical_digest
    try:
        payload = runtime_capture.prestart_payload(exc)
    except (ValueError, TypeError, AttributeError):
        return None
    if not isinstance(payload, dict):
        return None
    permits = [row for row in reader.project_rows(state, 'permit')
               if reader.document(row).get('work_ref') == work_ref]
    if len(permits) != 1:
        return None
    context = reader.permit_context(store, state, permits[0]['record_digest'], False)
    if context['claim'].get('occupancy') != 'held':
        return None
    directory = Path(context['launch_manifest']['log_dir']).parent
    digest_value = canonical_digest(payload)
    path = directory / ('prestart-' + digest_value + '.json')
    try:
        try:
            write_json(str(path), payload, exclusive=True)
        except FileExistsError:
            pass
        data = path.read_bytes()
    except OSError:
        return None
    from hashlib import sha256
    if sha256(data).hexdigest() != digest_value:
        return None
    return {'path': str(path), 'sha256': digest_value}


def _resume_chain(rows):
    """选择唯一 authorize/consume，并重建原请求。"""
    authorize = [row for row in rows if _owner()._document(row)['observation'].get('action') == 'authorize']
    consume = [row for row in rows if _owner()._document(row)['observation'].get('action') == 'consume']
    if len(authorize) != 1 or len(consume) > 1:
        raise ConfigError('recovery_chain_ambiguous')
    row = authorize[0]
    request = _owner()._reconstruct_request(row)
    return row, consume, request, request['observation']


def _require_consume_link(authorize_row, consume):
    if consume and (_owner()._document(consume[0])['observation'].get(
            'previous_recovery_digest') != authorize_row['record_digest']):
        raise ConfigError('recovery_chain_mismatch')


def _require_running(state, work_ref):
    step = work_ref[len('step:'):]
    entry = next((item for item in state.get('steps') or [] if item.get('name') == step), None)
    if entry is None or entry.get('status') != 'running' or state.get('current_step') != step:
        raise ConfigError('recovery_stage_unproven')


def _resume_gate(store, state, request, observation, runner_callable):
    """共同的组合证明、Root 复核与当前 mode 校验。"""
    from agent_coop import project_execution, work_dispatch
    _owner().evidence.validate_composition(store, state, observation['source_use_ref'], runner_callable)
    gate = work_dispatch.ProjectExecutionGate(observation['authority_ref'], observation['source_use_ref'])
    _owner()._verify(store, state, request, observation, gate)
    project_execution.require_current_mode(store, state, request['work_ref'])
    return gate


def _resume_result(work_ref, row, consume, spec, claim, observation, gate):
    from agent_coop import work_dispatch
    return {'work_ref': work_ref, 'authorize': row, 'consume': consume[0] if consume else None,
            'spec': spec, 'claim': claim, 'gate': gate,
            'source': work_dispatch._load_authority(observation['authority_ref'])['receiver_id']}


def _review_resume_context(store, state, work_ref, authorize_row, consume,
                           authorize_request, observation, runner_callable):
    """review_control 恢复上下文：running 父、held 原 reserved 子、无 OS 许可，交 Runner 逻辑调用。"""
    from agent_coop import work_dispatch
    _require_consume_link(authorize_row, consume)
    _require_running(state, work_ref)
    registered = work_dispatch.read_registered_work(store, state, work_ref)
    parent = registered['work_spec']
    if parent.get('execution_kind') != 'review_control':
        raise ConfigError('recovery_review_parent')
    proof = _owner().evidence.validate_proof(store, state, authorize_request, observation)
    claim = _owner()._join_review_chain(store, state, authorize_request, observation, proof)
    gate = _resume_gate(store, state, authorize_request, observation, runner_callable)
    result = _resume_result(work_ref, authorize_row, consume, parent, claim, observation, gate)
    result['recovery_kind'] = _owner().REVIEW_KIND
    return result


def _partial_resume_context(store, state, work_ref, partial_rows, runner_callable):
    """partial 续跑：按新 kind 选唯一新 authorize/consume，不受旧 99/100 计数干扰。"""
    from agent_coop import work_dispatch
    row, consume, request, observation = _resume_chain(partial_rows)
    _require_consume_link(row, consume)
    proof = _owner().evidence.validate_proof(store, state, request, observation)
    _owner()._partial_predecessor(state, proof)
    _owner()._guard_partial_single(state, work_ref, current=row['record_digest'])
    _owner()._join_partial_live(store, state, work_ref, observation['goal_context'])
    gate = _resume_gate(store, state, request, observation, runner_callable)
    registered = work_dispatch.read_registered_work(store, state, work_ref)
    result = _resume_result(work_ref, row, consume, registered['work_spec'], None, observation, gate)
    result['recovery_kind'] = _owner().PARTIAL_KIND
    result['plan'] = {key: copy.deepcopy(proof[key])
                      for key in ('selections', 'successor', 'supervision_plan')}
    return result


def _prepared_resume_context(store, state, work_ref, runner_callable):
    from agent_coop import review_prepared_recovery
    from agent_coop.runner import Hold
    try:
        return review_prepared_recovery.resume_context(
            store, state, work_ref, runner_callable=runner_callable)
    except (ConfigError, ValueError, OSError, TypeError, KeyError) as error:
        raise Hold('prepared_review_resume:' + str(error)) from error


def resume_context(store, state, work_ref, *, runner_callable):
    """唯一合格恢复链→续跑 context；无链返回 None，歧义/坏链/错链抛 ConfigError。"""
    from agent_coop import project_execution_read as reader, work_dispatch
    if not isinstance(work_ref, str) or not work_ref.startswith('step:'):
        raise ConfigError('type_invalid')
    rows = [row for row in _owner()._recovery_rows(state)
            if _owner()._document(row).get('work_ref') == work_ref]
    if not rows:
        return None
    if any(_owner()._document(row)['observation'].get('recovery_kind')
           == 'verification_prestart_successor' for row in rows):
        # 新 kind 自有 authorize/consume 语义；不沿 legacy 链重启，诚实 HOLD。
        return None
    prepared = [row for row in rows if _owner()._document(row)['observation'].get(
        'recovery_kind') == _owner().PREPARED_KIND]
    if prepared:
        return _owner()._prepared_resume_context(store, state, work_ref, runner_callable)
    partial = [row for row in rows if _owner()._document(row)['observation'].get(
        'recovery_kind') == _owner().PARTIAL_KIND]
    if partial:
        return _owner()._partial_resume_context(store, state, work_ref, partial, runner_callable)
    row, consume, request, observation = _resume_chain(rows)
    if observation.get('recovery_kind') == _owner().REVIEW_KIND:
        return _owner()._review_resume_context(
            store, state, work_ref, row, consume, request, observation, runner_callable)
    _require_consume_link(row, consume)
    context = reader.permit_context(store, state, observation['permit_record_digest'], True)
    if (context['work_spec']['work_ref'] != work_ref
            or any(context[key] != observation[key] for key in ('attempt_id', 'claim_id', 'epoch'))):
        raise ConfigError('recovery_chain_mismatch')
    claim = context['claim']
    if claim.get('occupancy') != 'held' or claim.get('epoch') != observation['epoch']:
        raise ConfigError('recovery_claim_unproven')
    from agent_coop.reconciliation import _registry
    loaded = _registry(state)
    if loaded is None:
        raise ConfigError('reconciliation_unproven')
    if any(item.get('claim_id') == claim['claim_id'] and item.get('spawn') is not None for item in loaded[1]):
        raise ConfigError('recovery_process_seen')
    _require_running(state, work_ref)
    _resume_gate(store, state, request, observation, runner_callable)
    gate = work_dispatch.ProjectExecutionGate(observation['authority_ref'], observation['source_use_ref'])
    result = _resume_result(work_ref, row, consume, context['work_spec'], claim, observation, gate)
    result['permit'] = observation['permit_record_digest']
    return result
