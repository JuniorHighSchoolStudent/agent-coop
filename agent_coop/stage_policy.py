"""显式版本策略的单一校验、固定输入及增长预算前置。"""
import hashlib
import marshal
from pathlib import Path

SCHEMA = 'stage-runtime-policy/1'
LIMITS = frozenset(('current_items', 'history_page_size', 'event_count', 'event_bytes'))


class PolicyBlocked(ValueError):
    def __init__(self, reason, policy):
        self.reason = reason
        self.owner = policy['policy_id']
        self.next_action = '核对容量/输入，绑定获准后继策略和新实例；不删除证据'
        super().__init__(f'{reason}; owner={self.owner}; next={self.next_action}')


def handler_code_digest(handler, *, code_digest_format=4):
    """固定Python版本的实际code object摘要；不声称覆盖隐式globals。"""
    code = getattr(handler, '__code__', None)
    if code is None:
        raise ValueError('handler_code_drift: Python function required')
    if type(code_digest_format) is not int or code_digest_format not in (0, 4):
        raise ValueError('handler code digest format unsupported')
    return hashlib.sha256(marshal.dumps(code, code_digest_format)).hexdigest()


def _ref(value, *, handler=False):
    keys = {'path', 'sha256', 'code_sha256'} if handler else {'path', 'sha256'}
    if handler and isinstance(value, dict) and 'code_digest_format' in value:
        keys.add('code_digest_format')
        if type(value['code_digest_format']) is not int or value['code_digest_format'] not in (0, 4):
            raise ValueError('runtime_policy: unknown code digest format')
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError('runtime_policy: invalid file binding')
    path = value['path']
    if not isinstance(path, str) or not Path(path).is_absolute():
        raise ValueError('runtime_policy: absolute path required')
    for key in keys - {'path', 'code_digest_format'}:
        digest = value[key]
        if (not isinstance(digest, str) or len(digest) != 64
                or any(char not in '0123456789abcdef' for char in digest)):
            raise ValueError('runtime_policy: SHA256 required')


def validate_policy(config, steps=None):
    if 'runtime_policy' not in config:
        return None
    value = config['runtime_policy']
    keys = {'schema', 'policy_id', 'revision', 'inputs', 'handlers', 'limits'}
    if not isinstance(value, dict) or set(value) != keys or value['schema'] != SCHEMA:
        raise ValueError('runtime_policy: unsupported schema or fields')
    if (not isinstance(value['policy_id'], str) or not value['policy_id']
            or len(value['policy_id']) > 128
            or type(value['revision']) is not int or value['revision'] < 1):
        raise ValueError('runtime_policy: invalid identity/version')
    if not isinstance(value['inputs'], list) or not isinstance(value['handlers'], dict):
        raise ValueError('runtime_policy: bindings required')
    if not value['handlers'] or any(not isinstance(key, str) or not key
                                    for key in value['handlers']):
        raise ValueError('runtime_policy: handler identities required')
    for ref in value['inputs']:
        _ref(ref)
    if len({ref['path'] for ref in value['inputs']}) != len(value['inputs']):
        raise ValueError('runtime_policy: duplicate input binding')
    for ref in value['handlers'].values():
        _ref(ref, handler=True)
    if steps is not None and set(value['handlers']) != set(steps):
        raise ValueError('runtime_policy: exact step handlers required')
    limits = value['limits']
    if (not isinstance(limits, dict) or set(limits) != LIMITS
            or any(type(item) is not int or item < 1 for item in limits.values())):
        raise ValueError('runtime_policy: positive integer limits required')
    return value


def preflight(state, handlers=None):
    from .store import canonical_digest
    policy = validate_policy(state['config'], [step['name'] for step in state['steps']])
    if policy is None:
        return None
    if canonical_digest(state['config']) != state['config_digest']:
        raise PolicyBlocked('config_drift', policy)
    for ref in policy['inputs'] + list(policy['handlers'].values()):
        try:
            digest = hashlib.sha256(Path(ref['path']).read_bytes()).hexdigest()
        except OSError as exc:
            raise PolicyBlocked('input_drift', policy) from exc
        if digest != ref['sha256']:
            raise PolicyBlocked('input_drift', policy)
    if handlers is not None:
        for step in state['steps']:
            if step['status'] != 'pending':
                continue
            handler = handlers.get(step['name'])
            ref = policy['handlers'][step['name']]
            if handler is None or handler_code_digest(handler, code_digest_format=ref.get('code_digest_format', 4)) != ref['code_sha256']:
                raise PolicyBlocked('handler_code_drift', policy)
            if Path(handler.__code__.co_filename).resolve() != Path(ref['path']).resolve():
                raise PolicyBlocked('handler_path_drift', policy)
    return policy


def safe_closure(before, after):
    """不可由update伪造的stage收口，或纯派发暂停/对账动作。"""
    from .resource_reclaim import safe_progress
    from .resource_evolution import safe_progress as policy_progress
    if policy_progress(before, after):
        return True
    if safe_progress(before, after):
        return True
    old = {step['name']: step['status'] for step in before['steps']}
    new = {step['name']: step['status'] for step in after['steps']}
    changed = [name for name in old if old[name] != new.get(name)]
    if changed and all(old[name] == 'running' and new[name] in ('done', 'failed')
                       for name in changed):
        return True
    ignored = {'revision', 'work_facts', 'history_index'}
    changed_keys = {key for key in set(before) | set(after)
                    if key not in ignored and before.get(key) != after.get(key)}
    if changed_keys == {'data'} and _required_evidence(before, after):
        return True
    return ((changed_keys == {'paused'} and after['paused'] is True)
            or (changed_keys == {'phase'}
                and after['phase'] == 'reconciliation_required'))


def _required_evidence(before, after):
    old, new = before.get('data') or {}, after.get('data') or {}
    changed = {key for key in set(old) | set(new) if old.get(key) != new.get(key)}
    if changed == {'lifecycle_receipts'}:
        return _first_failure_receipt(before, after)
    if changed == {'claims', 'reconciliation_observations'}:
        return _writer_stop_release(before, after)
    return False


def _first_failure_receipt(before, after):
    from . import store_lifecycle as lifecycle
    from .store import canonical_digest
    previous = lifecycle._load_rows(before)[1]
    rows = lifecycle._load_rows(after)[1]
    if len(rows) != len(previous) + 1 or rows[:-1] != previous:
        return False
    for step in before['steps']:
        work_ref = f'step:{step["name"]}'
        if step['status'] != 'failed' or lifecycle._has_process(previous, work_ref):
            continue
        receipt = f'runner-fail:{step["name"]}:{before["revision"]}'
        request = lifecycle._make_request(
            'process', receipt, receipt, work_ref, 'runner.fail', {'exit_code': None})
        document = lifecycle._validate_request(request, before['revision'])
        expected = lifecycle._envelope(document, receipt, canonical_digest(request),
                                       after['revision'])
        if rows[-1] == expected:
            return True
    return False


def _writer_stop_release(before, after):
    """复用原C2校验/归约投影准确stop，不把unknown当任意增长授权。"""
    import copy
    from . import reconciliation as owner
    previous, current = owner._registry(before), owner._registry(after)
    if previous is None or current is None:
        return False
    stopped = [row for row in current[1] if row.get('stop') is not None
               and row['stop']['store_revision'] == after['revision']]
    if len(stopped) != 1:
        return False
    stop = stopped[0]['stop']
    request = {'schema': 'reconciliation-stop-request/1',
               'idempotency_key': stop['idempotency_key'],
               'expected_revision': before['revision']}
    target = owner._target(previous, request, 'stop')
    if target is None or target[2] is not None:
        return False
    projected = copy.deepcopy(before)
    dirty, _ = owner._apply_observation(
        projected, after['revision'], target, request, 'stop',
        stop['observation'], stop['producer'])
    return dirty and projected['data'] == after['data']


def check_capacity(conn, state, policy, event_bytes=0):
    from .work_fact import collect_facts, EXIT_DISPOSITIONS
    if policy is None:
        return
    limits = policy['limits']
    facts, _ = collect_facts(state)
    current = sum(item['disposition'] not in EXIT_DISPOSITIONS
                  and item['semantic_key'] not in ('heartbeat', 'suggestion')
                  for item in facts)
    count, size = conn.execute(
        'SELECT COUNT(*), COALESCE(SUM(length(CAST(snapshot AS BLOB))),0) '
        'FROM events').fetchone()
    for reason, exceeded in (
            ('current_items', current > limits['current_items']),
            ('event_count', count + 1 > limits['event_count']),
            ('event_bytes', size + event_bytes > limits['event_bytes'])):
        if exceeded:
            raise PolicyBlocked(reason, policy)


def record_capacity(conn, before, state, policy, event_bytes):
    """有限资源后继先核所有可选收口；未启用时保原安全出口。"""
    from .resource_runtime_budget import capacity
    selected = capacity(conn, before, state, policy, event_bytes)
    if selected is not None:
        chosen, necessary_effect = selected
        if not necessary_effect:
            check_capacity(conn, state, chosen, event_bytes)
    elif before is not None and not safe_closure(before, state):
        check_capacity(conn, state, policy, event_bytes)
