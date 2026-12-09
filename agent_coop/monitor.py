"""M 确定性流程观察：纯值 evaluate_flow 分类。

只做结构/类型/值与跨字段校验及确定性分类，不读文件/环境/时钟/网络/
Git/Store/进程，不调用模型，不修改入参，不采集/取消/派发。reason/event
的 key 复用 store.canonical_digest 纯函数生成，不实例化 Store、不新建
摘要模块；全部输入先严格校验（拒绝 float 与非有限数）后才调用摘要函数。
分类阈值全部来自显式传入的 policy，无暗设默认值。
"""

from agent_coop.store import canonical_digest

_OBSERVATION_SCHEMA = 'flow-observation/1'
_POLICY_SCHEMA = 'flow-monitor-policy/1'
_REPORT_SCHEMA = 'flow-monitor-report/1'

_PROCESS_STATUSES = ('alive', 'exited', 'unknown')
_RUNTIME_STATUSES = ('running', 'tool_running', 'auth_required',
                     'blocked', 'unknown')
_EVIDENCE_STATUSES = ('current', 'stale', 'unknown')
_BLOCKER_STATUSES = ('open', 'closed', 'unknown')
_RESOURCE_STATUSES = ('available', 'blocked', 'unknown')
_RESOURCE_REASONS = ('capacity', 'budget')

_REASON_KINDS = frozenset({
    'observation_stale', 'process_exited', 'runtime_stalled', 'auth_required',
    'progress_stalled', 'evidence_stale', 'blocked_overdue', 'budget_reached',
    'capacity_wait',
})

_HEX_DIGITS = frozenset('0123456789abcdef')


def _object(value, allowed, name):
    if not isinstance(value, dict) or set(value) != set(allowed):
        raise ValueError(f'{name}: must be an object with exactly {sorted(allowed)}')
    return value


def _enum(value, allowed, name):
    if value not in allowed:
        raise ValueError(f'{name}: invalid value')
    return value


def _id(value, name):
    if not isinstance(value, str) or value == '':
        raise ValueError(f'{name}: must be a non-empty string')
    return value


def _sha(value, name):
    if (not isinstance(value, str) or len(value) != 64
            or any(c not in _HEX_DIGITS for c in value)):
        raise ValueError(f'{name}: must be a 64-char lowercase hex sha256')
    return value


def _nonneg_int(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f'{name}: must be a non-negative int')
    return value


def _pos_int(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f'{name}: must be a positive int')
    return value


def _opt_int(value, name):
    if value is None:
        return None
    return _nonneg_int(value, name)


def _ref(value, name):
    _object(value, ('artifact_id', 'sha256'), name)
    return {
        'artifact_id': _id(value['artifact_id'], f'{name}.artifact_id'),
        'sha256': _sha(value['sha256'], f'{name}.sha256'),
    }


def _refs(value, name, allow_empty):
    if not isinstance(value, list):
        raise ValueError(f'{name}: must be a list')
    if not value and not allow_empty:
        raise ValueError(f'{name}: must be non-empty')
    seen = set()
    refs = []
    for item in value:
        ref = _ref(item, name)
        if ref['artifact_id'] in seen:
            raise ValueError(f'{name}: duplicate artifact_id')
        seen.add(ref['artifact_id'])
        refs.append(ref)
    return refs


def _validate_process(process):
    _object(process, ('status', 'identity_ref'), 'process')
    _enum(process['status'], _PROCESS_STATUSES, 'process.status')
    identity = process['identity_ref']
    if identity is None:
        if process['status'] != 'unknown':
            raise ValueError('process.identity_ref: required when not unknown')
    else:
        _ref(identity, 'process.identity_ref')


def _validate_runtime(runtime, sampled_ms):
    _object(runtime, ('status', 'started_ms', 'last_event_ms',
                      'activity_deadline_ms'), 'runtime')
    _enum(runtime['status'], _RUNTIME_STATUSES, 'runtime.status')
    started = _opt_int(runtime['started_ms'], 'runtime.started_ms')
    last = _opt_int(runtime['last_event_ms'], 'runtime.last_event_ms')
    _opt_int(runtime['activity_deadline_ms'], 'runtime.activity_deadline_ms')
    for label, value in (('runtime.started_ms', started),
                         ('runtime.last_event_ms', last)):
        if value is not None and value > sampled_ms:
            raise ValueError(f'{label}: must not exceed sampled_ms')


def _validate_progress(progress, sampled_ms):
    _object(progress, ('last_progress_ms', 'artifact_refs'), 'progress')
    last = _opt_int(progress['last_progress_ms'], 'progress.last_progress_ms')
    refs = _refs(progress['artifact_refs'], 'progress.artifact_refs', True)
    if last is not None and last > sampled_ms:
        raise ValueError('progress.last_progress_ms: must not exceed sampled_ms')
    if last is not None and not refs:
        raise ValueError('progress.last_progress_ms: requires artifact_refs')


def _validate_evidence(evidence, sampled_ms):
    _object(evidence, ('status', 'checked_ms'), 'evidence')
    _enum(evidence['status'], _EVIDENCE_STATUSES, 'evidence.status')
    checked = _opt_int(evidence['checked_ms'], 'evidence.checked_ms')
    if evidence['status'] == 'current' and checked is None:
        raise ValueError('evidence.current: requires checked_ms')
    if checked is not None and checked > sampled_ms:
        raise ValueError('evidence.checked_ms: must not exceed sampled_ms')


def _validate_blockers(blockers):
    if not isinstance(blockers, list):
        raise ValueError('blockers: must be a list')
    seen = set()
    for blocker in blockers:
        _object(blocker, ('blocker_id', 'owner_role', 'status', 'due_ms'),
                'blocker')
        _id(blocker['blocker_id'], 'blocker.blocker_id')
        _id(blocker['owner_role'], 'blocker.owner_role')
        _enum(blocker['status'], _BLOCKER_STATUSES, 'blocker.status')
        _opt_int(blocker['due_ms'], 'blocker.due_ms')
        if blocker['blocker_id'] in seen:
            raise ValueError('blocker.blocker_id: duplicate')
        seen.add(blocker['blocker_id'])


def _validate_resources(resources):
    _object(resources, ('status', 'reason'), 'resources')
    _enum(resources['status'], _RESOURCE_STATUSES, 'resources.status')
    reason = resources['reason']
    if reason is not None and reason not in _RESOURCE_REASONS:
        raise ValueError('resources.reason: invalid')
    if resources['status'] == 'blocked':
        if reason is None:
            raise ValueError('resources.blocked: requires reason')
    elif reason is not None:
        raise ValueError('resources.reason: must be null when not blocked')


def _validate_observation(obs):
    _object(obs, (
        'schema', 'observation_id', 'work_ref', 'attempt_id', 'clock_epoch',
        'subject_digest', 'now_ms', 'sampled_ms', 'source_refs', 'process',
        'runtime', 'progress', 'evidence', 'blockers', 'resources',
    ), 'observation')
    if obs['schema'] != _OBSERVATION_SCHEMA:
        raise ValueError('observation.schema: must be flow-observation/1')
    for field in ('observation_id', 'work_ref', 'attempt_id', 'clock_epoch'):
        _id(obs[field], f'observation.{field}')
    _sha(obs['subject_digest'], 'observation.subject_digest')
    now_ms = _nonneg_int(obs['now_ms'], 'observation.now_ms')
    sampled_ms = _nonneg_int(obs['sampled_ms'], 'observation.sampled_ms')
    if sampled_ms > now_ms:
        raise ValueError('observation.sampled_ms: must not exceed now_ms')
    _refs(obs['source_refs'], 'observation.source_refs', False)
    _validate_process(obs['process'])
    _validate_runtime(obs['runtime'], sampled_ms)
    _validate_progress(obs['progress'], sampled_ms)
    _validate_evidence(obs['evidence'], sampled_ms)
    _validate_blockers(obs['blockers'])
    _validate_resources(obs['resources'])
    return obs


def _validate_policy(policy):
    _object(policy, (
        'schema', 'policy_ref', 'runtime_idle_ms', 'progress_idle_ms',
        'evidence_max_age_ms', 'observation_max_age_ms',
    ), 'policy')
    if policy['schema'] != _POLICY_SCHEMA:
        raise ValueError('policy.schema: must be flow-monitor-policy/1')
    _ref(policy['policy_ref'], 'policy.policy_ref')
    for field in ('runtime_idle_ms', 'progress_idle_ms', 'evidence_max_age_ms',
                  'observation_max_age_ms'):
        _pos_int(policy[field], f'policy.{field}')
    return policy


def _reason_key(work_ref, attempt_id, subject_digest, kind, subject_id):
    return canonical_digest(
        [work_ref, attempt_id, subject_digest, kind, subject_id])


def _validate_previous(previous, policy, obs):
    if previous is None:
        return None
    _object(previous, ('clock_epoch', 'sampled_ms', 'policy_ref',
                       'active_reasons'), 'previous')
    _id(previous['clock_epoch'], 'previous.clock_epoch')
    _nonneg_int(previous['sampled_ms'], 'previous.sampled_ms')
    if _ref(previous['policy_ref'], 'previous.policy_ref') != _ref(
            policy['policy_ref'], 'policy.policy_ref'):
        raise ValueError('previous.policy_ref: must equal policy.policy_ref')
    if previous['clock_epoch'] == obs['clock_epoch'] and \
            previous['sampled_ms'] > obs['sampled_ms']:
        raise ValueError('previous.sampled_ms: must not regress')
    reasons = previous['active_reasons']
    if not isinstance(reasons, list):
        raise ValueError('previous.active_reasons: must be a list')
    seen = set()
    for reason in reasons:
        _object(reason, ('key', 'kind', 'subject_id', 'source_refs'), 'reason')
        key = _sha(reason['key'], 'reason.key')
        _id(reason['kind'], 'reason.kind')
        subject_id = _id(reason['subject_id'], 'reason.subject_id')
        _refs(reason['source_refs'], 'reason.source_refs', False)
        if reason['kind'] not in _REASON_KINDS:
            raise ValueError('reason.kind: not an allowed kind')
        if reason['kind'] != 'blocked_overdue' and subject_id != obs['attempt_id']:
            raise ValueError('reason.subject_id: must equal attempt_id')
        if key in seen:
            raise ValueError('reason.key: duplicate')
        seen.add(key)
    for reason in reasons:
        if reason['key'] != _reason_key(obs['work_ref'], obs['attempt_id'],
                                        obs['subject_digest'],
                                        reason['kind'], reason['subject_id']):
            raise ValueError('reason.key: must match canonical digest')
    return previous


def _copy_reason(reason):
    return {
        'key': reason['key'],
        'kind': reason['kind'],
        'subject_id': reason['subject_id'],
        'source_refs': [dict(r) for r in reason['source_refs']],
    }


def _make_reason(work, attempt, digest, kind, subject_id, source_refs):
    return {
        'key': _reason_key(work, attempt, digest, kind, subject_id),
        'kind': kind,
        'subject_id': subject_id,
        'source_refs': [dict(r) for r in source_refs],
    }


def _add_reason(current, work, attempt, digest, kind, subject_id, source_refs):
    reason = _make_reason(work, attempt, digest, kind, subject_id, source_refs)
    current[reason['key']] = reason


def _cross_epoch_report(obs, policy_ref, prev):
    reasons = sorted(
        [_copy_reason(r) for r in prev['active_reasons']],
        key=lambda r: r['key'])
    return {
        'schema': _REPORT_SCHEMA,
        'observation_id': obs['observation_id'],
        'work_ref': obs['work_ref'],
        'attempt_id': obs['attempt_id'],
        'subject_digest': obs['subject_digest'],
        'clock_epoch': prev['clock_epoch'],
        'sampled_ms': prev['sampled_ms'],
        'policy_ref': policy_ref,
        'active_reasons': reasons,
        'events': [],
        'recommendations': [],
        'unknowns': ['clock_changed'],
    }


def _stale_report(obs, prev_by_key):
    work = obs['work_ref']
    attempt = obs['attempt_id']
    digest = obs['subject_digest']
    active = {k: _copy_reason(r) for k, r in prev_by_key.items()}
    key = _reason_key(work, attempt, digest, 'observation_stale', attempt)
    opened = []
    if key not in active:
        _add_reason(active, work, attempt, digest, 'observation_stale',
                    attempt, obs['source_refs'])
        opened.append(key)
    return active, opened, [], {'observation'}


def _eval_runtime(obs, pol, work, attempt, digest, now, runtime_status,
                  current, unknowns):
    if runtime_status == 'running':
        start = obs['runtime']['last_event_ms']
        if start is None:
            start = obs['runtime']['started_ms']
        if start is None:
            unknowns.add('runtime')
            return False
        if now - start >= pol['runtime_idle_ms']:
            _add_reason(current, work, attempt, digest, 'runtime_stalled',
                        attempt, obs['source_refs'])
            return False
        return True
    deadline = obs['runtime']['activity_deadline_ms']
    if deadline is None:
        unknowns.add('runtime')
        return False
    if now >= deadline:
        _add_reason(current, work, attempt, digest, 'runtime_stalled',
                    attempt, obs['source_refs'])
        return False
    return True


def _eval_progress(obs, pol, work, attempt, digest, now, current, unknowns):
    last = obs['progress']['last_progress_ms']
    if last is None:
        unknowns.add('progress')
        return False
    if now - last >= pol['progress_idle_ms']:
        _add_reason(current, work, attempt, digest, 'progress_stalled',
                    attempt, obs['source_refs'])
        return False
    return True


def _eval_static(obs, pol, work, attempt, digest, now, current, unknowns):
    # evidence/blockers/resources 与 process/runtime 无关，独立静态评估。
    evidence_status = obs['evidence']['status']
    if evidence_status == 'stale':
        _add_reason(current, work, attempt, digest, 'evidence_stale', attempt,
                    obs['source_refs'])
    elif evidence_status == 'current':
        if now - obs['evidence']['checked_ms'] > pol['evidence_max_age_ms']:
            _add_reason(current, work, attempt, digest, 'evidence_stale',
                        attempt, obs['source_refs'])
    else:
        unknowns.add('evidence')
    for blocker in obs['blockers']:
        status = blocker['status']
        if status == 'open':
            if blocker['due_ms'] is None:
                unknowns.add(f'blocker:{blocker["blocker_id"]}')
            elif now >= blocker['due_ms']:
                _add_reason(current, work, attempt, digest, 'blocked_overdue',
                            blocker['blocker_id'], obs['source_refs'])
        elif status == 'unknown':
            unknowns.add(f'blocker:{blocker["blocker_id"]}')
    resources_status = obs['resources']['status']
    if resources_status == 'blocked':
        kind = ('budget_reached' if obs['resources']['reason'] == 'budget'
                else 'capacity_wait')
        _add_reason(current, work, attempt, digest, kind, attempt,
                    obs['source_refs'])
    elif resources_status == 'unknown':
        unknowns.add('resources')


def _reconcile(obs, pol, prev_by_key, current, unknowns, runtime_under,
               progress_under):
    active = {}
    opened = []
    resolved = []
    now = obs['now_ms']
    runtime_status = obs['runtime']['status']
    evidence_status = obs['evidence']['status']
    resources_status = obs['resources']['status']
    closed = {b['blocker_id'] for b in obs['blockers']
              if b['status'] == 'closed'}
    resolvable = {
        'observation_stale': True,
        'runtime_stalled': runtime_under,
        'progress_stalled': progress_under,
        'auth_required': runtime_status in ('running', 'tool_running'),
        'evidence_stale': evidence_status == 'current'
        and now - obs['evidence']['checked_ms'] <= pol['evidence_max_age_ms'],
        'budget_reached': resources_status == 'available',
        'capacity_wait': resources_status == 'available',
    }
    for key, reason in prev_by_key.items():
        kind = reason['kind']
        if kind == 'blocked_overdue':
            res = reason['subject_id'] in closed
        else:
            res = resolvable.get(kind, False)
        if res:
            resolved.append(key)
        else:
            active[key] = _copy_reason(reason)
    for key, reason in current.items():
        if key not in prev_by_key:
            active[key] = reason
            opened.append(key)
    return active, opened, resolved, unknowns


def _recommendations(work_ref, opened, active):
    causes = sorted(
        key for key in opened
        if active[key]['kind'] in ('runtime_stalled', 'progress_stalled'))
    if not causes:
        return []
    return [{
        'action': 'request_proposal',
        'cause_keys': causes,
        'affected_work_refs': [work_ref],
    }]


def _fresh_report(obs, pol, prev_by_key):
    work = obs['work_ref']
    attempt = obs['attempt_id']
    digest = obs['subject_digest']
    now = obs['now_ms']
    process_status = obs['process']['status']
    runtime_status = obs['runtime']['status']
    exited_key = _reason_key(work, attempt, digest, 'process_exited', attempt)
    conflict = (exited_key in prev_by_key) and process_status == 'alive'
    effective_alive = process_status == 'alive' and not conflict
    unknowns = set()
    current = {}
    if process_status == 'exited':
        _add_reason(current, work, attempt, digest, 'process_exited',
                    attempt, obs['source_refs'])
    elif process_status == 'unknown' or conflict:
        unknowns.add('process')
    if runtime_status == 'unknown':
        unknowns.add('runtime')
    runtime_under = progress_under = False
    if runtime_status == 'auth_required':
        _add_reason(current, work, attempt, digest, 'auth_required',
                    attempt, obs['source_refs'])
    elif effective_alive and runtime_status in ('running', 'tool_running'):
        runtime_under = _eval_runtime(obs, pol, work, attempt, digest, now,
                                      runtime_status, current, unknowns)
        if runtime_status == 'running':
            progress_under = _eval_progress(obs, pol, work, attempt, digest,
                                            now, current, unknowns)
    _eval_static(obs, pol, work, attempt, digest, now, current, unknowns)
    return _reconcile(obs, pol, prev_by_key, current, unknowns,
                      runtime_under, progress_under)


def evaluate_flow(observation, policy, previous):
    obs = _validate_observation(observation)
    pol = _validate_policy(policy)
    prev = _validate_previous(previous, pol, obs)
    policy_ref = _ref(pol['policy_ref'], 'policy.policy_ref')
    prev_by_key = {} if prev is None else {
        r['key']: r for r in prev['active_reasons']}
    if prev is not None and prev['clock_epoch'] != obs['clock_epoch']:
        return _cross_epoch_report(obs, policy_ref, prev)
    if obs['now_ms'] - obs['sampled_ms'] > pol['observation_max_age_ms']:
        active, opened, resolved, unknowns = _stale_report(obs, prev_by_key)
    else:
        active, opened, resolved, unknowns = _fresh_report(obs, pol, prev_by_key)
    events = sorted(
        [{'key': key, 'transition': 'opened',
          'observation_id': obs['observation_id']} for key in opened]
        + [{'key': key, 'transition': 'resolved',
            'observation_id': obs['observation_id']} for key in resolved],
        key=lambda event: (event['key'], event['transition']))
    return {
        'schema': _REPORT_SCHEMA,
        'observation_id': obs['observation_id'],
        'work_ref': obs['work_ref'],
        'attempt_id': obs['attempt_id'],
        'subject_digest': obs['subject_digest'],
        'clock_epoch': obs['clock_epoch'],
        'sampled_ms': obs['sampled_ms'],
        'policy_ref': policy_ref,
        'active_reasons': sorted(active.values(), key=lambda r: r['key']),
        'events': events,
        'recommendations': _recommendations(obs['work_ref'], opened, active),
        'unknowns': sorted(unknowns),
    }
