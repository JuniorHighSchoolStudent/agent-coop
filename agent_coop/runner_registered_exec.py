"""Registered execution plus per-child execution and recovery helpers."""
from .store_lifecycle import record_unobserved_process_failure


def prepare(handler, store, state, step):
    from . import runner_proposals as proposals
    from agent_coop import runner
    handler._store = store
    registered = proposals._registered(store, state, step)
    spec = registered['work_spec']
    if spec['execution_kind'] not in (runner.MODEL, runner.VERIFICATION):
        raise ValueError('step_not_registered_execution')
    proposal = handler._provider(store, state, proposals._work_ref(step))
    if not isinstance(proposal, dict):
        raise runner.Hold('launch_proposal_invalid')
    opened = proposals._open_permit(store, spec, registered['work_spec_ref'],
                                    registered['registration_record'], proposal)
    handler._opened[step] = (spec, opened)


def invoke(handler, current):
    from agent_coop import runner
    step = current.get('current_step')
    cached = handler._opened.pop(step, None)
    if cached is None or handler._store is None:
        raise runner.Hold('execution_plan_missing')
    spec, opened = cached
    summary = _execute(handler._store, spec, opened)
    if summary.get('hold') is not None:
        raise runner.Hold('execution_hold:' + str(summary['hold']))
    return {'project_execution_summary': summary}


def _execute(store, spec, opened, *, require_opinion=False):
    """Follow the pipeline_runtime entry; MODEL reconciles before fresh run."""
    from . import pipeline_runtime, project_execution_read as reader
    from agent_coop import runner
    if spec['execution_kind'] != runner.MODEL:
        result = pipeline_runtime.run_verification(
            store, opened['permit'], expected_revision=store.read()['revision'])
    else:
        resumed = _recover_child(store, store.read(), spec, None,
                                 permit=opened['permit'])
        if resumed is not None:
            result = {'decision': 'idempotent'}
        else:
            result = pipeline_runtime.run_model(
                store, opened['permit'],
                expected_revision=store.read()['revision'])
    summary = {'kind': spec['execution_kind'], 'work_ref': spec['work_ref'],
               'decision': result.get('decision'),
               'execution_receipt_digest': result.get('execution_receipt_digest')
               or result.get('item_digest'), 'hold': result.get('code')}
    if require_opinion and summary['hold'] is None:
        ctx = reader.permit_context(store, store.read(), opened['permit'], False)
        manifest = ctx['launch_manifest']
        session = manifest['session_id']
        opinion = store.append_typed_opinion({
            'schema': 'typed-opinion-request/2', 'log_dir': manifest['log_dir'],
            'work_ref': spec['work_ref'], 'authority_scope': 'pipeline_execution',
            'idempotency_key': 'opinion:%s:%s' % (session, ctx['attempt_id'])},
            expected_revision=store.read()['revision'])
        if opinion.get('decision') not in ('appended', 'idempotent'):
            raise runner.Hold('typed_opinion_rejected:' + str(opinion.get('code')))
    return summary


def _selected_permit(store, state, spec, proposal, approved):
    """Pin the permit by approved attempt/claim/epoch; never found[0]."""
    from . import project_execution_read as reader
    from agent_coop import runner
    rows = [row['record_digest'] for row in reader.project_rows(state, 'permit')
            if reader.document(row).get('work_ref') == spec['work_ref']]
    if not rows:
        return None
    if proposal is None:
        return rows[0] if len(rows) == 1 else None
    attempt = proposal.get('attempt_id')
    matches = []
    for digest in rows:
        ctx = reader.permit_context(store, state, digest, False)
        if ctx['attempt_id'] != attempt:
            continue
        if proposal.get('claim_id') and ctx['claim_id'] != proposal['claim_id']:
            continue
        if proposal.get('epoch') and ctx['epoch'] != proposal['epoch']:
            continue
        matches.append(digest)
    if len(matches) > 1:
        raise runner.Hold('resume_permit_ambiguous')
    if matches:
        return matches[0]
    if (approved is not None and approved.get('mode') in ('successor', 'fresh')
            and approved.get('attempt_id') == attempt):
        return None
    raise runner.Hold('resume_mismatch')


def _recover_child(store, state, spec, proposal, *, permit=None, approved=None):
    """Shared recovery: fresh with zero stop returns None; else resume; drift HOLDS."""
    from . import pipeline_runtime, project_execution_read as reader, reconciliation
    from .store import canonical_digest
    from agent_coop import runner
    if permit is None:
        permit = _selected_permit(store, state, spec, proposal, approved)
        if permit is None:
            return None
    ctx = reader.permit_context(store, state, permit, False)
    if (canonical_digest(ctx['work_spec']) != canonical_digest(spec)
            or (proposal is not None and ctx['attempt_id'] != proposal['attempt_id'])):
        raise runner.Hold('resume_mismatch')
    session = ctx['launch_manifest']['session_id']
    owned = any(isinstance(row, dict) and isinstance(row.get('document'), dict)
                and row['document'].get('work_ref') == spec['work_ref']
                and row['document'].get('session_id') == session
                and row['document'].get('attempt_id') == ctx['attempt_id']
                for row in (state.get('data') or {}).get('typed_terminals') or [])
    stops = [row['record_digest'] for op in ('stop', 'reconcile')
             for row in reader.project_rows(state, op)
             if reader.document(row)['observation'].get(
                 'permit_record_digest') == permit]
    if len(stops) > 1:
        raise runner.Hold('resume_stop_ambiguous')
    if stops:
        result = pipeline_runtime.resume_terminal(
            store, stops[0], expected_revision=store.read()['revision'])
        if result.get('decision') not in ('appended', 'idempotent'):
            raise runner.Hold('resume_terminal:' + str(result.get('code')))
        return {'permit': permit, 'resumed': True}
    if owned:
        raise runner.Hold('resume_stop_unproven')
    if proposal is not None:
        raise runner.Hold('resume_stop_unproven')
    loaded = reconciliation._registry(state)
    if loaded is None:
        raise runner.Hold('reconciliation_unproven')
    if any(row.get('claim_id') == ctx['claim_id'] and row.get('spawn') is not None
           and row.get('stop') is None for row in loaded[1]):
        raise runner.Hold('unknown_spawn')
    return None


def _retain_capture(store, name, exc):
    """Keep the same opaque candidate via public prestart_payload after errors."""
    try:
        from . import project_execution_recovery as recovery
        recovery.capture_candidate(store, store.read(), 'step:' + name, exc)
    except Exception:
        return None


def resume_stop(store, state, name):
    """Resume a unique qualified stop for a running step, then finish."""
    from . import pipeline_runtime, project_execution_read as reader
    work_ref = 'step:' + name
    permits = [row for row in reader.project_rows(state, 'permit')
               if reader.document(row).get('work_ref') == work_ref]
    if len(permits) != 1:
        return None
    stops = [row['record_digest'] for operation in ('stop', 'reconcile')
             for row in reader.project_rows(state, operation)
             if reader.document(row)['observation'].get(
                 'permit_record_digest') == permits[0]['record_digest']]
    if len(stops) != 1:
        return None
    try:
        result = pipeline_runtime.resume_terminal(
            store, stops[0], expected_revision=store.read()['revision'])
        if result.get('decision') not in ('appended', 'idempotent'):
            return None
        store.finish(name, {'project_execution_summary': {
            'kind': 'resume', 'work_ref': work_ref,
            'decision': result.get('decision')}})
        return store.read()
    except Exception:
        return None


def consume_and_run(driver, store, ctx, name, recovery):
    """Only the first appended consume resumes the original handler."""
    from . import project_execution
    from . import runner_proposals as proposals
    from agent_coop import runner
    if ctx['consume'] is not None:
        return None
    if store.read().get('paused'):
        return store.read()
    try:
        if recovery.append_consume(store, ctx['authorize']) != 'appended':
            return None
        project_execution.require_current_mode(
            store, store.read(), proposals._work_ref(name))
    except Exception:
        return None
    if store.read().get('paused'):
        return store.read()
    try:
        report = _execute(store, ctx['spec'], {
            'gate': ctx['gate'], 'source': ctx['source'],
            'permit': ctx['permit'], 'claim': ctx['claim']})
    except runner.Hold as error:
        return runner.record_hold(store, error)
    except Exception as exc:
        store.fail(name, str(exc))
        record_unobserved_process_failure(store, name)
        _retain_capture(store, name, exc)
        return store.read()
    if report.get('hold') is not None:
        return None
    try:
        store.finish(name, {'project_execution_summary': report})
    except Exception:
        return None
    return store.read()


def consume_and_review(driver, store, ctx, name, recovery):
    """review_control parent: first appended consume runs the original review."""
    from . import project_execution
    from . import runner_proposals as proposals
    from . import runner_review_control as review
    from agent_coop import runner
    if ctx['consume'] is not None:
        return None
    if store.read().get('paused'):
        return store.read()
    try:
        if recovery.append_consume(store, ctx['authorize']) != 'appended':
            return None
        project_execution.require_current_mode(
            store, store.read(), proposals._work_ref(name))
    except Exception:
        return None
    if store.read().get('paused'):
        return store.read()
    handler = driver.handlers.get(name)
    if handler is None:
        return None
    if ctx.get('recovery_kind') == recovery.PARTIAL_KIND:
        plan = ctx.get('plan') or {}
        handler._partial_plan = review._partial_execution_plans(plan)
    try:
        prepare = getattr(handler, 'prepare', None)
        if callable(prepare):
            prepare(store, store.read(), name)
        updates = handler(store.read())
    except runner.Hold as error:
        return runner.record_hold(store, error)
    except Exception as exc:
        store.fail(name, str(exc))
        record_unobserved_process_failure(store, name)
        _retain_capture(store, name, exc)
        return store.read()
    if not isinstance(updates, dict):
        store.fail(name, 'handler returned non-dict result')
        record_unobserved_process_failure(store, name)
        return store.read()
    store.finish(name, updates)
    return store.read()


__all__ = ['_execute', '_recover_child', '_selected_permit', '_retain_capture',
           'resume_stop', 'consume_and_run', 'consume_and_review']
