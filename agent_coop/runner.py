"""Runner: single bounded driver holding a non-blocking file lock per round.
Registers RegisteredExecutionHandler (registered model/verification steps)
and ReviewControlHandler (parent content seats run concurrently, then SUP).
The provider only proposes; Core re-verifies independently, no launcher.
"""
import sys
from pathlib import Path

from .store import Store, file_lock

MODEL = 'model'
VERIFICATION = 'verification_command'
REVIEW = 'review_control'

class Hold(RuntimeError):
    """Evidence/permit incomplete: stop round, keep facts, no fail/re-dispatch."""

def _append(store, request, gate):
    result = store.append_lifecycle_receipt(
        request, expected_revision=store.read()['revision'],
        controller_check=gate)
    if result.get('decision') not in ('appended', 'idempotent'):
        raise ValueError('lifecycle_append_rejected: ' + str(result.get('code')))
    return result['item_digest']

class RegisteredExecutionHandler:
    """Registered model / verification_command step; prepare before begin."""

    def __init__(self, launch_provider):
        if not callable(launch_provider):
            raise ValueError('launch_provider_required')
        self._provider = launch_provider
        self._store = None
        self._opened = {}

    def prepare(self, store, state, step):
        from . import runner_registered_exec as registered
        registered.prepare(self, store, state, step)

    def __call__(self, current):
        from . import runner_registered_exec as registered
        return registered.invoke(self, current)

class ReviewControlHandler:
    """One parent review_control step: concurrent content seats, deferred SUP."""

    def __init__(self, launch_provider, *, max_workers=2):
        if not callable(launch_provider):
            raise ValueError('launch_provider_required')
        self._provider = launch_provider
        self._store = None
        self._max_workers = max(1, int(max_workers))

    def prepare(self, store, state, step):
        from . import runner_review_control as review
        review.prepare(self, store, state, step)

    def __call__(self, current):
        from . import runner_review_control as review
        return review.invoke(self, self._store, current)

    def _prepare_children(self, store, state, registered, children):
        from . import runner_review_control as review
        return review.prepare_children(self, store, state, registered, children)

    def _invoke_concurrent(self, store, children, plans):
        from . import runner_review_control as review
        return review.invoke_concurrent(self, store, children, plans)

class Runner:
    def __init__(self, root, handlers, *, resource_controller=None,
                 goal_context_provider=None):
        self.root = Path(root)
        self.handlers = handlers
        self.resource_controller = resource_controller
        self.goal_context_provider = goal_context_provider
        self._store = Store(self.root)

    @property
    def store(self):
        if self._store.root != Path(self.root):
            self._store = Store(self.root)
        return self._store

    def run(self, max_steps=None):
        if max_steps is not None and (
                isinstance(max_steps, bool)
                or not isinstance(max_steps, int)
                or max_steps < 0):
            raise ValueError('max_steps must be a non-negative int or None')
        lock_path = self.root / '.runtime' / 'run.lock'
        with file_lock(lock_path, blocking=False):
            return self._run_locked(max_steps)

    def _run_locked(self, max_steps):
        from . import runner_proposals as proposals
        store = self.store
        state, policy = proposals.preflight_state(self, store)
        executed = proposals.settle_exits(store, state, max_steps)
        state = store.read()
        if any(step['status'] == 'running' for step in state['steps']):
            state = recover_running(self, store, state, max_steps)
            executed += 1
        if state['phase'] == 'reconciliation_required':
            return state
        if policy is not None and state['phase'] != 'blocked':
            store.publish()
        return proposals.step_loop(self, store, policy, max_steps, executed)

def recover_running(driver, store, state, max_steps):
    """Consume the single qualified prestart chain for a running step."""
    from . import project_execution_recovery as recovery
    from . import runner_proposals as proposals
    from . import runner_registered_exec as registered
    current = store.read()
    if current.get('paused'):
        return current
    running = [step for step in current['steps'] if step['status'] == 'running']
    if len(running) == 1 and max_steps != 0:
        name = running[0]['name']
        done = registered.resume_stop(store, store.read(), name)
        if done is not None:
            return done
        try:
            ctx = recovery.resume_context(
                store, current, proposals._work_ref(name),
                runner_callable=driver._run_locked)
        except Hold as error:
            return record_hold(store, error)
        except Exception:
            ctx = None
        if ctx is not None and ctx.get('recovery_kind') == recovery.PREPARED_KIND:
            return resume_prepared(driver, store, name, ctx)
        if (ctx is not None and ctx.get('recovery_kind') in (
                recovery.REVIEW_KIND, recovery.PARTIAL_KIND)):
            done = registered.consume_and_review(driver, store, ctx, name, recovery)
            if done is not None:
                return done
        elif (ctx is not None
              and ctx['spec']['execution_kind'] in (MODEL, VERIFICATION)):
            done = registered.consume_and_run(driver, store, ctx, name, recovery)
            if done is not None:
                return done
        state = store.read()
    if state['phase'] != 'reconciliation_required':
        store.update(phase='reconciliation_required')
    return store.read()

def resume_prepared(driver, store, name, context):
    """Re-consume collected facts and the original acceptance gate only."""
    from . import runner_proposals as proposals
    from .runner_review_control import _accept_after_review
    try:
        handler = context['handler']
        proposal = handler._provider(store, store.read(), proposals._work_ref(name))
        _accept_after_review(store, context['policy'], proposal)
    except Hold as error:
        return record_hold(store, error)
    store.finish(name, {'review_control_summary': {
        'parent': proposals._work_ref(name),
        'resumed_from': context['consume']['record_digest']}})
    return store.read()

def bind_hold(actual_hold):
    """Bind this module's Hold to the host's real Hold class object."""
    global Hold
    if not (isinstance(actual_hold, type) and issubclass(actual_hold, RuntimeError)):
        raise ValueError('hold_class_required')
    Hold = actual_hold
    return Hold

def partial_runtime_helpers():
    """Return exact helper/class objects bound to this module globals."""
    return {
        'Hold': Hold,
        '_execute': _execute,
        '_recover_child': _recover_child,
        '_prepare_child': _prepare_child,
        '_prepare_children': ReviewControlHandler._prepare_children,
        '_invoke_concurrent': ReviewControlHandler._invoke_concurrent,
        '_accept_after_review': _accept_after_review,
        '_selected_permit': _selected_permit,
        '_check_materialized': _check_materialized}

_REGISTERED_RUNTIME = None

def registered_runtime():
    if _REGISTERED_RUNTIME is None:
        raise ValueError('registered_runtime_required')
    return _REGISTERED_RUNTIME

def bind_registered_handlers(module):
    """Normal-cold composition: keep registered callables, no code rewrite."""
    from types import ModuleType
    global ReviewControlHandler, RegisteredExecutionHandler, _REGISTERED_RUNTIME
    if (not isinstance(module, ModuleType) or module.__name__ == __name__
            or not callable(getattr(module, 'partial_runtime_helpers', None))):
        raise ValueError('registered_runtime_required')
    bind_hold(module.Hold)
    ReviewControlHandler = module.ReviewControlHandler
    RegisteredExecutionHandler = module.RegisteredExecutionHandler
    _REGISTERED_RUNTIME = module
    return module

def record_hold(store, error):
    """Project the real gate result into a blocked state at the same revision."""
    import json
    from .store_transactions import mutate_managed_transaction
    before = store.read()
    reason = str(error)
    result = getattr(error, 'gate_result', None)
    if isinstance(result, dict):
        reason += ':' + json.dumps(result, sort_keys=True, ensure_ascii=False,
                                   separators=(',', ':'))

    def apply(state, revision):
        if state['revision'] != before['revision']:
            return False, None
        if state.get('phase') == 'blocked' and state.get('error') == reason:
            return False, None
        state.update(phase='blocked', error=reason)
        return True, None

    mutate_managed_transaction(store, apply)
    return store.read()

from . import runner_proposals as _proposals
from . import runner_review_control as _review
from . import runner_registered_exec as _exec

for _module in (_proposals, _review, _exec):
    for _exported in getattr(_module, '__all__', ()):
        globals()[_exported] = getattr(_module, _exported)
del _module, _exported

resource_controller = None

def fail(*_args, **_kwargs):
    """Compatibility placeholder; real failures go through Store.fail."""
    raise RuntimeError('runner_fail_unbound')

__all__ = [
    'Hold', 'MODEL', 'VERIFICATION', 'REVIEW',
    'RegisteredExecutionHandler', 'ReviewControlHandler', 'Runner',
    'bind_hold', 'partial_runtime_helpers', 'bind_registered_handlers',
    'registered_runtime', 'record_hold', 'fail', 'resource_controller',
    '_append', '_work_ref', '_file_ref', '_registered', '_gate', '_held_claim',
    '_lc', '_freeze', '_review_parent', '_reserve', '_issue_pin', '_manifest',
    '_permit', '_append_start', '_open_permit', '_has_own', '_execute',
    '_recover_child', '_selected_permit', '_retain_capture', '_prepare_child',
    '_check_materialized', '_partial_execution_plans',
    '_require_approved_proposal', '_approved_manifest_source',
    '_require_report', '_seat_kinds', '_accept_after_review',
    'preflight_state', 'settle_exits', 'step_loop', 'run_pending',
    'next_pending', 'resume_stop', 'consume_and_run', 'consume_and_review']
