"""资源动作的合作租约/事务围栏与原events查询；不增加状态权威。"""
import copy
import json
from contextlib import contextmanager
from contextvars import ContextVar

from . import resource_git as native
from .resource_policy import policy, read_ref
from .store import canonical_digest

_operation = ContextVar('resource_operation', default=None)


@contextmanager
def action_scope(store, *, allow_foreign=False):
    from .resource_runtime_budget import begin, end
    with native.lease(store, allow_foreign=allow_foreign):
        budget_token = begin(store)
        token = _operation.set({'store': str(store.db_path.resolve()),
                                'revision': store.read()['revision'], 'internal': False})
        try:
            yield
        finally:
            _operation.reset(token)
            end(budget_token)


@contextmanager
def mutation_scope(store):
    current = _operation.get()
    if current is not None and current['store'] == str(store.db_path.resolve()):
        if not current['internal']:
            raise BlockingIOError('resource operation blocks cooperating Store writer')
        yield
    elif policy(store.read()) is None:
        yield
    else:
        with native.lease(store):
            yield


def mutate(store, apply, publish):
    with mutation_scope(store):
        return store._mutate_unlocked(apply, publish)


def guard_retired_transition(before, after):
    """同Store事务内核旧退休权威；保留原typed stop/reconcile安全出口。"""
    from .resource_reclaim import registry
    from .stage_policy import safe_closure
    if (before is None or 'resource_reclaim_policy' not in before['config']
            or registry(before).get('authority', {}).get('state') != 'retired'):
        return
    if not safe_closure(before, after):
        raise ValueError('resource authority retired; only qualified safe closure permitted')


def previous_request(store, key):
    """授权前只读原链；与publisher共享可丢弃的验证/幂等缓存。"""
    from .verified_history import read
    return read(store, key=key)


def commit(store, request, row=None, *, final=True, extension=None):
    from .resource_reclaim import registry, _inventory, _idle
    digest = canonical_digest(request)
    operation = _operation.get()
    if operation is None or operation['store'] != str(store.db_path.resolve()):
        raise ValueError('resource operation lease required')

    def mutation(state, revision):
        if state['revision'] != operation['revision']:
            raise ValueError('resource revision fence drift')
        if request['action'] in ('archive', 'prepare_remove', 'apply', 'reconcile', 'create'):
            completing = row.get('creation_id') if row and request['action'] in ('create', 'reconcile') else None
            _idle(state, creation_id=completing)
        return _reduce(state, request, row, digest, final, store, extension)

    operation['internal'] = True
    try:
        result = store._mutate_managed(mutation, publish=False)
        operation['revision'] = store.read()['revision']
    finally:
        operation['internal'] = False
    native.bind_owner(store, request['payload'].get('previous_owner') if request['action'] == 'bind' else None)
    store.publish()
    return result


def _reduce(state, request, row, digest, final, store, extension=None):
    from .resource_reclaim import registry, _inventory
    value = copy.deepcopy(registry(state))
    value.setdefault('authority', {'state': 'active', 'locator': native.owner_identity(store, policy(state))})
    if request['action'] == 'retire':
        value['authority']['state'] = 'retired'
    if row is not None:
        value['rows'][request['resource_id']] = copy.deepcopy(row)
    response = extension(state, value) if extension is not None else copy.deepcopy(row)
    value['inventory'] = _inventory(state, value['rows'])
    if value == registry(state):
        return False, {'decision': 'unchanged_not_accepted', 'resource': copy.deepcopy(row)}
    if final or request['action'] == 'create':
        slot = request['resource_id'] + ':' + request['action']
        if request['action'] == 'review':
            document = json.loads(read_ref(request['payload']['evidence']))
            slot += ':' + document['phase'] + ':' + document['role']
        value['requests'][slot] = {'key': request['idempotency_key'], 'digest': digest}
    state['data']['resource_reclaims'] = value
    return True, response
