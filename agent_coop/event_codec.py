"""既有events/outbox编码：checkpoint与确定性变更，严格摘要链。"""
import copy
import json

from .work_fact import dumps, projection_sha256

SCHEMA = 'stage-event/1'
# Store._initial_state的固定信封；允许扩展字段，不另校验业务值语义。
SNAPSHOT_FIELDS = frozenset(('schema revision config config_digest phase paused '
                             'current_step steps data error calls_used').split())


def _digest(value):
    return projection_sha256(dumps(value))


def _changes(before, after, path=()):
    if before is after:
        return []
    if isinstance(before, dict) and isinstance(after, dict):
        result = []
        for key in sorted(set(before) | set(after)):
            target = [*path, key]
            if key not in after:
                result.append({'op': 'remove', 'path': target})
            elif key not in before:
                result.append({'op': 'set', 'path': target, 'value': after[key]})
            else:
                result.extend(_changes(before[key], after[key], target))
        return result
    if type(before) is list and type(after) is list:
        common = min(len(before), len(after))
        result = []
        for index in range(common):
            result.extend(_changes(before[index], after[index], (*path, index)))
        if len(after) > len(before):
            result.append({'op': 'append', 'path': list(path),
                           'value': after[len(before):]})
        elif len(after) < len(before):
            result.append({'op': 'truncate', 'path': list(path), 'size': len(after)})
        return result
    if dumps(before) != dumps(after):
        return [{'op': 'set', 'path': list(path), 'value': after}]
    return []


def encode_event(before, after):
    event = {'schema': SCHEMA, 'revision': after['revision'],
             'before_digest': None if before is None else _digest(before),
             'after_digest': _digest(after)}
    if before is None:
        event['checkpoint'] = after
    else:
        event['changes'] = _changes(before, after)
    return dumps(event)


def _check_key(container, key, *, allow_new=False):
    if isinstance(container, dict):
        valid = type(key) is str and (allow_new or key in container)
    elif type(container) is list:
        valid = type(key) is int and 0 <= key < len(container)
    else:
        valid = False
    if not valid:
        raise ValueError('event path type or bounds invalid')


def _at_path(state, path):
    target = state
    for key in path:
        _check_key(target, key)
        target = target[key]
    return target


def _apply_changes(before, changes):
    if not isinstance(changes, list):
        raise ValueError('event changes must be list')
    state = copy.deepcopy(before)
    for change in changes:
        if not isinstance(change, dict) or not isinstance(change.get('path'), list):
            raise ValueError('event invalid patch')
        path, op = change['path'], change.get('op')
        if any(type(key) not in (str, int) or isinstance(key, bool) for key in path):
            raise ValueError('event invalid path')
        target = _at_path(state, path[:-1])
        if op == 'set' and set(change) == {'op', 'path', 'value'}:
            if not path:
                if type(change['value']) is not dict:
                    raise ValueError('event root must remain dict')
                state = copy.deepcopy(change['value'])
            else:
                _check_key(target, path[-1], allow_new=True)
                target[path[-1]] = copy.deepcopy(change['value'])
        elif op == 'remove' and set(change) == {'op', 'path'} and path:
            _check_key(target, path[-1])
            del target[path[-1]]
        elif op in ('append', 'truncate'):
            if path:
                _check_key(target, path[-1])
            target = target[path[-1]] if path else state
            if type(target) is not list:
                raise ValueError('event list patch target invalid')
            if op == 'append' and set(change) == {'op', 'path', 'value'}:
                if not isinstance(change['value'], list) or not change['value']:
                    raise ValueError('event invalid append')
                target.extend(copy.deepcopy(change['value']))
            elif (op == 'truncate' and set(change) == {'op', 'path', 'size'}
                  and type(change['size']) is int and 0 <= change['size'] < len(target)):
                del target[change['size']:]
            else:
                raise ValueError('event invalid list patch')
        else:
            raise ValueError('event unknown patch')
    if dumps(_changes(before, state)) != dumps(changes):
        raise ValueError('event noncanonical patch')
    return state


def _parse_event(text):
    duplicates = []
    def object_pairs(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                duplicates.append(value)
            value[key] = item
        return value
    event = json.loads(text, object_pairs_hook=object_pairs)
    if not isinstance(event, dict) or any(value is event for value in duplicates):
        raise ValueError('event invalid root or duplicate header')
    return event, bool(duplicates)


def _snapshot_config(state, revision):
    if not isinstance(state, dict) or SNAPSHOT_FIELDS - set(state):
        raise ValueError('event incomplete Store snapshot')
    if type(state['schema']) is not int or state['schema'] != 1:
        raise ValueError('event invalid snapshot schema')
    if (type(state['revision']) is not int or state['revision'] < 0
            or state['revision'] != revision):
        raise ValueError('event state revision mismatch')
    if (not isinstance(state['config'], dict) or not isinstance(state['data'], dict)
            or not isinstance(state['steps'], list)):
        raise ValueError('event invalid snapshot container')
    digest = state['config_digest']
    if (not isinstance(digest, str) or len(digest) != 64
            or any(char not in '0123456789abcdef' for char in digest)):
        raise ValueError('event invalid config digest header')
    return state['config']


def _compact_policy(state, revision):
    from .stage_policy import validate_policy
    config = _snapshot_config(state, revision)
    if validate_policy(config, [step['name'] for step in state['steps']]) is None:
        raise ValueError('event compact policy missing or format upgrade unproven')


def decode_event(revision, text, before=None):
    try:
        event, duplicate_payload = _parse_event(text)
        if type(revision) is not int or revision < 0:
            raise ValueError('event invalid object/revision')
        previous_config = None
        if before is not None:
            previous_config = _snapshot_config(before, before['revision'])
        expected = 0 if before is None else before['revision'] + 1
        if revision != expected or type(event.get('revision')) is not int:
            raise ValueError('event revision gap')
        if event['revision'] != revision:
            raise ValueError('event revision mismatch')
        if type(event.get('schema')) is int and event['schema'] == 1:
            config = _snapshot_config(event, revision)
            if ('runtime_policy' in config or (previous_config is not None
                                               and 'runtime_policy' in previous_config)):
                raise ValueError('event codec downgrade')
            return event
        if event.get('schema') != SCHEMA:
            raise ValueError('event unknown codec')
        if duplicate_payload:
            raise ValueError('event duplicate compact JSON key')
        if before is not None:
            _compact_policy(before, before['revision'])
        payload = 'checkpoint' if before is None else 'changes'
        if set(event) != {'schema', 'revision', 'before_digest', 'after_digest', payload}:
            raise ValueError('event invalid fields')
        if event['before_digest'] != (None if before is None else _digest(before)):
            raise ValueError('event before digest mismatch')
        after = event['checkpoint'] if before is None else _apply_changes(before, event['changes'])
        _compact_policy(after, revision)
        if _digest(after) != event['after_digest']:
            raise ValueError('event after digest mismatch')
        return after
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError('event invalid patch/state') from exc


def replay_events(events, expected_state=None):
    state = None
    for revision, text in events:
        state = decode_event(revision, text, state)
    if expected_state is not None and dumps(state) != dumps(expected_state):
        raise ValueError('event chain tail does not match authoritative state')
    return state
