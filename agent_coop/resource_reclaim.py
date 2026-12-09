"""同Store的受权本地工作树退出；物理回收与独立接收分轴。"""
import copy
import json
import re

from . import resource_archive as archive
from . import resource_git as native
from . import resource_review as review
from .resource_exit import (ALLOCATION, bind_allocation, project, reconcile_branch,
                            terminal_reference, verify_original_tree)
from .resource_policy import authorize, context, policy, read_ref, released, for_item, for_action, renewal_window
from .store import canonical_digest
from .resource_control import commit as _commit, previous_request as _previous_request, action_scope
from .resource_observation import _inventory, inventory_page
from .paths import canonical_absolute

SCHEMA = 'resource-intent/1'
ACTIONS = frozenset(('register register_empty_dir release release_failed review archive prepare_remove apply reconcile '
                     'accept hold inventory admit create bind retire policy_append policy_review '
                     'policy_accept observe_batch participant_adopt promote classify_batch qualify_retirement').split())


def registry(state):
    return state.get('data', {}).get('resource_reclaims',
                                     {'rows': {}, 'requests': {}, 'inventory': {}})


def _request(request):
    if (not isinstance(request, dict) or set(request) !=
            {'schema', 'action', 'resource_id', 'idempotency_key', 'payload'}):
        raise ValueError('resource intent fields invalid')
    if (request['schema'] != SCHEMA or not isinstance(request['action'], str)
            or request['action'] not in ACTIONS):
        raise ValueError('resource intent action invalid')
    if not isinstance(request['payload'], dict):
        raise ValueError('resource payload object required')
    native.validate_resource_id(request['resource_id'])
    key = request['idempotency_key']
    if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9:._-]{1,128}', key):
        raise ValueError('resource idempotency identity invalid')


def apply(store, request, callback, *, expected_revision, budget_recovery_ref=None):
    _request(request)
    with action_scope(store, allow_foreign=request['action'] == 'bind'):
        state = store.read()
        p = policy(state)
        if p is None:
            raise ValueError('explicit resource policy required')
        previous = next((item for item in registry(state)['requests'].values()
                         if item['key'] == request['idempotency_key']), None)
        if previous is None:
            previous = _previous_request(store, request['idempotency_key'])
        if previous is not None:
            if previous['digest'] != canonical_digest(request):
                raise ValueError('resource idempotency conflict')
            store.publish()
            row = registry(state)['rows'].get(request['resource_id'])
            if row and row.get('creation_id') and not row.get('creation_result'):
                return {'decision': 'reconciliation_required', 'resource': row,
                        'next_action': 'reconcile with resource-create-reconciliation/1 original proof'}
            return row
        if type(expected_revision) is not int or expected_revision != state['revision']:
            raise ValueError('resource revision conflict')
        action, payload, rid = request['action'], request['payload'], request['resource_id']
        if registry(state).get('authority', {}).get('state') == 'retired' and action != 'inventory':
            raise ValueError('resource authority retired; new trusted root required')
        subject = context(state, rid, action, payload)
        if budget_recovery_ref is not None:
            if action not in ('policy_append', 'policy_review', 'policy_accept'):
                raise ValueError('resource expired budget recovery requires an exact policy control')
            subject['payload'] = {**payload, 'expired_control_recovery_ref': budget_recovery_ref}
        chosen = for_action(state, rid, action, payload)
        proof = authorize(state, callback, action, subject, selected=chosen)
        from .resource_runtime_budget import _active as active_budget, authorized
        if active_budget(state) is not None or budget_recovery_ref is not None:
            authorized(store, request, chosen, state=state, recovery_ref=budget_recovery_ref,
                       control_proof=proof if budget_recovery_ref is not None else None,
                       control_subject=subject if budget_recovery_ref is not None else None)
        else:
            authorized(store, request, chosen)
        from . import resource_evolution as evolution, resource_observation as observation
        from . import resource_retirement as retirement
        if action in evolution.ACTIONS:
            return evolution.perform(store, state, request, callback, proof)
        if action in observation.ACTIONS:
            return observation.perform(store, state, request, callback, proof)
        if action in retirement.ACTIONS:
            return retirement.perform(store, state, request, proof)
        if action in ('register', 'create', 'register_empty_dir', 'archive', 'prepare_remove', 'apply', 'admit'):
            pin = (registry(state)['rows'].get(rid) or {}).get('policy_digest')
            if action in ('register', 'create', 'register_empty_dir'):
                evolution.guard_optional(state)
            elif pin:
                evolution.guard_optional(state, pin)
        row = copy.deepcopy(registry(state)['rows'].get(rid))
        if action == 'create':
            row = _create(store, state, request, proof)
        elif action == 'register':
            row = _register(state, request, proof)
        elif action == 'bind':
            native.bind_owner(store, payload.get('previous_owner'), dry_run=True)
        elif action == 'retire':
            _idle(state)
            if (state['phase'] != 'complete' or proof['actor_id'] == p['author_id'] or any(not item['accepted']
                    for item in registry(state)['rows'].values())
                    or any(step['status'] != 'done' for step in state['steps'])):
                raise ValueError('resource authority still has unclosed scope obligations')
        elif action == 'inventory':
            pass
        elif action == 'register_empty_dir':
            from .resource_empty_dir import register as register_empty_dir
            row = register_empty_dir(state, request, proof)
        else:
            if row is None:
                raise ValueError('resource not registered')
            row = _action(store, state, row, request, callback, proof)
        return _commit(store, request, row)


def _register(state, request, proof):
    p, payload = for_action(state, request['resource_id'], 'register', request['payload']), dict(request['payload'])
    pin = payload.pop('policy_digest', None)
    allocation = payload.pop('allocation_ref', None)
    rows = registry(state)['rows']
    if request['resource_id'] in rows or (not pin and len(rows) >= p['max_registered']):
        raise ValueError('resource registration capacity/identity conflict')
    _registration_payload(payload)
    identity = native.inspect(p, payload['path'])
    if any(row.get('kind') != 'branch' and row['identity']['path'] == identity['path']
           for row in rows.values()):
        raise ValueError('resource path already registered')
    result = _registered_row(request['resource_id'], payload, identity)
    if pin:
        from .resource_observation import capacity
        capacity(state, p)
        result['policy_digest'] = pin
    bind_allocation(state, p, result, allocation, proof, 'register')
    return result


def _registered_row(resource_id, payload, identity):
    return {'resource_id': resource_id, 'identity': identity,
            'object_digest': canonical_digest(identity), 'owner': payload['owner'],
            'work_ref': payload['work_ref'], 'participants': payload['participants'],
            'epoch': 1, 'state': 'held', 'accepted': False, 'reviews': {},
            'reason': 'owner/consumer release and independent review required',
            'recheck_condition': '准确原件与参与者释放后重新核验'}


def _registration_payload(payload):
    from pathlib import Path
    if set(payload) != {'path', 'owner', 'work_ref', 'participants'}:
        raise ValueError('resource registration fields invalid')
    if not isinstance(payload['path'], str) or not Path(payload['path']).is_absolute():
        raise ValueError('resource absolute target path required')
    if (any(not isinstance(payload[key], str) or not payload[key] or len(payload[key]) > 128
            for key in ('owner', 'work_ref')) or not isinstance(payload['participants'], list)
            or not payload['participants'] or any(not isinstance(item, str) or not item
            for item in payload['participants'])
            or len(set(payload['participants'])) != len(payload['participants'])):
        raise ValueError('resource participants/owner invalid')
    if payload['owner'] not in payload['participants']:
        raise ValueError('resource owner must participate in exclusive release')


def _create(store, state, request, proof):
    p = for_action(state, request['resource_id'], 'create', request['payload'])
    payload = dict(request['payload'])
    pin = payload.pop('policy_digest', None)
    allocation = payload.pop('allocation_ref', None)
    _registration_payload(payload)
    native.capacity(p, 1)
    if (set(payload) != {'path', 'owner', 'work_ref', 'participants'}
            or request['resource_id'] in registry(state)['rows']
            or not pin and len(registry(state)['rows']) >= p['max_registered']):
        raise ValueError('resource create identity/capacity invalid')
    target = native.allowed(p, payload['path'])
    if target.exists() or proof.get('scope_complete') is not True:
        raise ValueError('resource create scope/path unproven')
    row = {'resource_id': request['resource_id'], 'identity': {'path': canonical_absolute(target),
           'head': p['accepted_head']}, 'object_digest': canonical_digest(payload),
           'owner': payload['owner'], 'work_ref': payload['work_ref'],
           'participants': payload['participants'], 'epoch': 1, 'state': 'pending',
           'accepted': False, 'reviews': {}, 'reason': 'create outcome pending; do not redispatch',
           'recheck_condition': 'reconcile原执行捕获；缺原件或身份不明保持unknown'}
    row.update(creation_id=canonical_digest({'request': request, 'config': state['config_digest'],
               'root': canonical_absolute(store.root), 'revision': state['revision'] + 1}),
               creation_request_digest=canonical_digest(request), creation_config_digest=state['config_digest'],
               creation_revision=state['revision'] + 1)
    if pin:
        from .resource_observation import capacity
        capacity(state, p)
        row['policy_digest'] = pin
    bind_allocation(state, p, row, allocation, proof, 'create')
    # 普通增长配额在原生副作用之前原子检查；后继只允许必要结果收口。
    _commit(store, request, row, final=False)
    receipt, ref = native.create(p, row)
    row['creation_capture'] = {'execution_ref': ref, 'identity_digest': canonical_digest(receipt['identity'])}
    _commit(store, request, row, final=False)
    return _created_row(state, row, receipt, ref)


def _created_row(state, row, receipt, ref):
    review.guard_identity_refinement(state, row)
    result = _registered_row(row['resource_id'], row, receipt['identity'])
    result.update({key: value for key, value in row.items() if key.startswith('creation_')})
    if 'policy_digest' in row:
        result['policy_digest'] = row['policy_digest']
    if ALLOCATION in row:
        result[ALLOCATION] = row[ALLOCATION]
    result.update(creation_result=receipt['native'], creation_execution=ref)
    return result


def _release(state, row, payload, proof):
    document = json.loads(read_ref(payload.get('evidence')))
    if (not isinstance(document, dict) or set(document) !=
            {'schema', 'object_digest', 'work_ref', 'hold', 'terminal_ref'}
            or document['schema'] != 'resource-release/1'
            or document['object_digest'] != row['object_digest']
            or document['work_ref'] != row['work_ref'] or document['hold'] is not False):
        raise ValueError('resource release identity/hold invalid')
    read_ref(document['terminal_ref'])
    terminal = terminal_reference(state, row)
    if terminal is not None and (document['terminal_ref'] != terminal['ref']
                                 or 'retirement_basis' not in row):
        raise ValueError('resource managed release lacks exact terminal and reader handoff')
    row['release'] = payload['evidence']
    if released(row, proof):
        _idle(state)
        native.same(for_item(state, row), row)
        row.update(state='ready', reason='qualified release; independent pre-review still required')
    else:
        row.update(state='held', reason='unknown/unreleased/noncooperative participant scope')
    return row


def _idle(state, *, creation_id=None):
    from .dispatch_block import writer_verdict
    if (state.get('current_step') is not None or any(step['status'] == 'running' for step in state['steps'])
            or writer_verdict(state) != 'unbound'):
        raise ValueError('resource active/unknown writer; reconcile first')
    if any(row.get('creation_id') and not row.get('creation_result')
           and row['creation_id'] != creation_id for row in registry(state)['rows'].values()):
        raise ValueError('resource creation outcome unknown; reconcile original execution first')


def _ready(state, row, proof):
    from .resource_retirement import check_readers
    if not released(row, proof) or 'release' not in row:
        raise ValueError('resource exclusive released scope unproven')
    _idle(state)
    check_readers(state, row)
    if renewal_window(state, row):
        archive.verify(for_item(state, row), row['archive'])
        native.same(for_item(state, row), row)
    _release(state, copy.deepcopy(row), {'evidence': row['release']}, proof)
    review.gate(state, row, 'pre')


def _action(store, state, row, request, callback, proof):
    action, payload, p = request['action'], request['payload'], for_item(state, row)
    if row.get('kind') == 'branch':
        from .resource_branch import apply_row
        return apply_row(store, state, row, request, callback, proof)
    if row.get('kind') == 'owned_empty_dir':
        from .resource_empty_dir_effect import LIFECYCLE, apply_row
        if action in LIFECYCLE:
            return apply_row(store, state, row, request, callback, proof)
    if row['state'] == 'reclaimed' and action not in ('review', 'accept', 'admit'):
        raise ValueError('resource terminal physical identity cannot reopen')
    if action == 'release':
        return _release(state, row, payload, proof)
    if action == 'review':
        document = review.verify(state, row, payload.get('evidence'), callback)
        review.replace(state, row, document, payload['evidence'])
        if document['verdict'] == 'CHANGES':
            row.update(accepted=False, reason='unclosed independent CHANGES; original owner resolution required')
    elif action == 'hold':
        reason = payload.get('reason')
        if not isinstance(reason, str) or not reason or len(reason) > 256:
            raise ValueError('resource bounded hold reason required')
        row.update(state='held', reason=reason)
    elif action == 'admit':
        native.capacity(p)
    elif action == 'archive':
        if row['state'] not in ('ready', 'archived'):
            raise ValueError('resource not ready for archive')
        _ready(state, row, proof)
        row.update(archive=archive.create(p, row), state='archived', reason='local archive verified')
    elif action == 'prepare_remove':
        _prepare(state, row, payload, proof, callback)
    elif action == 'apply':
        return _remove(store, state, row, request, proof)
    elif action == 'reconcile':
        return _reconcile(state, row, payload, proof, store, request)
    elif action == 'accept':
        if row['state'] != 'reclaimed' or proof['actor_id'] == p['author_id']:
            raise ValueError('resource nonauthor acceptance requires physical result')
        if row.get('delete_branch') and row.get('branch_state') != 'reclaimed':
            raise ValueError('resource requested branch cleanup remains open')
        review.verify_stored_adoption(p, row, state)
        review.gate(state, row, 'post')
        receipt = {'actor_id': proof['actor_id'], 'store_revision': state['revision'] + 1,
                   'result_digest': row['result_digest']}
        row.setdefault('first_acceptance', receipt)
        row['latest_acceptance'] = receipt
        row.update(accepted=True, accepted_by=proof['actor_id'], reason='independently accepted')
        from .resource_retirement import compact
        compact(p, row)
    return row


def _prepare(state, row, payload, proof, callback):
    from .resource_content_settlement import prepare_remove
    if ALLOCATION in row and row['state'] == 'archived':
        from .resource_retirement import check_readers
        payload = dict(payload)
        ref = payload.pop('archive_adoption_ref', None)
        digest = review.archive_adoption(for_item(state, row), row, ref, proof, state=state, controller=callback)
        row['archive_adoption'] = {'ref': ref, 'digest': digest}
        check_readers(state, row)
        prepare_remove(state, row, payload, proof)
        return
    prepare_remove(state, row, payload, proof)


def _remove(store, state, row, request, proof, *, resuming=False):
    if row['state'] in ('removing', 'held') and 'cleanup_id' in row and not resuming:
        row.update(state='held', reason='removal_outcome_unknown; trusted exact reconciliation required')
        return row
    if (row['state'] != 'archived' and not resuming) or 'cleanup_id' not in row:
        raise ValueError('resource exact prepared cleanup required')
    _ready(state, row, proof)
    p = for_item(state, row)
    review.verify_stored_adoption(p, row, state)
    archive.verify(p, row['archive'])
    native.same(p, row)
    if row['delete_branch']:
        native.branch_ready(p, row)
    native.receipt_paths_ready(row)
    if row.get('content_settlement'):
        row['content_settlement_started'] = True
    row.update(state='removing', reason='native remove in progress; crash requires reconciliation')
    _commit(store, request, row, final=False)
    result = native.remove(p, row)
    branch = native.finish_branch(p, row)
    row['branch_state'] = 'reclaimed' if row['delete_branch'] else 'not_requested'
    row['result'] = {'schema': 'resource-result/1', 'cleanup_id': row['cleanup_id'],
                     'object_digest': row['object_digest'], 'native': result,
                     'archive': row['archive'], 'branch': branch, 'branch_state': row['branch_state']}
    from .resource_content_settlement import finish_result
    finish_result(row)
    row.update(result_digest=canonical_digest(row['result']), state='reclaimed',
               reason='physical reclaimed; post review and nonauthor reception required')
    return row


def _reconcile(state, row, payload, proof, store=None, request=None):
    managed = ALLOCATION in row and row.get('cleanup_id')
    if managed:
        from .resource_retirement import check_readers
        review.verify_stored_adoption(for_item(state, row), row, state)
        check_readers(state, row)
        if row['state'] == 'removing':
            row['state'] = 'held'
    document = json.loads(read_ref(payload.get('evidence')))
    if isinstance(document, dict) and document.get('schema') == 'resource-content-reconciliation/1':
        from .resource_exit import require_native_budget
        from .resource_content_settlement import resume_document
        resume_document(row, document)
        if request is None:
            raise ValueError('content original trusted request required')
        require_native_budget(store, state)
        return _remove(store, state, row, request, proof, resuming=True)
    if isinstance(document, dict) and document.get('schema') == 'resource-create-reconciliation/1':
        if (set(document) != {'schema', 'creation_id', 'execution_ref'}
                or not row.get('creation_id') or row.get('creation_result')
                or document['creation_id'] != row['creation_id'] or not released(row, proof)):
            raise ValueError('resource exact pending creation reconciliation required')
        _idle(state, creation_id=row['creation_id'])
        receipt = native.creation_proof(for_item(state, row), row, document['execution_ref'])
        return _created_row(state, row, receipt, document['execution_ref'])
    if (row['state'] != 'held' or not released(row, proof) or not isinstance(document, dict)
            or set(document) != {'schema', 'cleanup_id', 'object_digest', 'execution_ref', 'native'}
            or document['schema'] != 'resource-reconciliation/1'
            or document['cleanup_id'] != row.get('cleanup_id')
            or document['object_digest'] != row['object_digest']):
        raise ValueError('resource trusted exact reconciliation required')
    original = json.loads(read_ref(document['execution_ref']))
    p = for_item(state, row)
    expected = ['git', '--git-dir', p['common_git_dir'], 'worktree', 'remove', '--', row['identity']['path']]
    if original != document['native'] or original.get('argv') != expected or original.get('exit_code') != 0:
        raise ValueError('resource original successful native result required; absence is insufficient')
    if managed:
        verify_original_tree(row, document['execution_ref'])
    archive.verify(p, row['archive'])
    _idle(state)
    for item in native.inventory(p)['rows']:
        if item['worktree'].replace('\\', '/') == row['identity']['path']:
            raise ValueError('resource path occupied; old outcome remains held')
    from .resource_content_settlement import removed_path, finish_result
    removed_path(row)
    branch = reconcile_branch(store, state, p, row, managed=managed)
    row['branch_state'] = 'reclaimed' if row['delete_branch'] else 'not_requested'
    row['result'] = {'schema': 'resource-result/1', 'cleanup_id': row['cleanup_id'],
                     'object_digest': row['object_digest'], 'native': original,
                     'archive': row['archive'], 'reconciliation': payload['evidence'],
                     'branch': branch, 'branch_state': row['branch_state']}
    finish_result(row)
    row.update(state='reclaimed', result_digest=canonical_digest(row['result']),
               reason='physical exit reconciled; post review required')
    return row


def begin(store, mutate):
    if policy(store.read()) is None:
        return store._mutate(mutate)
    with native.lease(store):
        state = store.read()
        from .resource_observation import unresolved
        from .resource_evolution import guard_optional
        guard_optional(state)
        if unresolved(registry(state)):
            raise ValueError('resource observed held/unknown obligations; reconcile before begin')
        from .resource_policy import selected_policy
        active = registry(state).get('active_policy_digest')
        native.capacity(selected_policy(state, active) if active else policy(state))
        if registry(state).get('authority', {}).get('state') == 'retired':
            raise ValueError('resource authority retired')
        if any(row.get('creation_id') and not row.get('creation_result')
               for row in registry(state)['rows'].values()):
            raise ValueError('resource creation outcome unknown; reconcile original execution first')
        if any(row['state'] == 'reclaimed' and not row['accepted']
               for row in registry(state)['rows'].values()):
            raise ValueError('resource acceptance pending')
        return store._mutate_unlocked(mutate)


def safe_progress(before, after):
    old, new = registry(before), registry(after)
    if (old.get('authority', {}).get('state') == 'active'
            and new.get('authority', {}).get('state') == 'retired'):
        return True
    if not old['rows'] or set(old['rows']) != set(new['rows']):
        return False
    if any(new['rows'][rid]['object_digest'] != row['object_digest']
           and not (row['state'] in ('pending', 'held') and row.get('creation_id')
                    and not row.get('creation_result') and new['rows'][rid]['state'] == 'held'
                    and new['rows'][rid].get('creation_result', {}).get('exit_code') == 0
                    and row['identity']['path'] == new['rows'][rid]['identity']['path']
                    and row['identity']['head'] == new['rows'][rid]['identity']['head'])
           for rid, row in old['rows'].items()):
        return False
    changed = [rid for rid in old['rows'] if old['rows'][rid] != new['rows'][rid]]
    if len(changed) != 1 or len(new['requests']) > len(old['requests']) + 1:
        return False
    previous, current = old['rows'][changed[0]], new['rows'][changed[0]]
    if (previous['state'], current['state']) in {
            ('held', 'ready'), ('ready', 'archived'), ('archived', 'removing'),
            ('ready', 'held'), ('archived', 'held'), ('removing', 'held'),
            ('removing', 'reclaimed'), ('held', 'reclaimed')}:
        return True
    if (previous['state'] in ('pending', 'held') and previous.get('creation_id')
            and not previous.get('creation_result') and current['state'] == 'held' and 'creation_result' in current):
        return True
    if (previous['state'] == current['state'] == 'pending' and not previous.get('creation_capture')
            and current.get('creation_capture') and current.get('creation_id') == previous.get('creation_id')):
        return True
    if (not previous.get('cleanup_id') and current.get('cleanup_id')
            or not previous['accepted'] and current['accepted']):
        return True
    prior, recent = previous['reviews'], current['reviews']
    if len(recent) == len(prior) + 1:
        return True
    for slot in prior:
        if prior[slot] != recent.get(slot):
            old_doc = json.loads(read_ref(prior[slot]))
            new_doc = json.loads(read_ref(recent[slot]))
            return (new_doc['verdict'] == 'CHANGES' or
                    old_doc['verdict'] == 'CHANGES' and 'resolution_ref' in new_doc)
    return False
