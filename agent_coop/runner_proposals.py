"""Proposal -> reserve -> permit -> start storage steps and the bounded loop."""
import hashlib
from pathlib import Path


def _work_ref(step):
    return 'step:' + step


def _file_ref(path):
    from .paths import canonical_absolute
    absolute = canonical_absolute(path)
    digest_value = hashlib.sha256(Path(absolute).read_bytes()).hexdigest()
    return {'path': absolute, 'sha256': digest_value}


def _registered(store, state, step):
    """Read the immutable WorkSpec from verified work_dispatch/register."""
    from . import work_dispatch
    return work_dispatch.read_registered_work(store, state, _work_ref(step))


def _gate(registration):
    """Build the trusted Controller from the collected registration."""
    from . import work_dispatch
    observation = registration['document']['observation']
    return work_dispatch.ProjectExecutionGate(
        observation['authority_ref'], observation['source_use_ref'])


def _held_claim(state, work_ref):
    rows = (state.get('data') or {}).get('claims') or []
    matches = [row for row in rows
               if isinstance(row, dict) and row.get('work_ref') == work_ref
               and row.get('occupancy') == 'held']
    if len(matches) != 1:
        raise ValueError('execution_claim_unproven')
    return matches[0]


def _lc(schema, work_ref, source, key, observation, parent_work_ref=None):
    return {'schema': schema, 'idempotency_key': key, 'receipt_id': key,
            'work_ref': work_ref, 'axis': 'project_execution', 'source': source,
            'parent_work_ref': parent_work_ref, 'evidence_refs': [],
            'observation': observation}


def _freeze(path, value):
    """Exclusively freeze plain JSON and return a real FileRef."""
    from .paths import write_json
    try:
        write_json(path, value, exclusive=True)
    except FileExistsError:
        pass
    return _file_ref(path)


def _review_parent(store, work_ref):
    """Recompute child->parent from verified registration/review_group."""
    from . import lifecycle_axes
    group = lifecycle_axes.review_group(store.read(), work_ref)
    return None if group is None else group['parent']


def _reserve(store, gate, registration, spec, spec_ref, proposal, source):
    key = 'project-execution:reserve:%s:%s' % (
        spec['work_ref'], proposal['attempt_id'])
    request = _lc('project-execution-request/1', spec['work_ref'], source, key, {
        'operation': 'reserve',
        'registration_record_digest': registration['record_digest'],
        'work_spec_ref': spec_ref,
        'attempt_id': proposal['attempt_id'],
        'role_instance_id': spec['role_instance_id'],
        'execution_root_ref': spec['execution_root_ref'],
        'goal_context': proposal['goal_context']},
        parent_work_ref=_review_parent(store, spec['work_ref']))
    from agent_coop import runner
    return runner._append(store, request, gate)


def _issue_pin(store, spec, proposal, claim):
    """Model only: provider supplies candidate identity; Core recomputes it."""
    from agent_coop import runner
    if spec['execution_kind'] != runner.MODEL:
        return None
    pin = proposal.get('pin_request')
    if not isinstance(pin, dict):
        raise runner.Hold('formal_pin_proposal_missing')
    request = {
        'schema': 'attempt-pin-issue-request/1',
        'idempotency_key': 'attempt-pin:%s:%s' % (
            spec['work_ref'], proposal['attempt_id']),
        'project_id': spec['project_id'], 'attempt_id': proposal['attempt_id'],
        'binding_digest': spec['execution_root_ref']['binding_digest'],
        'role_instance_id': spec['role_instance_id'],
        'subject_kind': pin['subject_kind'],
        'work_ref_or_package_id': spec['work_ref'],
        'candidate_identity': pin['candidate_identity'],
        'dispatch_provenance': {
            'claim_id': claim['claim_id'], 'lease_epoch': claim['epoch']},
        'evidence_category': pin['evidence_category'],
        'product_selector_failure_digest': pin.get(
            'product_selector_failure_digest')}
    result = store.issue_attempt_pin(
        request, expected_revision=store.read()['revision'])
    if result.get('decision') not in ('appended', 'idempotent'):
        raise ValueError('formal_pin_rejected: ' + str(result.get('code')))
    return result['item_digest']


def _manifest(spec, proposal, work_spec_ref):
    """Independently recompute the launch manifest; reject caller shapes."""
    from . import project_execution_contracts as contracts
    from agent_coop import runner
    draft = dict(proposal.get('manifest') or {})
    if not draft:
        raise runner.Hold('launch_manifest_proposal_missing')
    draft['resolved_work_spec_ref'] = work_spec_ref
    manifest = contracts.validate_launch_manifest(draft)
    if manifest['execution_kind'] != spec['execution_kind']:
        raise ValueError('manifest_kind_mismatch')
    if manifest['cwd'] != spec['execution_root_ref'].get('workspace_root'):
        raise ValueError('manifest_root_mismatch')
    if manifest['input_bundle_ref'] != spec['input_bundle_ref']:
        raise ValueError('manifest_input_mismatch')
    return _freeze(proposal['manifest_path'], manifest), manifest


def _permit(store, gate, spec, proposal, reserve, claim, pin, manifest_ref,
            source):
    key = 'project-execution:permit:%s:%s' % (
        spec['work_ref'], proposal['attempt_id'])
    request = _lc('project-execution-request/1', spec['work_ref'], source, key, {
        'operation': 'permit', 'reservation_record_digest': reserve,
        'claim_id': claim['claim_id'], 'epoch': claim['epoch'],
        'pin_digest': pin, 'launch_manifest_ref': manifest_ref,
        'goal_context': proposal['goal_context']},
        parent_work_ref=_review_parent(store, spec['work_ref']))
    from agent_coop import runner
    return runner._append(store, request, gate)


def _append_start(store, gate, spec, proposal, permit, claim, source):
    """Review child seats append their own start via the public LC, not begin."""
    key = 'project-execution:start:%s:%s' % (
        spec['work_ref'], proposal['attempt_id'])
    request = _lc('project-execution-request/1', spec['work_ref'], source, key, {
        'operation': 'start', 'permit_record_digest': permit,
        'claim_id': claim['claim_id'], 'epoch': claim['epoch'],
        'goal_context': proposal['goal_context']},
        parent_work_ref=_review_parent(store, spec['work_ref']))
    from agent_coop import runner
    return runner._append(store, request, gate)


def _open_permit(store, spec, spec_ref, registration, proposal):
    """reserve -> (model) pin -> exclusive manifest -> permit; return context."""
    from . import work_dispatch
    gate = _gate(registration)
    observation = registration['document']['observation']
    source = work_dispatch._load_authority(
        observation['authority_ref'])['receiver_id']
    reserve = _reserve(store, gate, registration, spec, spec_ref, proposal, source)
    claim = _held_claim(store.read(), spec['work_ref'])
    pin = _issue_pin(store, spec, proposal, claim)
    manifest_ref, _value = _manifest(spec, proposal, spec_ref)
    permit = _permit(store, gate, spec, proposal, reserve, claim, pin,
                     manifest_ref, source)
    return {'gate': gate, 'source': source, 'permit': permit,
            'claim': _held_claim(store.read(), spec['work_ref'])}


def _has_own(state, work_ref):
    """Read-only, non-authoritative: same work_ref has a terminal and opinion."""
    docs = [r.get('document') for r in (state.get('data') or {}).get(
        'typed_terminals') or [] if isinstance(r, dict)]
    return (any(isinstance(d, dict) and d.get('work_ref') == work_ref for d in docs)
            and any(isinstance(r, dict) and r.get('work_ref') == work_ref
                    for r in (state.get('data') or {}).get('typed_opinions') or []))


def preflight_state(driver, store):
    from .stage_policy import preflight
    state = store.read()
    return state, preflight(state, driver.handlers)


def settle_exits(store, state, max_steps):
    if max_steps == 0:
        return 0
    from . import project_pin_reservation
    try:
        if project_pin_reservation.advance_exit(store, state):
            return 1
    except Exception:
        pass
    return 0


def step_loop(driver, store, policy, max_steps, executed):
    from .stage_policy import preflight
    from .resource_exit import advance, should_advance
    while True:
        state = store.read()
        if policy is not None:
            preflight(state, driver.handlers)
        if state['paused'] or state['phase'] == 'reconciliation_required':
            break
        if max_steps is not None and executed >= max_steps:
            break
        blocked = state['phase'] == 'blocked'
        if blocked or should_advance(state):
            if not advance(store, state, driver.resource_controller, executed):
                if blocked:
                    return state
                break
            executed += 1
            continue
        step = next_pending(state)
        if step is None:
            break
        outcome = run_pending(driver, store, step)
        if outcome in ('pause', 'hold'):
            return store.read()
        if outcome == 'fail':
            break
        executed += 1
    try:
        store.publish()
    except BlockingIOError:
        pass
    return store.read()


def run_pending(driver, store, step):
    from .store import PausedError
    from .store_lifecycle import record_unobserved_process_failure
    from . import runner_registered_exec as registered
    from agent_coop import runner
    name = step['name']
    handler = driver.handlers.get(name)
    if handler is None:
        raise ValueError(f'no handler for step {name}')
    try:
        goal_context = None
        if driver.goal_context_provider is not None:
            goal_context = driver.goal_context_provider(store.read(), name)
        prepare = getattr(handler, 'prepare', None)
        if callable(prepare):
            prepare(store, store.read(), name)
        store.begin(name, goal_context=goal_context)
    except PausedError:
        return 'pause'
    except runner.Hold as error:
        runner.record_hold(store, error)
        return 'hold'
    current = store.read()
    try:
        updates = handler(current)
    except runner.Hold as error:
        runner.record_hold(store, error)
        return 'hold'
    except Exception as exc:
        store.fail(name, str(exc))
        record_unobserved_process_failure(store, name)
        registered._retain_capture(store, name, exc)
        return 'fail'
    if not isinstance(updates, dict):
        store.fail(name, 'handler returned non-dict result')
        record_unobserved_process_failure(store, name)
        return 'fail'
    store.finish(name, updates)
    return 'ok'


def next_pending(state):
    for step in state['steps']:
        if step['status'] == 'pending':
            return step
    return None


__all__ = [
    '_work_ref', '_file_ref', '_registered', '_gate', '_held_claim', '_lc',
    '_freeze', '_review_parent', '_reserve', '_issue_pin', '_manifest',
    '_permit', '_append_start', '_open_permit', '_has_own',
    'preflight_state', 'settle_exits', 'step_loop', 'run_pending', 'next_pending']
