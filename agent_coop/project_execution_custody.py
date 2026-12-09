"""PC2/C4 原进程 custody：host/Popen 边界、capture/snapshot 与 stop 生产。

范围：ProjectExecutionCustody.start/observe/finish 与 record_original_stop/reconcile。
stop 只在原 runtime_capture.deliver 内采同一 Popen/ActualCapture；一次
Store._mutate_managed 回调先 native reducer、再 LC reducer、最后完整 release 归约，
同 state/同 next_revision 提交。capture 不足只落 native stop 并 HOLD，不丢事实。
"""
import copy
import hashlib
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

from agent_coop import (process_observation, reconciliation, resource_policy,
                        runtime_capture, store_lifecycle)
from agent_coop import project_execution_contracts as contracts
from agent_coop import project_execution_read as reader
from agent_coop.authority_guard import ConfigError
from agent_coop.paths import canonical_absolute
from agent_coop.store import canonical_digest

AXIS = 'project_execution'
_CAPTURE_DIGEST_KEYS = ('stdout_sha256', 'stderr_sha256')


def host_binding(manifest):
    host = contracts._ref(manifest.get('host_interpreter_ref'))
    artifacts = manifest.get('artifact_refs')
    if not isinstance(artifacts, dict):
        raise ConfigError('host_interpreter_invalid')
    kind = manifest.get('execution_kind')
    if kind == 'verification_command':
        if set(artifacts) != set(contracts.VERIFICATION_ARTIFACTS):
            raise ConfigError('host_interpreter_invalid')
        if contracts._ref(artifacts['executable']) != host:
            raise ConfigError('host_interpreter_mismatch')
    elif kind == 'model':
        if set(artifacts) != set(contracts.MODEL_ARTIFACTS):
            raise ConfigError('host_interpreter_invalid')
        for name in contracts.MODEL_ARTIFACTS:
            resource_policy.read_ref(contracts._ref(artifacts[name]))
    elif kind == 'review_control':
        raise ConfigError('review_control_no_os_launch')
    else:
        raise ConfigError('execution_kind_invalid')
    try:
        actual_path = canonical_absolute(sys.executable)
        actual_sha = hashlib.sha256(Path(actual_path).read_bytes()).hexdigest()
    except (OSError, ValueError, TypeError) as exc:
        raise ConfigError('host_interpreter_unavailable') from exc
    if (canonical_absolute(host['path']) != actual_path
            or host['sha256'] != actual_sha):
        raise ConfigError('host_interpreter_mismatch')
    try:
        resource_policy.read_ref(host)
    except (OSError, ValueError, TypeError) as exc:
        raise ConfigError('host_interpreter_unavailable') from exc
    return host


def git_toplevel(cwd):
    if not isinstance(cwd, str) or not cwd:
        raise ConfigError('execution_root_invalid')
    try:
        result = subprocess.run(
            ['git', '-C', cwd, 'rev-parse', '--show-toplevel'],
            capture_output=True, text=True, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ConfigError('git_root_unavailable') from exc
    value = (result.stdout or '').strip()
    if result.returncode != 0 or not value or '\n' in value:
        raise ConfigError('git_root_unavailable')
    return canonical_absolute(value)


def git_identity(cwd):
    root = git_toplevel(cwd)

    def git(rev):
        try:
            result = subprocess.run(
                ['git', '-C', root, 'rev-parse', '--verify', rev],
                capture_output=True, text=True, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ConfigError('git_root_unavailable') from exc
        value = (result.stdout or '').strip()
        if result.returncode != 0 or not value or '\n' in value:
            raise ConfigError('git_root_unavailable')
        return value

    return {'commit': git('HEAD'), 'tree': git('HEAD^{tree}')}


def verify_git_root(store, state, work_spec, cwd):
    """真实 Git 根必须等于当前已核 C1 binding 的 project_root；不改原 guard。"""
    bundle = reader.current_bundle(store, state, work_spec)
    binding = bundle.get('project_binding') if isinstance(bundle, dict) else None
    project_root = binding.get('project_root') if isinstance(binding, dict) else None
    if not isinstance(project_root, str) or not project_root:
        raise ConfigError('git_root_unverified')
    if canonical_absolute(project_root) != git_toplevel(cwd):
        raise ConfigError('git_root_mismatch')


def verify_pre_head(manifest):
    pre = manifest.get('pre_head_identity')
    if not isinstance(pre, dict):
        raise ConfigError('pre_head_unproven')
    if git_identity(manifest.get('cwd')) != pre:
        raise ConfigError('pre_head_mismatch')


def source_refs(work_spec):
    refs = []
    for item in work_spec.get('input_refs') or []:
        if not isinstance(item, dict):
            raise ConfigError('input_invalid')
        if item.get('category') != 'candidate_source':
            continue
        ref = contracts._ref(item.get('ref'))
        try:
            resource_policy.read_ref(ref)
        except (OSError, ValueError, TypeError) as exc:
            raise ConfigError('input_unavailable') from exc
        if ref not in refs:
            refs.append(ref)
    return refs


def artifact_refs(work_spec):
    refs = []
    for path in work_spec.get('write_paths') or []:
        target = Path(path)
        if not target.is_file():
            continue
        try:
            data = target.read_bytes()
        except OSError as exc:
            raise ConfigError('artifact_unavailable') from exc
        refs.append({'path': path, 'sha256': hashlib.sha256(data).hexdigest()})
    return refs


def input_digest(work_spec):
    document = reader.read_json_ref(work_spec.get('input_bundle_ref'))
    if not isinstance(document, dict):
        raise ConfigError('input_bundle_unproven')
    return canonical_digest(document)


def capture_value(actual):
    try:
        reader_eof = actual.reader_eof
        value = {
            'reader_eof': {'stdout': reader_eof.get('stdout') is True,
                           'stderr': reader_eof.get('stderr') is True},
            'drained': actual.drained is True, 'failure': actual.failure,
            'stdout_ref': copy.deepcopy(actual.stdout_ref),
            'stderr_ref': copy.deepcopy(actual.stderr_ref),
            'stdout_sha256': actual.stdout_sha256,
            'stderr_sha256': actual.stderr_sha256,
            'utf8_valid': actual.utf8_valid is True}
    except AttributeError as exc:
        raise ConfigError('capture_invalid') from exc
    for key in _CAPTURE_DIGEST_KEYS:
        contracts._digest(value[key])
    if value['failure'] is not None and not isinstance(value['failure'], str):
        raise ConfigError('capture_invalid')
    return value


def capture_complete(capture):
    reader_eof = capture['reader_eof']
    return (reader_eof['stdout'] and reader_eof['stderr']
            and capture['drained'] and capture['utf8_valid']
            and capture['failure'] is None
            and capture['stdout_ref'] is not None
            and capture['stderr_ref'] is not None)


def verify_raw(capture):
    for ref, digest in ((capture['stdout_ref'], capture['stdout_sha256']),
                        (capture['stderr_ref'], capture['stderr_sha256'])):
        try:
            data = resource_policy.read_ref(contracts._ref(ref))
        except (OSError, ValueError, TypeError) as exc:
            raise ConfigError('capture_raw_unproven') from exc
        if hashlib.sha256(data).hexdigest() != digest:
            raise ConfigError('capture_raw_unproven')


def snapshot_for(ctx, actual):
    capture = capture_value(actual)
    manifest = ctx['launch_manifest']
    work_spec = ctx['work_spec']
    post = git_identity(manifest.get('cwd'))
    pre = manifest.get('pre_head_identity')
    if not isinstance(pre, dict):
        raise ConfigError('head_identity_unproven')
    if post != pre:
        raise ConfigError('head_identity_drift')
    snapshot = contracts.validate_execution_snapshot({
        'schema': contracts.SNAPSHOT_SCHEMA,
        'execution_root_ref': copy.deepcopy(work_spec.get('execution_root_ref')),
        'head_identity': post,
        'source_refs': source_refs(work_spec),
        'artifact_refs': artifact_refs(work_spec),
        'input_digest': input_digest(work_spec)})
    if capture_complete(capture):
        capture = contracts._capture(capture)
        verify_raw(capture)
    return capture, snapshot


def native_request(claim, kind):
    from agent_coop import store_claim
    return {'schema': 'reconciliation-' + kind + '-request/1',
            'idempotency_key': store_claim.stage_observation_key(claim, kind),
            'expected_revision': None}


def stop_observation(ctx, operation, stop_digest, capture, snapshot, producer,
                     permit_digest, previous):
    return {
        'operation': operation, 'permit_record_digest': permit_digest,
        'start_record_digest': ctx['start_record_digest'],
        'claim_id': ctx['claim_id'], 'epoch': ctx['epoch'],
        'attempt_id': ctx['attempt_id'],
        'previous_stop_record_digest': previous,
        'stop_observation_digest': stop_digest, 'capture': capture,
        'producer_binding': resource_policy.controller_binding(producer),
        'execution_snapshot': snapshot}


def _parent_of(ctx):
    return reader.document(ctx['permit_record']).get('parent_work_ref')


def _envelope(ctx, operation, observation, capture):
    key = 'project-execution:%s:%s:%s' % (
        operation, ctx['permit_record']['record_digest'],
        observation['stop_observation_digest'])
    return {
        'schema': contracts.EXECUTION_SCHEMA, 'idempotency_key': key,
        'receipt_id': key, 'work_ref': ctx['work_ref'], 'axis': AXIS,
        'source': contracts._text(
            reader.document(ctx['permit_record']).get('source')),
        'parent_work_ref': _parent_of(ctx),
        'evidence_refs': [ref for ref in (
            capture['stdout_ref'], capture['stderr_ref']) if ref is not None],
        'observation': observation}


def release_request(ctx, execution_receipt_digest):
    key = 'project-execution:release:' + execution_receipt_digest
    return {
        'schema': contracts.EXECUTION_SCHEMA, 'idempotency_key': key,
        'receipt_id': key, 'work_ref': ctx['work_ref'], 'axis': AXIS,
        'source': contracts._text(
            reader.document(ctx['permit_record']).get('source')),
        'parent_work_ref': _parent_of(ctx), 'evidence_refs': [],
        'observation': {
            'operation': 'release',
            'permit_record_digest': ctx['permit_record']['record_digest'],
            'claim_id': ctx['claim_id'], 'epoch': ctx['epoch'],
            'attempt_id': ctx['attempt_id'],
            'execution_receipt_digest': execution_receipt_digest,
            'reason': 'original_process_stopped'}}


def _previous_stop(state, digest, claim_id):
    if digest is None:
        raise ConfigError('previous_stop_unproven')
    value = reader.document(reader.by_digest(state, digest))
    observation = value.get('observation')
    if (value.get('axis') != AXIS or not isinstance(observation, dict)
            or observation.get('operation') not in reader.STOP_OPERATIONS
            or observation.get('claim_id') != claim_id):
        raise ConfigError('previous_stop_unproven')
    return observation


def _apply_stop(store, state, next_revision, proc, ctx, operation, capture,
                snapshot, producer, permit_digest, previous, hold):
    if operation == 'stop':
        native = reconciliation.apply_original_stop(
            store, state, next_revision, proc, claim_id=ctx['claim_id'],
            epoch=ctx['epoch'])
        stop_digest = contracts._digest(native['native_stop']['record_digest'])
    else:
        observation = _previous_stop(state, previous, ctx['claim_id'])
        stop_digest = contracts._digest(observation.get('stop_observation_digest'))
        reader.native_stop(state, stop_digest)
    observation = stop_observation(
        ctx, operation, stop_digest, capture, snapshot, producer,
        permit_digest, previous)
    request = _envelope(ctx, operation, observation, capture)
    dirty, result = store_lifecycle.apply_receipt_in_state(
        store, state, next_revision, request)
    if not dirty or result.get('decision') not in ('appended', 'idempotent'):
        return False, result
    if capture_complete(capture):
        release = release_request(ctx, result['item_digest'])
        dirty_release, release_result = store_lifecycle.apply_receipt_in_state(
            store, state, next_revision, release)
        if not dirty_release or release_result.get('decision') not in (
                'appended', 'idempotent'):
            hold['release'] = release_result
    return True, result


def _record_stop(store, proc, actual, operation, producer,
                 permit_record_digest, previous_stop_record_digest,
                 expected_revision):
    if isinstance(expected_revision, bool) or type(expected_revision) is not int:
        raise ConfigError('type_invalid')
    if not runtime_capture.is_original_delivery(proc, actual):
        raise ConfigError('capture_not_original_delivery')
    state = store.read()
    if state.get('revision') != expected_revision:
        raise ConfigError('revision_conflict')
    ctx = reader.permit_context(store, state, permit_record_digest, True)
    manifest = ctx['launch_manifest']
    if operation == 'stop':
        if previous_stop_record_digest is not None:
            raise ConfigError('stop_predecessor_forbidden')
    else:
        _previous_stop(state, previous_stop_record_digest, ctx['claim_id'])
    verify_git_root(store, state, ctx['work_spec'], manifest['cwd'])
    verify_pre_head(manifest)
    capture, snapshot = snapshot_for(ctx, actual)
    if (not capture_complete(capture)
            and (capture['stdout_ref'] is None
                 or capture['stderr_ref'] is None)):
        _native_only(store, proc, ctx, expected_revision)
        raise ConfigError('capture_incomplete')

    hold = {'release': None}

    def apply(current, next_revision):
        return _apply_stop(
            store, current, next_revision, proc, ctx, operation, capture,
            snapshot, producer, permit_record_digest,
            previous_stop_record_digest, hold)

    result = store._mutate_managed(apply)
    if hold['release'] is not None:
        raise ConfigError(
            'release_hold: %s' % hold['release'].get('code'))
    return result


def _native_only(store, proc, ctx, expected_revision):
    def apply(state, next_revision):
        reconciliation.apply_original_stop(
            store, state, next_revision, proc, claim_id=ctx['claim_id'],
            epoch=ctx['epoch'])
        return True, {'decision': 'appended'}

    store._mutate_managed(apply)


def record_original_stop(store, proc, actual, *, permit_record_digest,
                         expected_revision):
    """只在原 runtime_capture.deliver 内消费同一 Popen/ActualCapture 记录 stop。"""
    return _record_stop(
        store, proc, actual, 'stop', record_original_stop,
        permit_record_digest, None, expected_revision)


def record_original_reconcile(store, proc, actual, *, permit_record_digest,
                              previous_stop_record_digest, expected_revision):
    """同 stop 因果；previous_stop_record_digest 指准确前次 stop/reconcile。"""
    return _record_stop(
        store, proc, actual, 'reconcile', record_original_reconcile,
        permit_record_digest, previous_stop_record_digest, expected_revision)


class ProjectExecutionCustody:
    """一次正式 permit 与同一原进程的对账边界；start/observe/finish 沿原接口。"""

    def __init__(self, store, permit_record_digest):
        self.store = store
        self.permit_record_digest = permit_record_digest
        self._started = False
        self._claim = None

    @contextmanager
    def start(self, argv):
        from agent_coop import goal_authorization
        if not process_observation._supported_runtime():
            raise ConfigError('runtime_unsupported')
        state = self.store.read()
        ctx = reader.permit_context(
            self.store, state, self.permit_record_digest, False)
        from agent_coop.project_execution import require_current_mode
        require_current_mode(self.store, state, ctx['work_ref'])
        manifest = ctx['launch_manifest']
        host_binding(manifest)
        verify_git_root(self.store, state, ctx['work_spec'], manifest['cwd'])
        verify_pre_head(manifest)
        if canonical_digest(list(argv)) != canonical_digest(manifest.get('argv')):
            raise ConfigError('launch_argv_mismatch')
        claim = reader.claim(state, ctx['claim_id'])
        if (claim.get('occupancy') != 'held'
                or claim.get('epoch') != ctx['epoch']):
            raise ConfigError('permit_not_current')
        context = reader.document(ctx['permit_record'])['observation'].get(
            'goal_context')
        if not isinstance(context, dict) or not isinstance(
                context.get('goal_id'), str):
            raise ConfigError('goal_context_missing')
        if goal_authorization.currentness(
                state, self.store.root, context['goal_id']) != 'ok':
            raise ConfigError('goal_source_not_current')
        self._started = True
        self._claim = claim
        yield

    def observe(self, kind, proc):
        if not self._started:
            raise ConfigError('custody_not_started')
        if kind == 'spawn':
            request = native_request(self._claim, 'spawn')
            for attempt in (0, 1):
                request['expected_revision'] = self.store.read()['revision']
                result = self.store.record_spawn(request, proc)
                if (result.get('decision') == 'conflict'
                        and result.get('code') == 'revision_conflict'
                        and attempt == 0):
                    continue
                break
            if result.get('decision') not in ('appended', 'idempotent'):
                raise ConfigError('native_spawn_unproven')
            return None
        if kind == 'stop':
            process_observation.observe_original(proc)
            return None
        raise ConfigError('observe_kind_invalid')

    def finish(self, proc, actual):
        if not self._started:
            raise ConfigError('custody_not_started')
        return record_original_stop(
            self.store, proc, actual,
            permit_record_digest=self.permit_record_digest,
            expected_revision=self.store.read()['revision'])


__all__ = [
    'ProjectExecutionCustody', 'host_binding', 'git_identity', 'source_refs',
    'artifact_refs', 'input_digest', 'capture_value', 'capture_complete',
    'verify_raw', 'snapshot_for', 'record_original_stop',
    'record_original_reconcile']
