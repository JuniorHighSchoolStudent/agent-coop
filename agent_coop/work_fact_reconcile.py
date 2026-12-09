"""Snapshot reconciliation: retire terminal facts, keep obligations.

Pure read-correction; rewrites only work_facts and history_index.
"""
from .work_fact_derivation import (
    _claim_by_attempt, _recovery_qualified_end, _reopen_work_items,
    _review_child_terminals, facts_from_steps)


def recovery_not_started(state, work_ref):
    """Pure read: signed recover_prestart with no registry spawn."""
    from agent_coop import work_fact
    evidenced = False
    partial = False
    for row in (state.get('data') or {}).get('lifecycle_receipts') or []:
        document = work_fact._signed_document(row)
        if document is None:
            continue
        observation = document.get('observation')
        if (document.get('axis') == 'project_execution'
                and document.get('work_ref') == work_ref
                and isinstance(observation, dict)
                and observation.get('operation')
                == work_fact.RECOVERY_OPERATION):
            evidenced = True
            if (observation.get('recovery_kind')
                    == work_fact.PARTIAL_RECOVERY_KIND):
                partial = True
    if not evidenced:
        return False
    if partial:
        # This kind admits a real spawn+stop; never claim prestart absence.
        return False
    from .reconciliation import _registry
    loaded = _registry(state)
    if loaded is None:
        return False
    claims, rows = loaded
    claim_ids = {item['claim_id'] for item in claims
                 if item.get('work_ref') == work_ref}
    return not any(row.get('spawn') is not None
                   and row.get('claim_id') in claim_ids for row in rows)


def _step_done(state, work_ref):
    name = work_ref[len('step:'):] if isinstance(work_ref, str) else None
    return any(item.get('name') == name and item.get('status') == 'done'
               for item in state.get('steps') or [])


def _partial_pairs(state, work_ref):
    """Pick the unique partial authorize/consume pair; ambiguity fails closed."""
    from agent_coop import work_fact
    authorizes, consumes = [], []
    for row in (state.get('data') or {}).get('lifecycle_receipts') or []:
        document = work_fact._signed_document(row)
        if (document is None
                or document.get('axis') != 'project_execution'
                or document.get('work_ref') != work_ref):
            continue
        observation = document.get('observation')
        if (not isinstance(observation, dict)
                or observation.get('operation')
                != work_fact.RECOVERY_OPERATION
                or observation.get('recovery_kind')
                != work_fact.PARTIAL_RECOVERY_KIND):
            continue
        if observation.get('action') == 'authorize':
            authorizes.append((row, observation))
        elif observation.get('action') == 'consume':
            consumes.append((row, observation))
    if not authorizes and not consumes:
        return None
    if len(authorizes) != 1 or len(consumes) != 1:
        return {'invalid': True}
    if (consumes[0][1].get('previous_recovery_digest')
            != authorizes[0][0].get('record_digest')):
        return {'invalid': True}
    return {'authorize': authorizes[0], 'consume': consumes[0]}


def _child_qualified(state, work_ref, claim_id, epoch):
    """Selected child must be released, qualified, and really spawned/stopped."""
    from agent_coop.reconciliation import _registry, qualified_release_pair
    loaded = _registry(state)
    if loaded is None:
        return False
    claims, rows = loaded
    claim = next((item for item in claims
                  if item.get('claim_id') == claim_id), None)
    if (claim is None or claim.get('work_ref') != work_ref
            or claim.get('epoch') != epoch
            or claim.get('occupancy') != 'released'
            or not qualified_release_pair(state, claim)):
        return False
    return any(item.get('claim_id') == claim_id
               and item.get('spawn') is not None
               and item.get('stop') is not None for item in rows)


def _accepted_parent(state, work_ref):
    """Only this registered review parent's active policy and subject count."""
    from agent_coop import work_fact
    from . import work_dispatch, project_execution_read as reader
    from . import pipeline_acceptance, pipeline_runtime
    from . import terminal_provenance
    try:
        registered = work_dispatch.read_registered_work(None, state, work_ref)
        spec = registered['work_spec']
        policy = reader.validated(
            registered['pipeline_policy_ref'],
            pipeline_acceptance.validate_policy, 'pipeline_policy_invalid')
        if (spec['execution_kind'] != 'review_control'
                or spec['project_id'] != policy['project_id']
                or {child['work_ref'] for child in spec['review_children']}
                != set(policy['review_work_refs'])):
            return False
        selected = pipeline_acceptance.select_current_adoption(state, policy)
        if selected['status'] != 'active' or selected['acceptance'] is None:
            return False
        terminal = pipeline_runtime._author_terminal(state, policy)
        document = work_fact._signed_document(terminal)
        author = work_dispatch.read_registered_work(
            None, state, policy['author_work_ref'])['work_spec']
        acceptance = selected['acceptance']['document']['observation']
        return (document is not None
                and acceptance['delivery_record_digest']
                == terminal['record_digest']
                and document.get('authority_scope') == 'pipeline_execution'
                and document.get('work_ref') == policy['author_work_ref']
                and terminal_provenance.is_digest(
                    document.get('subject_sha256'))
                and document.get('input_digest')
                == document.get('observed_input_digest')
                and terminal_provenance.is_digest(document.get('input_digest'))
                and author['candidate_ref'] == spec['candidate_ref']
                and author['input_bundle_ref'] == spec['input_bundle_ref'])
    except (ValueError, TypeError, KeyError, OSError, RuntimeError):
        return False


def _partial_review_qualified_end(state, work_ref, partial):
    """Partial: accepted parent plus newly consumed qualified selections."""
    if partial.get('invalid') or not _accepted_parent(state, work_ref):
        return False
    from . import project_prestart_evidence as evidence, work_dispatch
    from .authority_guard import ConfigError
    authorize, _consume = partial['authorize'], partial['consume']
    try:
        proof = work_dispatch._read_json(authorize[1]['evidence_ref'])
    except (ValueError, TypeError, ConfigError):
        return False
    if (not isinstance(proof, dict)
            or proof.get('proof_kind') != evidence.PARTIAL_PROOF_KIND):
        return False
    selections = proof.get('selections')
    successor = proof.get('successor')
    supervision = proof.get('supervision_plan')
    if (not isinstance(selections, list) or not isinstance(successor, dict)
            or not isinstance(supervision, dict)):
        return False
    for selection in selections:
        mode = selection.get('mode')
        try:
            if mode == 'reuse':
                claim_id = selection.get('claim_id')
                epoch = selection.get('epoch')
            elif mode == 'successor':
                claim_id, epoch = _claim_by_attempt(
                    state, selection.get('work_ref'),
                    successor.get('attempt_id'))
                if (epoch == selection.get('epoch')
                        or claim_id == selection.get('claim_id')):
                    return False
            elif mode == 'fresh':
                claim_id, epoch = _claim_by_attempt(
                    state, selection.get('work_ref'),
                    supervision.get('attempt_id'))
            else:
                return False
        except (ConfigError, ValueError, TypeError, KeyError):
            return False
        if claim_id is None or not _child_qualified(
                state, selection.get('work_ref'), claim_id, epoch):
            return False
    return True


def reconcile_facts(state):
    """One retirement rule for transactions and legacy snapshots alike."""
    from agent_coop import work_fact
    from .dispatch_block import writer_verdict
    writer_unbound = writer_verdict(state) == 'unbound'
    history = [dict(item) for item in state.get('history_index') or []]
    exited = {item['work_ref']: item for item in history
              if item.get('disposition') in work_fact.EXIT_DISPOSITIONS
              and item.get('semantic_key') in ('succession', 'step', 'work')}
    for step in state.get('steps') or []:
        if step['status'] != 'done':
            continue
        raw = facts_from_steps([step])[0]
        if not any(work_fact._identity(item) == work_fact._identity(raw)
                   for item in history):
            history.append(work_fact._history_stub(
                raw, step.get('terminal_revision')))
        exited.setdefault(raw['work_ref'], next(
            item for item in history
            if work_fact._identity(item) == work_fact._identity(raw)))
    child_terminals = _review_child_terminals(state, exited)
    known = {row['document']['work_ref']
             for row in (state.get('data') or {}).get('lifecycle_receipts', [])
             if row['document']['axis'] == 'process'
             and row['document']['observation'].get('exit_code') is not None}
    running = {f'step:{item["name"]}' for item in state.get('steps') or []
               if item['status'] == 'running'}
    owned = {item['work_ref'] for item in state.get('work_facts') or []
             if item.get('owner') not in (None, '', 'unknown')
             and item['disposition'] == 'active'
             and item['semantic_key'] not in ('heartbeat', 'suggestion')}
    retained = []
    for fact in state.get('work_facts') or []:
        terminal = child_terminals.get(
            work_fact._identity(fact), exited.get(fact['work_ref']))
        safe = writer_unbound and fact['work_ref'] not in running
        safe = (safe and not (fact.get('finding_id')
                              and fact.get('closed') is not True)
                and not (fact.get('constraint_id')
                         and fact.get('constraint_applicable') is not False))
        if terminal and terminal['disposition'] == 'superseded':
            successor = terminal.get('superseded_by')
            safe = safe and successor in owned and successor != fact['work_ref']
        if fact['semantic_key'] == 'process':
            recorded = (fact['work_ref'] in known
                        and fact.get('freshness') == 'recorded')
            not_started = (fact.get('freshness') == 'unknown'
                           and _step_done(state, fact['work_ref'])
                           and recovery_not_started(state, fact['work_ref']))
            qualified = (fact.get('freshness') == 'unknown'
                         and _step_done(state, fact['work_ref'])
                         and _recovery_qualified_end(state, fact['work_ref']))
            safe = safe and (recorded or not_started or qualified)
        if fact['semantic_key'] == 'work-item':
            from .work_item import exit_ready
            if not exit_ready(state, fact, terminal):
                retained.append(fact)
                continue
        if terminal and safe and fact['disposition'] == 'active':
            raw = dict(fact, disposition=terminal['disposition'])
            raw['superseded_by'] = terminal.get('superseded_by')
            if not any(work_fact._identity(item) == work_fact._identity(raw)
                       for item in history):
                history.append(work_fact._history_stub(
                    raw, terminal.get('terminal_revision')))
        else:
            retained.append(fact)
    _reopen_work_items(state, history, exited, retained)
    if history or 'history_index' in state:
        state['history_index'] = history
    if retained or 'work_facts' in state:
        state['work_facts'] = retained
