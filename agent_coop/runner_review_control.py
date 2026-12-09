"""Review-control orchestration: content seats concurrently, then SUP seats."""
import copy
from .store import canonical_digest


def prepare(handler, store, state, step):
    from . import runner_proposals as proposals
    handler._store = store
    spec = proposals._registered(store, state, step)['work_spec']
    if spec['execution_kind'] != 'review_control':
        raise ValueError('step_not_review_control')


def invoke(handler, store, current):
    from . import project_execution_read as reader
    from . import runner_proposals as proposals
    from . import runner_registered_exec as registered_exec
    from .pipeline_acceptance_contracts import validate_policy
    from agent_coop import runner
    step = current.get('current_step')
    if store is None:
        raise runner.Hold('store_handle_required')
    registered = proposals._registered(store, current, step)
    parent = registered['work_spec']
    policy = validate_policy(reader.read_json_ref(registered['pipeline_policy_ref']))
    seats = _seat_kinds(policy, parent)
    content = [child for child in parent['review_children']
               if seats.get(child['work_ref']) != 'supervision']
    supervisors = [child for child in parent['review_children']
                   if seats.get(child['work_ref']) == 'supervision']
    content_plans = prepare_children(handler, store, current, registered, content)
    reports = {}
    reports.update(invoke_concurrent(handler, store, content, content_plans))
    supervisor_plans = prepare_children(
        handler, store, store.read(), registered, supervisors)
    for child in supervisors:
        report = registered_exec._execute(
            store, *supervisor_plans[child['work_ref']], require_opinion=True)
        _require_report(report, 'review_supervisor_hold')
        reports[child['work_ref']] = report
    parent_proposal = handler._provider(store, store.read(), proposals._work_ref(step))
    _accept_after_review(store, policy, parent_proposal)
    return {'review_control_summary': {
        'parent': proposals._work_ref(step), 'children': sorted(reports),
        'content': len(content), 'supervision': len(supervisors)}}


def prepare_children(handler, store, state, registered, children):
    """Serially do claim/pin/permit/start LC writes, then invoke concurrently."""
    from agent_coop import runner
    plans = {}
    plan = getattr(handler, '_partial_plan', None) or {}
    for child in children:
        proposal = handler._provider(store, state, child['work_ref'])
        if not isinstance(proposal, dict):
            raise runner.Hold('child_proposal_missing')
        approved = plan.get(child['work_ref'])
        if approved is not None:
            _require_approved_proposal(proposal, approved)
        plans[child['work_ref']] = _prepare_child(
            store, store.read(), registered, child, proposal, approved)
    return plans


def invoke_concurrent(handler, store, children, plans):
    from concurrent.futures import ThreadPoolExecutor
    from . import runner_registered_exec as registered_exec
    reports = {}
    with ThreadPoolExecutor(max_workers=handler._max_workers) as pool:
        futures = {pool.submit(
            registered_exec._execute, store, *plans[child['work_ref']],
            require_opinion=True): child['work_ref'] for child in children}
        for future in futures:
            report = future.result()
            _require_report(report, 'review_content_hold')
            reports[futures[future]] = report
    return reports


def _prepare_child(store, state, registered, child, proposal, approved=None):
    """Derive read-only WorkSpec -> freeze -> claim/pin/permit -> child start."""
    from . import project_execution_read as reader
    from . import runner_proposals as proposals
    from . import runner_registered_exec as registered_exec
    from .authority_guard import ConfigError
    from agent_coop import runner
    if approved is not None:
        _require_approved_proposal(proposal, approved)
    try:
        template = proposals._registered(
            store, state, child['work_ref'][len('step:'):])['work_spec_ref']
        derived = reader.resolve_registered_work(
            store, state, template,
            parent_work_ref=proposals._work_ref(state.get('current_step')),
            delivery_record_digest=proposal.get('delivery_record_digest'),
            verification_refs=proposal.get('verification_refs'))
        selected = registered_exec._selected_permit(
            store, state, derived, proposal, approved)
        if selected is not None:
            _check_materialized(store, {'permit': selected}, approved, proposal)
        recovered = registered_exec._recover_child(
            store, state, derived, proposal, permit=selected, approved=approved)
    except (ValueError, ConfigError) as error:
        raise runner.Hold('review_child_recover:' + str(error))
    if recovered is not None:
        _check_materialized(store, recovered, approved, proposal)
        return (derived, recovered)
    if approved is not None and approved.get('mode') != 'reuse':
        _approved_manifest_source(proposal, approved)
    spec_ref = proposals._freeze(proposal['work_spec_path'], derived)
    opened = proposals._open_permit(store, derived, spec_ref,
                                    registered['registration_record'], proposal)
    _check_materialized(store, opened, approved, proposal)
    proposals._append_start(store, opened['gate'], derived, proposal,
                            opened['permit'], opened['claim'], opened['source'])
    return (derived, opened)


def _check_materialized(store, opened, approved, proposal=None):
    """After pin, verify the actual permit, derived read-only work and manifest."""
    if approved is None or approved.get('mode') == 'reuse':
        return
    from . import project_execution_read as reader
    from . import profile_launch_compile
    from . import runner_proposals as proposals
    from .authority_guard import ConfigError
    from agent_coop import runner
    if proposal is None:
        raise runner.Hold('partial_proposal_missing')
    try:
        _require_approved_proposal(proposal, approved)
        _approved_manifest_source(proposal, approved)
        state = store.read()
        context = reader.permit_context(store, state, opened['permit'], False)
        manifest, spec = context['launch_manifest'], context['work_spec']
        for key in ('session_id', 'log_dir', 'cwd'):
            if manifest.get(key) != approved[key]:
                raise runner.Hold('partial_manifest_drift:' + key)
        if (context['attempt_id'] != approved['attempt_id']
                or spec['work_ref'] != approved['work_ref']
                or spec['role_instance_id'] != approved['role_instance_id']):
            raise runner.Hold('partial_attempt_drift')
        if (context['claim_id'] == approved.get('previous_claim_id')
                or context['epoch'] == approved.get('previous_epoch')
                or context['attempt_id'] == approved.get('previous_attempt_id')):
            raise runner.Hold('partial_successor_old_identity')
        if (spec['write_paths'] or spec['execution_kind'] != runner.MODEL
                or spec['execution_root_ref'].get('workspace_root')
                != approved['cwd']):
            raise runner.Hold('partial_resolved_work_drift')
        group = proposals._review_parent(store, spec['work_ref'])
        registered = proposals._registered(
            store, state, spec['work_ref'][len('step:'):])
        expected = reader.resolve_registered_work(
            store, state, registered['work_spec_ref'], parent_work_ref=group,
            delivery_record_digest=approved['delivery_record_digest'],
            verification_refs=approved['verification_refs'])
        if canonical_digest(spec) != canonical_digest(expected):
            raise runner.Hold('partial_resolved_work_drift')
        reader.require_review_resolved(
            store, state, spec, registered['registration_record'])
        permit = reader.execution_op(state, opened['permit'], 'permit')
        pin = reader.find_pin(
            state, reader.document(permit)['observation']['pin_digest'])
        provenance = pin.get('dispatch_provenance') or {}
        if (pin.get('attempt_id') != approved['attempt_id']
                or pin.get('role_instance_id') != approved['role_instance_id']
                or provenance.get('claim_id') != context['claim_id']
                or provenance.get('lease_epoch') != context['epoch']):
            raise runner.Hold('partial_pin_drift')
        if approved.get('mode') == 'successor' and pin['candidate_identity'].get(
                'runtime_profile_id') != approved['profile_target']:
            raise runner.Hold('partial_profile_drift')
        resolved = profile_launch_compile.compile_launch(
            reader.current_bundle(store, state, spec), pin,
            spec['execution_root_ref'])
        if (manifest['resolved_profile_digest'] != resolved['profile_digest']
                or manifest['artifact_refs'] != resolved['artifact_digests']):
            raise runner.Hold('partial_profile_drift')
    except (ConfigError, ValueError, TypeError, KeyError, OSError) as error:
        raise runner.Hold(
            'partial_materialization_unproven:' + str(error)) from error


def _partial_execution_plans(proof):
    """Old Q1 proves its stop; only the approved new Q2/SUP plans execute."""
    entries = {}
    for selection in proof['selections']:
        mode = selection['mode']
        if mode == 'reuse':
            entry = dict(selection)
        else:
            source = (proof['successor'] if mode == 'successor'
                      else proof['supervision_plan'])
            entry = dict(source, mode=mode)
            if mode == 'fresh':
                for key in ('delivery_record_digest', 'verification_refs'):
                    entry[key] = proof['successor'][key]
            if mode == 'successor':
                entry.update(previous_attempt_id=selection['attempt_id'],
                             previous_claim_id=selection['claim_id'],
                             previous_epoch=selection['epoch'])
        entries[selection['work_ref']] = entry
    return entries


def _require_approved_proposal(proposal, approved):
    """Reject proposal drift before reserve, preserving the approved identity."""
    from agent_coop import runner
    if proposal.get('attempt_id') != approved.get('attempt_id'):
        raise runner.Hold('partial_attempt_drift')
    if approved.get('mode') in ('successor', 'fresh'):
        for key in ('delivery_record_digest', 'verification_refs'):
            if proposal.get(key) != approved[key]:
                raise runner.Hold('partial_proposal_drift:' + key)
    if approved.get('mode') == 'successor':
        pin = proposal.get('pin_request') or {}
        identity = pin.get('candidate_identity') or {}
        if identity.get('runtime_profile_id') != approved['profile_target']:
            raise runner.Hold('partial_profile_drift')
    if approved.get('mode') in ('successor', 'fresh'):
        declared = proposal.get('manifest_construction_source_ref')
        if (declared is not None
                and declared != approved['manifest_construction_source_ref']):
            raise runner.Hold('partial_construction_drift')
        _approved_manifest_source(proposal, approved)


def _approved_manifest_source(proposal, approved):
    """Read the real lazy Mapping constructor binding without materializing it."""
    from collections.abc import Mapping
    from .resource_policy import controller_binding
    from agent_coop import runner
    manifest = proposal.get('manifest')
    if not isinstance(manifest, Mapping) or isinstance(manifest, dict):
        raise runner.Hold('partial_construction_unproven')
    try:
        binding = controller_binding(type(manifest).__iter__)
        actual = {'path': binding['path'], 'sha256': binding['sha256']}
    except (ValueError, TypeError, OSError, KeyError) as error:
        raise runner.Hold('partial_construction_unproven') from error
    if actual != approved['manifest_construction_source_ref']:
        raise runner.Hold('partial_construction_drift')


def _require_report(report, code):
    from agent_coop import runner
    if report.get('hold') is not None:
        raise runner.Hold(code + ':' + str(report['hold']))


def _seat_kinds(policy, parent):
    from .pipeline_acceptance_contracts import review_slots_by_work_ref
    slots = review_slots_by_work_ref(policy)
    kinds = {}
    for child in parent['review_children']:
        slot = slots.get(child['work_ref'])
        if (slot is None or slot.get('kind') == 'author'
                or slot.get('profile_role') != child['role_instance_id']):
            raise ValueError('review_seat_unbound')
        kinds[child['work_ref']] = slot['kind']
    return kinds


def _accept_after_review(store, policy, parent_proposal):
    """Accept accurately after independent review, on the current adoption."""
    from . import pipeline_acceptance_lifecycle as lifecycle
    from agent_coop import runner
    refs = None if not isinstance(parent_proposal, dict) else parent_proposal.get(
        'verification_refs')
    result = lifecycle.accept_current(
        store, store.read(), policy, verification_refs=refs)
    if not isinstance(result, dict) or result.get('decision') != 'accepted':
        code = result.get('code') if isinstance(result, dict) else 'unknown'
        error = runner.Hold('parent_accept_withheld:' + str(code))
        error.gate_result = copy.deepcopy(result)
        raise error
    return result


__all__ = [
    '_prepare_child', '_check_materialized', '_partial_execution_plans',
    '_require_approved_proposal', '_approved_manifest_source',
    '_require_report', '_seat_kinds', '_accept_after_review']
