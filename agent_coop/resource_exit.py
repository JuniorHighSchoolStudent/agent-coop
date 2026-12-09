"""受管资源退出的分配、终态连接与同 revision 投影。"""
import json

from . import resource_empty_dir as owned
from .resource_exit_scope import terminal_links as _terminal_links, work_resource_status
import re

from .resource_policy import authorize, policy, read_ref, selected_policy
from .store import canonical_digest
from .work_fact import apply_fact

TERMINAL_AXIS = 'work_terminal'
TERMINAL_REQUEST = 'resource-exit-terminal-request/1'
OUTCOMES = frozenset(('accepted', 'superseded', 'withdrawn', 'cancelled'))
ALLOCATION = 'exit_allocation_ref'
COPY_MODE = 'resource_copy_terminal'


def validate_options(policy_value):
    options = policy_value['managed_exit']
    fields = {'schema', 'authority_ref', 'work_refs', 'cold_actors', 'max_actions'}
    if (not isinstance(options, dict) or set(options) not in (fields, fields | {'mode'})
            or ('mode' in options and options['mode'] != COPY_MODE)
            or options['schema'] != 'resource-managed-exit/1'
            or type(options['max_actions']) is not int or options['max_actions'] <= 0):
        raise ValueError('resource managed exit option invalid')
    works = options['work_refs']
    if (not isinstance(works, dict) or not works or len(works) > policy_value['max_observed_worktrees']
            or any(not isinstance(item, str) or not item or len(item) > 128
                   or '\n' in item or '\r' in item
                   for pair in works.items() for item in pair)):
        raise ValueError('resource managed exit exact work scope required')
    if not read_ref(options['authority_ref']):
        raise ValueError('resource managed exit authority missing')
    actors = options['cold_actors']
    if (not isinstance(actors, dict) or set(actors) != set(policy_value['review_roles']['post'])
            or any(not isinstance(actor, str) or not actor or len(actor) > 128
                   or actor == policy_value['author_id'] for actor in actors.values())
            or len(set(actors.values())) != len(actors)):
        raise ValueError('resource managed exit exact independent COLD actors required')


def bind_allocation(state, p, row, ref, proof, origin, *, observation_digest=None):
    options = p.get('managed_exit', {})
    managed = options.get('work_refs', {})
    copy_mode = options.get('mode') == COPY_MODE
    if row.get('copy_terminal') or (row.get('exit_mode') == COPY_MODE and not copy_mode):
        raise ValueError('resource accepted copy allocation cannot be rebound')
    if row['work_ref'] not in managed:
        if ref is not None:
            raise ValueError('resource allocation outside managed exit scope')
        return
    document = json.loads(read_ref(ref))
    expected = {key: row[key] for key in ('resource_id', 'work_ref', 'owner', 'participants', 'policy_digest')}
    expected.update(schema='resource-exit-allocation/1', path=row['identity']['path'], origin=origin,
                    object_digest=None if origin == 'create' else row['object_digest'])
    if observation_digest is not None:
        expected['observation_digest'] = observation_digest
    if (not isinstance(document, dict) or set(document) != set(expected) | {'basis_ref', 'claim_id', 'attempt_id'}
            or any(document[key] != item for key, item in expected.items())
            or managed[row['work_ref']] != row['owner']
            or proof.get('allocation_digest') != canonical_digest(document)):
        raise ValueError('resource managed allocation identity/authority unproven')
    _check_attempt(state, document, proof)
    if copy_mode:
        if document['claim_id'] is not None or document['attempt_id'] is not None:
            raise ValueError('resource copy allocation cannot bind a stage claim or attempt')
        row['exit_mode'] = COPY_MODE
    if not read_ref(document['basis_ref']):
        raise ValueError('resource managed allocation original missing')
    row[ALLOCATION] = ref


def _check_attempt(state, document, proof):
    from .reconciliation import _registry
    for key in ('claim_id', 'attempt_id'):
        value = document[key]
        if value is not None and (not isinstance(value, str) or not value or len(value) > 128
                                  or proof.get(key) != value):
            raise ValueError('resource managed allocation exact claim/attempt proof missing')
    claim_id = document['claim_id']
    if claim_id is not None:
        loaded = _registry(state)
        if loaded is None or not any(row['claim_id'] == claim_id and row['work_ref'] == document['work_ref']
                                     for row in loaded[0]):
            raise ValueError('resource managed allocation claim is not bound to work')


def authorize_terminal(state, document, callback):
    from .dispatch_block import writer_verdict
    from .resource_evolution import guard_optional
    observation = document['observation']
    pin = observation['policy_digest']
    work = document['work_ref']
    scope = state['config'].get('authority_scope')
    if scope != 'stage_store' and 'authority_scope' in state['config']:
        raise ValueError('resource work terminal requires active managed scope')
    if state['data'].get('resource_reclaims', {}).get('active_policy_digest') != pin:
        raise ValueError('resource work terminal requires active managed scope')
    guard_optional(state, pin)
    p = selected_policy(state, pin)
    options = p.get('managed_exit', {})
    if options.get('mode') == COPY_MODE or options.get('work_refs', {}).get(work) != observation['owner']:
        raise ValueError('resource work terminal outside approved work scope')
    if scope != 'stage_store':
        _require_resource_only_scope(state, p, observation, pin, work)
    original = _terminal_original(document)
    subject = {'document': document, 'authority_ref': options['authority_ref'], 'revision': state['revision']}
    proof = authorize(state, callback, TERMINAL_AXIS, subject, selected=p)
    if (proof['actor_id'] != document['source'] or proof.get('scope_complete') is not True
            or proof.get('work_terminal_digest') != canonical_digest(original)
            or (observation['disposition'] == 'accepted' and proof['actor_id'] == p['author_id'])):
        raise ValueError('resource work terminal actor not authorized')
    if observation['disposition'] == 'cancelled' and (
            proof.get('stop_confirmed') is not True or writer_verdict(state) != 'unbound'):
        raise ValueError('resource cancellation stop or never-started proof missing')


def _require_resource_only_scope(state, p, observation, pin, work):
    """缺 authority_scope 键的 resource-only 前置：本代 owned 收据、清单与行精确闭合。"""
    from .resource_reclaim import registry
    from .work_item import _receipt
    declared = (p.get('work_resources') or {}).get(work)
    receipt = _receipt(state, work)
    if (p.get('schema') != 'resource-reclaim-policy/4'
            or not isinstance(p.get('owned_empty_dirs'), dict)
            or not isinstance(declared, list) or receipt is None):
        raise ValueError('resource work terminal outside approved work scope')
    obs = receipt['observation']
    if (obs['owner'] != observation['owner'] or obs['policy_digest'] != pin
            or list(obs['work_resources']) != declared):
        raise ValueError('resource work terminal outside approved work scope')
    status = work_resource_status(state, work, observation['owner'], pin)
    if not isinstance(status, dict) or status.get('scope_complete') is not True:
        raise ValueError('resource work terminal outside approved work scope')
    rows = registry(state)['rows']
    if any(rows[rid].get('kind') != 'owned_empty_dir' or rows[rid].get('work_ref') != work
           or rows[rid].get('owner') != observation['owner']
           or rows[rid].get('policy_digest') != pin for rid in status['resource_ids']):
        raise ValueError('resource work terminal outside approved work scope')


def _terminal_original(document):
    observation = document['observation']
    kind, actor = observation['disposition'], document['source']
    original = json.loads(read_ref(observation['terminal_ref']))
    expected = {'schema': 'resource-exit-terminal/1', 'work_ref': document['work_ref'],
                'disposition': kind, 'actor_id': actor, 'successor': observation['successor']}
    keys = set(expected) | {'evidence_ref'}
    if kind == 'accepted':
        keys.update(('candidate_head', 'author_id'))
    elif kind == 'withdrawn':
        keys.add('initiator_id')
    if (not isinstance(original, dict) or set(original) != keys
            or any(original[key] != item for key, item in expected.items())
            or not read_ref(original['evidence_ref'])):
        raise ValueError('resource exact work terminal original required')
    if kind == 'accepted':
        head, author = original['candidate_head'], original['author_id']
        if (not isinstance(head, str) or not re.fullmatch(r'[a-f0-9]{40}|[a-f0-9]{64}', head)
                or not isinstance(author, str) or not author or actor == author):
            raise ValueError('resource work acceptance requires exact candidate and nonauthor')
    elif kind == 'withdrawn' and original['initiator_id'] != actor:
        raise ValueError('resource work withdrawal requires original initiator')
    return original


def terminal_fact(document):
    obs = document['observation']
    disposition = obs['disposition']
    fact = {'work_ref': document['work_ref'], 'semantic_key': 'work',
            'disposition': 'completed' if disposition == 'accepted' else disposition,
            'owner': obs['owner'], 'evidence_refs': [obs['terminal_ref']],
            'accepted_by': document['source'], 'freshness': 'recorded'}
    if obs['successor'] is not None:
        fact['superseded_by'] = obs['successor']
    return fact


def terminal_reference(state, row):
    if row.get('kind') == 'branch':
        terminal = row.get('branch_terminal')
        if terminal is None:
            raise ValueError('resource exact branch terminal missing')
        return terminal
    if ALLOCATION not in row:
        return None
    if row.get('exit_mode') == COPY_MODE:
        copy_terminal = row.get('copy_terminal')
        if copy_terminal is None:
            raise ValueError('resource exact copy terminal missing')
        if canonical_digest(json.loads(read_ref(copy_terminal['ref']))) != copy_terminal['digest']:
            raise ValueError('resource copy terminal generation drift')
        return copy_terminal
    terminal = row.get('work_terminal')
    if terminal is not None:
        return terminal
    for record in state['data'].get('lifecycle_receipts', ()):
        doc = record['document']
        obs = doc['observation']
        if (doc['axis'] == TERMINAL_AXIS and doc['work_ref'] == row['work_ref']
                and obs['policy_digest'] == row['policy_digest']):
            return {'record_digest': record['record_digest'], 'ref': obs['terminal_ref'],
                    'disposition': obs['disposition'], 'successor': obs['successor']}
    raise ValueError('resource exact work terminal missing')


def _project_row(state, rid, row):
    accepted = row['accepted']
    fact = {'work_ref': 'resource:' + rid, 'semantic_key': 'acceptance',
            'disposition': 'completed' if accepted else 'open_obligation',
            'owner': row['owner'], 'finding_id': 'resource:' + rid + ':acceptance',
            'closed': accepted, 'next_action': row['reason'],
            'recheck_condition': row['recheck_condition']}
    if ALLOCATION in row:
        fact['parent_work_ref'] = row['work_ref']
        fact['evidence_refs'] = [row[ALLOCATION]]
        terminal = row.get('copy_terminal') or row.get('work_terminal') or row.get('branch_terminal')
        if terminal is not None:
            fact['evidence_refs'].append(terminal['ref'])
        if not accepted:
            action, phase, _ = next_action(state, row)
            fact['next_action'] = f'{phase}: {action or "blocked"}'
    if accepted:
        fact['accepted_by'] = row['accepted_by']
    apply_fact(state, fact, terminal_revision=state['revision'])


def _pending_exit(row):
    if row.get('kind') == 'branch':
        return not row['accepted'] and ALLOCATION in row
    return not row['accepted'] and bool(row.get('copy_terminal') or row.get('work_terminal'))


def _pending_actions(state):
    from .resource_reclaim import registry
    if state['phase'] == 'reconciliation_required':
        return
    failed = state['phase'] == 'blocked'
    if failed and not any(step['status'] == 'failed' for step in state['steps']):
        return
    for rid, row in registry(state)['rows'].items():
        if failed:
            if owned.failed_cleanup_eligible(state, row):
                yield rid, row
        elif _pending_exit(row) or owned.pending(row):
            yield rid, row


def should_advance(state):
    return state['phase'] == 'closing' or next(_pending_actions(state), None) is not None


def project(state):
    from .resource_reclaim import _inventory, registry
    from .resource_observation import _project_inventory, project as observed_project
    p = policy(state)
    if p is None:
        return
    if 'resource_reclaims' not in state['data']:
        state['data']['resource_reclaims'] = {'rows': {}, 'requests': {}, 'inventory': _inventory(state, {})}
    value = registry(state)
    rows = value['rows']
    unbound = _terminal_links(state, rows)
    _project_inventory(state, p, value)
    for rid, row in rows.items():
        _project_row(state, rid, row)
    if state['phase'] not in ('blocked', 'reconciliation_required', 'running'):
        if unbound or any(_pending_exit(row) for row in rows.values()):
            state['phase'] = 'closing'
        elif rows and all(step['status'] == 'done' for step in state['steps']):
            state['phase'] = 'closing' if any(not row['accepted'] for row in rows.values()) else 'complete'
        elif state['phase'] == 'closing' and any(step['status'] == 'pending' for step in state['steps']):
            state['phase'] = 'paused' if state['paused'] else 'ready'
    observed_project(state)


def _review_or(state, row, phase, action, next_phase):
    from .resource_review import missing_current_roles
    try:
        roles = missing_current_roles(state, row, phase)
    except (OSError, ValueError) as exc:
        reason = 'opinion_blocking' if str(exc) == 'resource unclosed independent CHANGES' else 'review_evidence_unverifiable'
        return None, reason, []
    if roles:
        return 'review', phase, roles
    return action, next_phase, []


def reconciliation_requires_pre(row):
    from . import resource_git as native
    if not native.execution_evidence(row).is_file():
        return True
    branch = row['delete_branch'] and row['identity']['branch'] != 'HEAD'
    return branch and not native.branch_evidence(row).is_file()


def verify_original_tree(row, ref):
    from . import resource_git as native
    from .paths import canonical_absolute
    if canonical_absolute(ref['path']) != canonical_absolute(native.execution_evidence(row)):
        raise ValueError('resource managed reconciliation requires exact original native path')


def require_native_budget(store, state):
    from .resource_runtime_budget import _active as active_budget
    if active_budget(state) is not None:
        from .resource_runtime_budget import guard_native_effect
        guard_native_effect(store, state)


def reconcile_branch(store, state, p, row, *, managed):
    from . import resource_git as native, resource_review as review
    from .resource_policy import renewal_window
    if not reconciliation_requires_pre(row):
        return native.finish_branch(p, row, existing_only=True)
    require_native_budget(store, state)
    if managed:
        renewal_window(state, row)
        review.gate(state, row, 'pre')
    return native.finish_branch(p, row)


def authorize_dispatch(state, ref, controller):
    """旧 public 入口兼容；唯一实现迁至 resource_exit_dispatch。"""
    from .resource_exit_dispatch import authorize_dispatch as _authorize
    return _authorize(state, ref, controller)


def next_action(state, row):
    from .dispatch_block import writer_verdict
    if row.get('kind') == 'branch':
        return _branch_next_action(state, row)
    if row.get('kind') == 'owned_empty_dir':
        return owned.next_action(state, row)
    if not (row.get('copy_terminal') or row.get('work_terminal')):
        return None, 'copy_terminal_pending' if row.get('exit_mode') == COPY_MODE else 'work_terminal_pending', []
    if state['paused']:
        return None, 'project_paused', []
    if writer_verdict(state) != 'unbound':
        return None, 'unknown_writer', []
    if row['reason'].startswith('unclosed independent CHANGES'):
        return None, 'opinion_blocking', []
    status = row['state']
    if status == 'reclaimed':
        return _review_or(state, row, 'post', 'accept', 'owner')
    if status == 'removing' or (status == 'held' and row.get('cleanup_id')):
        if not reconciliation_requires_pre(row):
            return 'reconcile', 'original_native_result', []
        return _review_or(state, row, 'pre', 'reconcile', 'original_native_reconciliation')
    if 'retirement_basis' not in row:
        return 'qualify_retirement', 'reader_handoff', []
    if 'release' not in row or status == 'held':
        return 'release', 'participant_release', []
    if status == 'ready':
        return _review_or(state, row, 'pre', 'archive', 'archive')
    if status == 'archived':
        action, phase = ('apply', 'native') if 'cleanup_id' in row else ('prepare_remove', 'archive_adoption')
        return _review_or(state, row, 'pre', action, phase)
    return None, 'resource_identity_pending', []


def _branch_next_action(state, row):
    from .dispatch_block import writer_verdict
    if state['paused']:
        return None, 'project_paused', []
    if writer_verdict(state) != 'unbound':
        return None, 'unknown_writer', []
    if row['reason'].startswith('unclosed independent CHANGES'):
        return None, 'opinion_blocking', []
    status = row['state']
    if status == 'reclaimed':
        return _review_or(state, row, 'post', 'accept', 'owner')
    if status == 'removing' or (status == 'held' and row.get('cleanup_id')):
        return 'reconcile', 'original_native_result', []
    if 'branch_terminal' not in row:
        return 'qualify_retirement', 'branch_terminal_evidence', []
    if 'release' not in row or status == 'held':
        return 'release', 'participant_release', []
    if status == 'ready':
        return _review_or(state, row, 'pre', 'archive', 'archive')
    if status == 'archived':
        if 'cleanup_id' in row:
            return _review_or(state, row, 'pre', 'apply', 'native')
        return 'prepare_remove', 'archive_adoption', []
    return None, 'resource_identity_pending', []


def _proposal(state, row, controller, p, action, phase, roles):
    if row.get('kind') == 'owned_empty_dir':
        return owned.proposal(state, row, controller, p, action, phase, roles)
    if row.get('kind') == 'branch':
        return _branch_proposal(state, row, controller, p, action, phase, roles)
    subject = {key: row[key] for key in ('resource_id', 'work_ref', 'object_digest', 'policy_digest', 'epoch')}
    subject.update(revision=state['revision'], phase=phase, action=action,
                   source_digest=canonical_digest(p['source_refs']),
                   authority_ref=p['managed_exit']['authority_ref'],
                   missing_roles=roles)
    copy_mode = row.get('exit_mode') == COPY_MODE
    if copy_mode:
        subject.update(mode=COPY_MODE, terminal_digest=terminal_reference(state, row)['digest'])
    proof = authorize(state, controller, 'resource_exit_next', subject, selected=p)
    proposal = proof.get('proposal')
    dispatch = proof.get('dispatch_ref')
    if dispatch is not None:
        if copy_mode:
            raise ValueError('resource copy exit forbids stage dispatch')
        if proposal is not None:
            raise ValueError('resource closing must choose a single next action')
        return None, dispatch
    if proposal is None:
        return None, None
    if (not isinstance(proposal, dict) or set(proposal) != {'action', 'payload'}
            or proposal['action'] != action or not isinstance(proposal['payload'], dict)):
        raise ValueError('resource closing proposal differs from next action')
    payload = proposal['payload']
    if action == 'review':
        receipt = json.loads(read_ref(payload.get('evidence')))
        if receipt.get('phase') != phase or receipt.get('role') not in subject['missing_roles']:
            raise ValueError('resource closing review differs from required slot')
    identity = {key: value for key, value in subject.items() if key != 'revision'}
    request = {'schema': 'resource-intent/1', 'action': action, 'resource_id': row['resource_id'],
               'idempotency_key': 'managed-exit:' + canonical_digest({'subject': identity, 'payload': payload}),
               'payload': payload}
    return request, None


def _branch_proposal(state, row, controller, p, action, phase, roles):
    terminal = row.get('branch_terminal')
    subject = {key: row[key] for key in ('resource_id', 'work_ref', 'object_digest', 'policy_digest', 'epoch')}
    subject.update(revision=state['revision'], phase=phase, action=action, mode='branch_terminal',
                   terminal_digest=terminal['digest'] if terminal else None,
                   ref=row['identity']['branch'], head=row['identity']['head'],
                   source_digest=canonical_digest(p['source_refs']),
                   authority_ref=p['branch_exit']['authority_ref'], missing_roles=roles)
    proof = authorize(state, controller, 'resource_exit_next', subject, selected=p)
    if proof.get('dispatch_ref') is not None:
        raise ValueError('resource branch exit forbids stage dispatch')
    proposal = proof.get('proposal')
    if proposal is None:
        return None, None
    if (not isinstance(proposal, dict) or set(proposal) != {'action', 'payload'}
            or proposal['action'] != action or not isinstance(proposal['payload'], dict)):
        raise ValueError('resource closing proposal differs from next action')
    payload = proposal['payload']
    if action == 'review':
        receipt = json.loads(read_ref(payload.get('evidence')))
        if receipt.get('phase') != phase or receipt.get('role') not in subject['missing_roles']:
            raise ValueError('resource closing review differs from required slot')
    identity = {key: value for key, value in subject.items() if key != 'revision'}
    request = {'schema': 'resource-intent/1', 'action': action, 'resource_id': row['resource_id'],
               'idempotency_key': 'managed-exit:' + canonical_digest({'subject': identity, 'payload': payload}),
               'payload': payload}
    return request, None


def advance(store, state, controller, steps):
    from .resource_exit_dispatch import _launch_dispatch
    from .publication import publication_of
    if controller is None or publication_of(store.root, state['revision']) != 'ok':
        return False
    for rid, row in sorted(_pending_actions(state)):
        action, phase, roles = next_action(state, row)
        if action is None:
            continue
        p = selected_policy(state, row['policy_digest'])
        if row.get('kind') == 'branch':
            max_actions = p['branch_exit']['max_actions']
        elif row.get('kind') == 'owned_empty_dir':
            max_actions = p['max_active']
        else:
            max_actions = p['managed_exit']['max_actions']
        if steps >= max_actions:
            continue
        request, dispatch = _proposal(state, row, controller, p, action, phase, roles)
        if dispatch is not None and _launch_dispatch(store, state, controller, rid, dispatch):
            return True
        if request is not None:
            if rid != request['resource_id']:
                raise ValueError('resource closing registry identity conflict')
            store.apply_resource_intent(request, controller, expected_revision=state['revision'])
            return store.read()['revision'] != state['revision']
    return False
