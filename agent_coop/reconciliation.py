"""Stage-process reconciliation owner; candidate implementation, admission separate.

Only maintains persisted pairing facts, re-observation of the original object,
CAS and single-transaction release; it never starts a process.
Source: 950de59a plan sections 3-5; claim structure still belongs to store_claim.
"""
import copy

from .store import canonical_digest
from .store_claim import (
    _claim_rows, _digest, _result, _text, held_group_conflict,
    stage_observation_key)
from .store_transactions import mutate_managed_transaction
from .reconciliation_checks import (
    _abort_authorized, _abort_claim_witness, _abort_release_row,
    _execution_abort_released, _pc_adopt, _pc_claim_in, _pc_metadata_key,
    _pc_pin_claim, _pc_pin_released, _pc_process_seen, _pc_scope, _pc_witness)
from .reconciliation_records import (
    _ERRORS, _NESTED_KEYS, _OBS_KEYS, _PRODUCER_KEYS, _TOP_KEYS, _c4_reserve,
    _identity_matches, _qualified_release_pair, _release_revision, _seal,
    _signed, _target, _target_candidate, _uint, _valid_held_stop,
    _valid_nested, _valid_observation, _valid_producer, _valid_stage_pair,
    _valid_top, qualified_release_pair)
from .authority_guard import ConfigError

COLLECTION = 'reconciliation_observations'


def _request_valid(request, kind):
    return (isinstance(request, dict)
            and set(request) == {'schema', 'idempotency_key', 'expected_revision'}
            and request['schema'] == 'reconciliation-' + kind + '-request/1'
            and _text(request['idempotency_key']) and _uint(request['expected_revision']))


def _receipt(decision, code, item, digest, revision):
    return dict(_result(decision, code, item, digest, revision), collection=COLLECTION)


def _append_fact(state, target, kind, request, observed, producer, revision):
    held, row, _ = target
    nested = _seal({'schema': 'reconciliation-' + kind + '/1',
                    'idempotency_key': request['idempotency_key'],
                    'request_digest': canonical_digest(request), 'store_revision': revision,
                    'producer': producer, 'observation': observed})
    if kind == 'spawn':
        row = {'schema': 'reconciliation-observation/1',
               **{key: held[key] for key in ('claim_id', 'epoch', 'work_ref')},
               **{key: observed[key] for key in ('pid', 'pid_creation_time',
                  'creation_time_status', 'identity_error')},
               'spawn': nested, 'stop': None, 'occupancy': 'held'}
        state['data'].setdefault(COLLECTION, []).append(row)
    else:
        from .store_claim import _release_in_reconciliation
        nested.update(stop_status='writer_stopped', exit_code=observed['exit_code'])
        _seal(nested)
        row.update(stop=nested, occupancy='released')
        _release_in_reconciliation(held, revision)
    row['store_revision'] = revision
    _seal(row)
    return _receipt('appended', 'appended', nested['record_digest'],
                    nested['request_digest'], revision)


def _apply_observation(state, revision, before, request, kind, observed, producer):
    digest = canonical_digest(request)
    rejected = _receipt('rejected', 'reconciliation_unproven', None, digest, state['revision'])
    loaded = _registry(state)
    if state.get('config', {}).get('authority_scope') != 'stage_store' or loaded is None:
        return False, rejected
    target = _target(loaded, request, kind)
    if target is None or canonical_digest(target[:2]) != canonical_digest(before[:2]):
        return False, rejected
    held, row, replay = target
    if replay is not None:
        if replay['request_digest'] != digest or not _identity_matches(observed, row, kind):
            return False, rejected
        return False, _receipt('idempotent', 'idempotent', replay['record_digest'],
                               digest, replay['store_revision'])
    if state['revision'] != request['expected_revision']:
        return False, _receipt('conflict', 'revision_conflict', None, digest, state['revision'])
    if kind == 'stop' and (not _identity_matches(observed, row, kind)
                           or producer != row['spawn']['producer']):
        return False, rejected
    return True, _append_fact(state, target, kind, request, observed, producer, revision)


def _registry(state):
    """Full collection read, never skipping bad rows; an unregistered held claim may lack a row."""
    if not isinstance(state, dict) or not _uint(state.get('revision')):
        return None
    loaded = _claim_rows(state)
    if loaded is None:
        return None
    from . import store_lifecycle
    try:
        checked_lifecycle_rows = store_lifecycle._checked_lifecycle_rows(state)
    except Exception:
        return None
    try:
        data, claims = loaded
        rows = data.get(COLLECTION, [])
        if not isinstance(rows, list) or any(c['store_revision'] > state['revision'] for c in claims):
            return None
        held = [c['work_ref'] for c in claims if c['occupancy'] == 'held']
        if len(held) > 1 and held_group_conflict(state, held) is not None:
            return None
        by_id = {c['claim_id']: c for c in claims}
        seen, keys = set(), set()
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get('claim_id'), str):
                return None
            held = by_id.get(row['claim_id'])
            if (held is None or row['claim_id'] in seen or not _valid_top(
                    row, held, state['revision'], state=state,
                    checked_lifecycle_rows=checked_lifecycle_rows)):
                return None
            seen.add(row['claim_id'])
            for kind in ('spawn', 'stop'):
                if row[kind] is not None:
                    key = (kind, row[kind]['idempotency_key'])
                    if key in keys:
                        return None
                    keys.add(key)
        for claim in claims:
            if claim['occupancy'] != 'released':
                continue
            if _pc_metadata_key(claim):
                if not _pc_pin_released(
                        state, claim, checked_lifecycle_rows=checked_lifecycle_rows):
                    return None
            else:
                from agent_coop import verification_prestart_successor as successor
                retired = successor.retirement_witness(
                    state, claim, checked_lifecycle_rows=checked_lifecycle_rows)
                if retired is True:
                    continue
                if retired is False:
                    return None
                aborted = _execution_abort_released(
                    state, claim, checked_lifecycle_rows=checked_lifecycle_rows)
                if aborted is False or (aborted is None and claim['claim_id'] not in seen):
                    return None
        return claims, rows
    finally:
        store_lifecycle._close_lifecycle_rows(checked_lifecycle_rows)


def record_original(store, request, proc, kind):
    """Query the original object outside the transaction; reload digest/identity/CAS inside."""
    state = store.read()
    rejected = _receipt('rejected', 'reconciliation_unproven', None, None, state['revision'])
    if not _request_valid(request, kind):
        return rejected
    request = copy.deepcopy(request)
    loaded = _registry(state)
    if state.get('config', {}).get('authority_scope') != 'stage_store' or loaded is None:
        return rejected
    target = _target(loaded, request, kind)
    if target is None:
        return rejected
    permit = target[0].get('start_permit')
    if permit is not None:
        argv = getattr(proc, 'args', None)
        if not isinstance(argv, (list, tuple)) or canonical_digest(argv) != permit['argv_digest']:
            return rejected
    from .process_observation import observe_original, producer_identity
    observed = observe_original(proc).payload()
    producer = producer_identity()
    if not _valid_producer(producer):
        return rejected
    def apply(current, revision):
        return _apply_observation(current, revision, target, request, kind, observed, producer)
    return copy.deepcopy(mutate_managed_transaction(store, apply))


def apply_original_stop(store, state, next_revision, proc, *, claim_id, epoch):
    """Reduce the original Popen to a native stop on the loaded state/revision.

    Pin by claim_id+epoch, never by the unique held root; a formal stop never
    blindly releases: keep the claim held with the stop fact (a legal HOLD even
    with insufficient capture); release is completed precisely by a later
    qualified release LC in the same transaction.
    """
    from .process_observation import observe_original, producer_identity
    if not _text(claim_id) or isinstance(epoch, bool) or type(epoch) is not int:
        raise ConfigError('type_invalid')
    loaded = _registry(state)
    if loaded is None:
        raise ConfigError('reconciliation_unproven')
    claims, rows = loaded
    matches = [c for c in claims if c['claim_id'] == claim_id]
    if len(matches) != 1:
        raise ConfigError('reconciliation_unproven')
    claim = matches[0]
    if claim['epoch'] != epoch or claim['occupancy'] != 'held':
        raise ConfigError('reconciliation_unproven')
    row = next((r for r in rows if r['claim_id'] == claim_id), None)
    if row is None:
        raise ConfigError('reconciliation_unproven')
    observed = observe_original(proc).payload()
    producer = producer_identity()
    if not _valid_producer(producer) or not _valid_observation(observed):
        raise ConfigError('reconciliation_unproven')
    if row.get('stop') is not None:
        if not _identity_matches(observed, row, 'stop'):
            raise ConfigError('reconciliation_unproven')
        stop = row['stop']
        return {'native_stop': copy.deepcopy(stop),
                'native_result': _receipt(
                    'idempotent', 'idempotent', stop['record_digest'],
                    stop['request_digest'], stop['store_revision'])}
    if not _identity_matches(observed, row, 'stop'):
        raise ConfigError('reconciliation_unproven')
    key = stage_observation_key(claim, 'stop')
    nested = _seal({
        'schema': 'reconciliation-stop/1', 'idempotency_key': key,
        'request_digest': canonical_digest({
            'schema': 'reconciliation-stop-request/1',
            'idempotency_key': key, 'expected_revision': None}),
        'store_revision': next_revision, 'producer': producer,
        'observation': observed, 'stop_status': 'writer_stopped',
        'exit_code': observed['exit_code']})
    row['stop'] = nested
    row['store_revision'] = next_revision
    _seal(row)
    return {'native_stop': copy.deepcopy(nested),
            'native_result': _receipt(
                'appended', 'appended', nested['record_digest'],
                nested['request_digest'], next_revision)}
