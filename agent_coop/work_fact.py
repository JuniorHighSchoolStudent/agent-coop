"""Work-fact contract and snapshot ledger.

Validate one work fact and write it under one identity into work_facts or
history_index. Pure module; writers stay in Store.publish/record_work_fact.
"""
import copy
import hashlib
import json

MAX_PROMPT_TEXT = 512
_HEX = frozenset('0123456789abcdef')
DESCRIPTOR_SCHEMA = 'work-item-descriptor/1'
_DESCRIPTOR_KEYS = frozenset((
    'schema', 'candidate_ref', 'depends_on', 'next_action', 'requirement',
    'status',
))
CURRENT_DISPOSITIONS = frozenset((
    'active', 'open_obligation', 'retained_constraint',
))
EXIT_DISPOSITIONS = frozenset((
    'completed', 'cancelled', 'withdrawn', 'superseded', 'merged',
))
TICKET_STATUSES = frozenset(('valid', 'invalid', 'consumed', 'unknown'))
RECOVERY_OPERATION = 'recover_prestart'
PARTIAL_RECOVERY_KIND = 'review_control_partial_stopped'
FACT_KEYS = frozenset((
    'work_ref', 'semantic_key', 'disposition', 'owner', 'finding_id',
    'closed', 'parent_work_ref', 'supersedes', 'superseded_by', 'ticket_id',
    'ticket_status', 'evidence_refs', 'constraint_id', 'constraint_applicable',
    'observed_at', 'next_action', 'next_due_at', 'recheck_condition',
    'obligations_accepted', 'accepted_by', 'freshness', 'descriptor',
))
_TEXT_FIELDS = (
    'finding_id', 'parent_work_ref', 'supersedes', 'superseded_by',
    'ticket_id', 'constraint_id', 'observed_at', 'next_action',
    'next_due_at', 'recheck_condition', 'accepted_by', 'freshness',
)


def projection_sha256(text):
    """UTF-8 digest of a projection file; config digests stay canonical."""
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def dumps(value):
    return json.dumps(
        value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def _short(value, field):
    if value is None:
        return
    if not isinstance(value, str):
        raise ValueError(f'{field} must be a string or null')
    if len(value) > MAX_PROMPT_TEXT or '\n' in value or '\r' in value:
        raise ValueError(f'{field} exceeds bounded view')


def _refs(value):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 20:
        raise ValueError('evidence_refs must be a list of at most 20')
    cleaned = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError('evidence ref must be an object')
        path = item.get('path')
        digest = item.get('sha256')
        _short(path, 'evidence.path')
        if not isinstance(path, str) or not path:
            raise ValueError('evidence path must be a non-empty string')
        if (not isinstance(digest, str) or len(digest) != 64
                or any(char not in _HEX for char in digest)):
            raise ValueError('evidence sha256 must be 64 hex chars')
        cleaned.append({'path': path, 'sha256': digest})
    return cleaned


def _text_fields(raw, fact):
    for field in _TEXT_FIELDS:
        if field not in raw:
            continue
        _short(raw[field], field)
        fact[field] = raw[field]


def _id_list(raw, field):
    value = raw.get(field)
    if value is None:
        return []
    if (not isinstance(value, list) or len(value) > 20
            or any(not isinstance(item, str) or len(item) > MAX_PROMPT_TEXT
                   for item in value)):
        raise ValueError(f'{field} exceeds bounded view')
    return list(value)


def _check_semantics(fact):
    disposition = fact['disposition']
    closed = fact.get('closed')
    if closed is not None and not isinstance(closed, bool):
        raise ValueError('closed must be bool or null')
    applicable = fact.get('constraint_applicable')
    if applicable is not None and not isinstance(applicable, bool):
        raise ValueError('constraint_applicable must be bool or null')
    if disposition == 'retained_constraint' and applicable is False:
        raise ValueError('inapplicable constraint cannot stay retained')
    finding_id = fact.get('finding_id')
    if finding_id and disposition == 'open_obligation' and closed is True:
        raise ValueError('open finding cannot be closed')
    if finding_id and disposition in EXIT_DISPOSITIONS and closed is not True:
        raise ValueError('finding exit requires closed')
    if closed is True and not fact.get('accepted_by'):
        raise ValueError('closed finding requires accepted_by')
    status = fact.get('ticket_status')
    if status is not None and status not in TICKET_STATUSES:
        raise ValueError('unsupported ticket_status')


def normalize_fact(raw):
    """Validate one fact; overlong text is rejected for evidence refs."""
    if not isinstance(raw, dict) or set(raw) - FACT_KEYS:
        raise ValueError('fact must be an object with supported fields')
    fact = {}
    for field in ('work_ref', 'semantic_key', 'disposition', 'owner'):
        value = raw.get(field)
        _short(value, field)
        if not isinstance(value, str) or not value:
            raise ValueError(f'{field} must be a non-empty string')
        fact[field] = value
    allowed = CURRENT_DISPOSITIONS | EXIT_DISPOSITIONS
    if fact['disposition'] not in allowed:
        raise ValueError('unsupported disposition')
    _text_fields(raw, fact)
    fact['closed'] = raw.get('closed')
    fact['constraint_applicable'] = raw.get('constraint_applicable')
    fact['ticket_status'] = raw.get('ticket_status')
    fact['evidence_refs'] = _refs(raw.get('evidence_refs'))
    fact['obligations_accepted'] = _id_list(raw, 'obligations_accepted')
    if 'descriptor' in raw:
        from .work_fact_derivation import _descriptor
        fact['descriptor'] = _descriptor(raw['descriptor'])
    _check_semantics(fact)
    return fact


def _identity(fact):
    return (fact['work_ref'], fact['semantic_key'])


def _comparable(fact):
    body = dict(fact)
    if fact.get('semantic_key') == 'heartbeat':
        body.pop('observed_at', None)
    return dumps(body)


def _find(items, identity):
    for item in items:
        if _identity(item) == identity:
            return item
    return None


def _history_stub(fact, revision):
    stub = {
        'work_ref': fact['work_ref'],
        'semantic_key': fact['semantic_key'],
        'disposition': fact['disposition'],
        'owner': fact['owner'],
        'finding_id': fact.get('finding_id'),
        'terminal_revision': revision,
        'terminal_basis': fact['disposition'],
        'supersedes': fact.get('supersedes'),
        'superseded_by': fact.get('superseded_by'),
        'ticket_id': fact.get('ticket_id'),
        'ticket_status': fact.get('ticket_status'),
        'evidence_refs': list(fact.get('evidence_refs') or []),
        'next_action': fact.get('next_action'),
        'next_due_at': fact.get('next_due_at'),
        'recheck_condition': fact.get('recheck_condition'),
    }
    if fact.get('descriptor') is not None:
        stub['descriptor'] = fact['descriptor']
    return stub


def _same_history(stub, fact):
    probe = _history_stub(fact, stub.get('terminal_revision'))
    return dumps(probe) == dumps(stub)


def apply_fact(state, raw, *, terminal_revision=None):
    """Write one fact; identical visible payload returns unchanged."""
    if terminal_revision is not None and (
            isinstance(terminal_revision, bool)
            or type(terminal_revision) is not int):
        raise ValueError('terminal_revision must be a non-bool integer')
    fact = normalize_fact(raw)
    identity = _identity(fact)
    facts = [dict(item) for item in state.get('work_facts') or []]
    history = [dict(item) for item in state.get('history_index') or []]
    current = _find(facts, identity)
    previous = _find(history, identity)
    if current is not None and _comparable(current) == _comparable(fact):
        return 'unchanged'
    if (current is None and previous is not None
            and _same_history(previous, fact)):
        return 'unchanged'
    facts = [item for item in facts if _identity(item) != identity]
    if fact['disposition'] in EXIT_DISPOSITIONS:
        history = [item for item in history if _identity(item) != identity]
        stub = _history_stub(
            fact, state['revision'] + 1 if terminal_revision is None
            else terminal_revision)
        if previous is not None:
            stub['terminal_revision'] = previous.get('terminal_revision')
            stub['terminal_basis'] = previous.get('terminal_basis')
        history.append(stub)
    else:
        facts.append(fact)
    state['work_facts'] = facts
    state['history_index'] = history
    return None


def _signed_document(row):
    """Pure read: recompute a signed LC envelope digest; bad rows give None."""
    from .store import canonical_digest
    if not isinstance(row, dict):
        return None
    body = {key: value for key, value in row.items()
            if key != 'record_digest'}
    try:
        if row.get('record_digest') != canonical_digest(body):
            return None
    except (TypeError, ValueError):
        return None
    document = row.get('document')
    return document if isinstance(document, dict) else None


def _review_control_qualified_end(state, work_ref, authority, consume):
    """review_control parent: real consume chain plus qualified child exits."""
    if authority is None or consume is None:
        return False
    if (consume[1].get('previous_recovery_digest')
            != authority[0].get('record_digest')):
        return False
    if authority[1].get('recovery_kind') != 'review_control_reserved':
        return False
    from . import lifecycle_axes
    spec = lifecycle_axes._registered_specs(state).get(work_ref)
    if spec is None or spec.get('execution_kind') != 'review_control':
        return False
    children = [child.get('work_ref')
                for child in spec.get('review_children') or []]
    if not children:
        return False
    from .reconciliation import _registry, qualified_release_pair
    loaded = _registry(state)
    if loaded is None:
        return False
    claims, rows = loaded
    for child in children:
        claim = next((item for item in claims
                      if item.get('work_ref') == child), None)
        if claim is None or claim.get('occupancy') != 'released':
            return False
        if not qualified_release_pair(state, claim):
            return False
        if not any(row.get('claim_id') == claim.get('claim_id')
                   and row.get('spawn') is not None
                   and row.get('stop') is not None for row in rows):
            return False
    return True


# Re-export moved helpers so agent_coop.work_fact stays the public surface.
from .work_fact_derivation import (  # noqa: E402,F401
    _claim_by_attempt, _descriptor, _permit_attempt, _recovery_qualified_end,
    _reopen_work_items, _review_child_terminals, _selected_child_facts,
    collect_facts, facts_from_steps,
)
from .work_fact_reconcile import (  # noqa: E402,F401
    _accepted_parent, _child_qualified, _partial_pairs,
    _partial_review_qualified_end, _step_done, reconcile_facts,
    recovery_not_started,
)
