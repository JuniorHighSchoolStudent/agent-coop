"""Fact derivation: collect facts from steps and approved attempts.

Pure helpers; writes still go through work_fact.apply_fact or ledgers.
"""
import copy


def _descriptor(value):
    """Validate a closed work-item-descriptor/1 object."""
    from agent_coop import work_fact
    keys = work_fact._DESCRIPTOR_KEYS
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError(
            'descriptor must be a closed work-item-descriptor/1 object')
    if value['schema'] != work_fact.DESCRIPTOR_SCHEMA:
        raise ValueError('unsupported descriptor schema')
    candidate = value['candidate_ref']
    if not isinstance(candidate, dict) or set(candidate) != {'path', 'sha256'}:
        raise ValueError('descriptor.candidate_ref requires path and sha256')
    candidate_ref = work_fact._refs([candidate])[0]
    depends = value['depends_on']
    if (not isinstance(depends, list) or len(depends) > 20
            or any(not isinstance(item, str) or not item
                   or len(item) > work_fact.MAX_PROMPT_TEXT
                   for item in depends)):
        raise ValueError('descriptor depends_on exceeds bounded view')
    for field in ('next_action', 'status'):
        work_fact._short(value[field], f'descriptor.{field}')
        if not isinstance(value[field], str) or not value[field]:
            raise ValueError(f'descriptor.{field} must be a non-empty string')
    work_fact._short(value['requirement'], 'descriptor.requirement')
    if not isinstance(value['requirement'], str):
        raise ValueError('descriptor.requirement must be a string')
    return {
        'schema': value['schema'],
        'candidate_ref': candidate_ref,
        'depends_on': list(depends),
        'next_action': value['next_action'],
        'status': value['status'],
        'requirement': value['requirement'],
    }


def facts_from_steps(steps):
    from agent_coop import work_fact
    facts = []
    for step in steps or []:
        name = step['name']
        status = step['status']
        raw = {
            'work_ref': f'step:{name}',
            'semantic_key': 'step',
            'owner': 'unknown',
        }
        if status == 'failed':
            raw.update(disposition='open_obligation', closed=False,
                       finding_id=f'step:{name}:failed')
        elif status in ('superseded', 'withdrawn'):
            raw['disposition'] = status
            raw['evidence_refs'] = step.get('exit_evidence_refs', [])
            if status == 'superseded':
                raw['superseded_by'] = step['successor_work_refs'][0]
        elif status == 'done':
            raw['disposition'] = 'completed'
        else:
            raw['disposition'] = 'active'
        facts.append(work_fact.normalize_fact(raw))
    return facts


def _reopen_work_items(state, history, exited, retained):
    """Late block/drift: re-enter exited items, keep descriptor fidelity."""
    from agent_coop import work_fact
    from .work_item import SEMANTIC_KEY, exit_ready
    present = {work_fact._identity(fact) for fact in retained}
    for item in history:
        if item.get('semantic_key') != SEMANTIC_KEY:
            continue
        identity = work_fact._identity(item)
        if identity in present:
            continue
        fact = {'work_ref': item['work_ref'], 'semantic_key': SEMANTIC_KEY,
                'disposition': 'active', 'owner': item.get('owner'),
                'evidence_refs': list(item.get('evidence_refs') or []),
                'freshness': item.get('freshness') or 'recorded'}
        if item.get('descriptor') is not None:
            fact['descriptor'] = item['descriptor']
        terminal = exited.get(item['work_ref'])
        if terminal is None:
            terminal = {'disposition': item.get('disposition')}
        if not exit_ready(state, fact, terminal):
            retained.append(fact)
            present.add(identity)


def _permit_attempt(state, permit_row):
    from agent_coop import project_execution_read as reader
    observation = reader.document(permit_row)['observation']
    reserve = reader.execution_op(
        state, observation['reservation_record_digest'], 'reserve')
    return reader.document(reserve)['observation'].get('attempt_id')


def _claim_by_attempt(state, work_ref, attempt):
    """Pin permit-to-claim by work_ref and approved attempt; old attempts miss."""
    from agent_coop import project_execution_read as reader
    matches = []
    for row in reader.project_rows(state, 'permit'):
        if reader.document(row).get('work_ref') != work_ref:
            continue
        if _permit_attempt(state, row) != attempt:
            continue
        observation = reader.document(row)['observation']
        matches.append((observation.get('claim_id'), observation.get('epoch')))
    return matches[0] if len(matches) == 1 else (None, None)


def _selected_child_facts(state, selection, plan):
    """Only signed own terminal/opinion rows for the approved permit retire."""
    from . import project_execution_read as reader
    from . import pipeline_acceptance as acceptance
    work_ref, attempt = selection['work_ref'], plan['attempt_id']
    permits = [row for row in reader.project_rows(state, 'permit')
               if reader.document(row).get('work_ref') == work_ref
               and _permit_attempt(state, row) == attempt]
    if len(permits) != 1:
        return None
    permit = permits[0]['record_digest']
    context = reader.permit_context(None, state, permit, True)
    session = context['launch_manifest']['session_id']
    if plan.get('session_id', session) != session:
        return None
    opinions = [row for row in (state.get('data') or {}).get('typed_opinions') or []
                if isinstance(row, dict) and row.get('work_ref') == work_ref
                and row.get('attempt_id') == attempt
                and row.get('session_id') == session]
    if len(opinions) != 1 or not acceptance._row_digest_ok(opinions[0]):
        return None
    opinion = opinions[0]
    own, code = acceptance._managed_terminal(state, opinion)
    if code is not None:
        return None
    terminal, document = own
    stop = reader.signed_envelope(reader.by_digest(
        state, document['execution_receipt_digest']))
    stopped = reader.document(stop)
    observation = stopped['observation']
    if (stopped.get('axis') != 'project_execution'
            or stopped.get('work_ref') != work_ref
            or observation.get('operation') not in ('stop', 'reconcile')
            or observation.get('permit_record_digest') != permit
            or observation.get('claim_id') != context['claim_id']
            or observation.get('epoch') != context['epoch']
            or observation.get('attempt_id') != attempt):
        return None
    if selection['mode'] == 'reuse' and (
            terminal['record_digest'] != selection['terminal_record_digest']
            or opinion['record_digest'] != selection['opinion_record_digest']
            or permit != selection['permit_record_digest']):
        return None
    opinion_id = 'opinion:%s:%s' % (session, attempt)
    if opinion.get('opinion_id') != opinion_id:
        return None
    return {(work_ref, 'terminal:' + attempt),
            (work_ref, 'opinion:' + opinion_id)}


def _review_child_terminals(state, exited):
    """Map only approved attempt-specific facts, never all child facts."""
    from agent_coop import work_fact
    from . import work_dispatch
    from .work_fact_reconcile import (
        _partial_pairs, _partial_review_qualified_end, _step_done)
    markers = {}
    for work_ref, terminal in exited.items():
        if (terminal['disposition'] != 'completed'
                or not _step_done(state, work_ref)):
            continue
        partial = _partial_pairs(state, work_ref)
        if partial is None or not _partial_review_qualified_end(
                state, work_ref, partial):
            continue
        try:
            proof = work_dispatch._read_json(
                partial['authorize'][1]['evidence_ref'])
            identities = set()
            for selection in proof['selections']:
                plan = (proof['successor'] if selection['mode'] == 'successor'
                        else proof['supervision_plan']
                        if selection['mode'] == 'fresh' else selection)
                own = _selected_child_facts(state, selection, plan)
                if own is None:
                    break
                identities.update(own)
            else:
                markers.update({identity: terminal for identity in identities})
        except (ValueError, TypeError, KeyError, OSError, RuntimeError):
            continue
    return markers


def _recovery_qualified_end(state, work_ref):
    """Pure read: approved recovery chain plus signed stop and release."""
    from agent_coop import work_fact
    from .work_fact_reconcile import (
        _partial_pairs, _partial_review_qualified_end)
    partial = _partial_pairs(state, work_ref)
    if partial is not None:
        return _partial_review_qualified_end(state, work_ref, partial)
    authority = consume = stop = release = None
    for row in (state.get('data') or {}).get('lifecycle_receipts') or []:
        document = work_fact._signed_document(row)
        if (document is None
                or document.get('axis') != 'project_execution'):
            continue
        if document.get('work_ref') != work_ref:
            continue
        observation = document.get('observation')
        if not isinstance(observation, dict):
            continue
        operation = observation.get('operation')
        if operation == work_fact.RECOVERY_OPERATION:
            if observation.get('action') == 'authorize':
                authority = (row, observation)
            elif observation.get('action') == 'consume':
                consume = (row, observation)
        elif operation in ('stop', 'reconcile'):
            stop = (row, observation)
        elif operation == 'release':
            release = (row, observation)
    if None in (authority, consume, stop, release):
        return work_fact._review_control_qualified_end(
            state, work_ref, authority, consume)
    if (consume[1].get('previous_recovery_digest')
            != authority[0].get('record_digest')):
        return False
    claim_id = authority[1].get('claim_id')
    epoch = authority[1].get('epoch')
    attempt = authority[1].get('attempt_id')
    permit = authority[1].get('permit_record_digest')
    start = authority[1].get('start_record_digest')
    if (stop[1].get('claim_id') != claim_id or stop[1].get('epoch') != epoch
            or stop[1].get('attempt_id') != attempt
            or stop[1].get('permit_record_digest') != permit
            or stop[1].get('start_record_digest') != start):
        return False
    if (release[1].get('claim_id') != claim_id
            or release[1].get('epoch') != epoch
            or release[1].get('attempt_id') != attempt
            or release[1].get('permit_record_digest') != permit
            or release[1].get('execution_receipt_digest')
            != stop[0].get('record_digest')
            or release[1].get('reason') != 'original_process_stopped'):
        return False
    from .reconciliation import _registry, qualified_release_pair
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
    row = next((item for item in rows
                if item.get('claim_id') == claim_id), None)
    return (row is not None and row.get('spawn') is not None
            and row.get('stop') is not None
            and row['stop'].get('record_digest')
            == stop[1].get('stop_observation_digest'))


def collect_facts(state):
    from agent_coop import work_fact
    from .work_fact_reconcile import reconcile_facts
    state = copy.deepcopy(state)
    reconcile_facts(state)
    merged = {}
    repeats = 0
    incoming = facts_from_steps(state.get('steps'))
    incoming.extend(state.get('work_facts') or [])
    for fact in incoming:
        identity = work_fact._identity(fact)
        if (identity in merged
                and work_fact._comparable(merged[identity])
                == work_fact._comparable(fact)):
            repeats += 1
        merged[identity] = fact
    return list(merged.values()), repeats
