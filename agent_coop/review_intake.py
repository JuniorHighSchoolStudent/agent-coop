"""严格终文 payload 基础；不证明来源、身份资格或业务接收。"""
import copy
import hashlib
import json
import math
import re

from . import store


def _check_json(value, active=None):
    """只遍历 builtin JSON 值，检测循环且不调用自定义序列化钩子。"""
    kind = type(value)
    if kind is str:
        value.encode('utf-8')
    elif kind is float:
        if not math.isfinite(value):
            raise ValueError('nonfinite JSON number')
    elif kind in (list, dict):
        active = set() if active is None else active
        if id(value) in active:
            raise ValueError('cyclic JSON value')
        active.add(id(value))
        if kind is dict:
            for key in value:
                if type(key) is not str:
                    raise ValueError('JSON key type')
                key.encode('utf-8')
        for item in value.values() if kind is dict else value:
            _check_json(item, active)
        active.remove(id(value))
    elif kind not in (type(None), bool, int):
        raise ValueError('JSON value type')


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError('nonfinite JSON constant')


def _decode(final_text):
    try:
        payload = json.loads(final_text, object_pairs_hook=_object,
                             parse_constant=_reject_constant)
        if type(payload) is not dict:
            raise ValueError('JSON root type')
        _check_json(payload)
        return payload
    except (ValueError, RecursionError):
        raise ValueError('invalid JSON payload') from None


def _parameters(final_text, expected_text_sha256, schema_validator, bindings):
    if type(final_text) is not str:
        raise ValueError('final_text type')
    if type(expected_text_sha256) is not str or not re.fullmatch(
            '[0-9a-f]{64}', expected_text_sha256):
        raise ValueError('expected_text_sha256 format')
    if not callable(schema_validator):
        raise ValueError('schema_validator type')
    try:
        _binding_definitions(bindings)
    except (ValueError, RecursionError):
        raise ValueError('invalid bindings definition') from None


def _binding_definitions(bindings):
    if type(bindings) is not list:
        raise ValueError('bindings type')
    seen = set()
    for binding in bindings:
        if type(binding) is not dict or any(type(k) is not str for k in binding):
            raise ValueError('binding type')
        if set(binding) != {'path', 'expected'}:
            raise ValueError('binding fields')
        path = binding['path']
        if type(path) is not list or not path:
            raise ValueError('binding path type')
        for part in path:
            if type(part) is str and part:
                part.encode('utf-8')
            elif type(part) is not int or part < 0:
                raise ValueError('binding path component')
        identity = tuple((type(part), part) for part in path)
        if identity in seen:
            raise ValueError('duplicate binding path')
        seen.add(identity)
        _check_json(binding['expected'])


def _text_digest(final_text, expected_text_sha256):
    try:
        digest = hashlib.sha256(final_text.encode('utf-8')).hexdigest()
    except UnicodeError:
        raise ValueError('final_text encoding') from None
    if digest != expected_text_sha256:
        raise ValueError('final_text digest mismatch')
    return digest


def _equal(left, right):
    """值域校验后进行类型敏感递归比较，避免 bool/int/float 混同。"""
    if type(left) is not type(right):
        return False
    if type(left) is dict:
        return left.keys() == right.keys() and all(
            _equal(left[key], right[key]) for key in left)
    if type(left) is list:
        return len(left) == len(right) and all(
            _equal(a, b) for a, b in zip(left, right))
    if type(left) is float:
        return left.hex() == right.hex()
    return left == right


def _schema(payload, schema_validator):
    try:
        candidate = copy.deepcopy(payload)
    except RecursionError:
        raise ValueError('schema input depth') from None
    try:
        result = schema_validator(candidate)
    except ValueError:
        raise ValueError('schema validation failed') from None
    try:
        _check_json(candidate)
        if result is not None or not _equal(payload, candidate):
            raise ValueError('schema result or modification')
    except (ValueError, RecursionError):
        raise ValueError('schema result or modification') from None


def _check_bindings(payload, bindings):
    for binding in bindings:
        actual = payload
        for part in binding['path']:
            if type(part) is str and type(actual) is dict and part in actual:
                actual = actual[part]
            elif type(part) is int and type(actual) is list and part < len(actual):
                actual = actual[part]
            else:
                raise ValueError('binding path missing')
        try:
            matches = _equal(actual, binding['expected'])
        except RecursionError:
            raise ValueError('binding value depth') from None
        if not matches:
            raise ValueError('binding value mismatch')


def validate_payload(final_text, *, expected_text_sha256, schema_validator,
                     bindings) -> dict:
    """校验完整终文；schema 由可信调用方维护，摘要复用 Store owner。"""
    _parameters(final_text, expected_text_sha256, schema_validator, bindings)
    digest = _text_digest(final_text, expected_text_sha256)
    payload = _decode(final_text)
    _schema(payload, schema_validator)
    _check_bindings(payload, bindings)
    return {'payload': payload, 'final_text_sha256': digest,
            'payload_digest': store.canonical_digest(payload)}
