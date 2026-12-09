"""prepared release-event 纯载体。不移动指针，不实现 activate 或 rollback。"""

from datetime import datetime, timezone

import re

from agent_coop.authority_guard import ConfigError
from agent_coop.store import canonical_digest
from agent_coop.store_documents import (
    PREPARE_OBJECT_KINDS,
    require_prepare_idempotency_key,
)

RELEASE_EVENT_SCHEMA = 'release-event/1'
RELEASE_EVENT_KEYS = frozenset({
    'schema', 'event_digest', 'object_kind', 'document_digest',
    'release_revision', 'status', 'prepared_at', 'activated_at',
    'retired_at', 'idempotency_key', 'request_digest', 'store_revision',
})
RELEASE_EVENT_STATUS_PREPARED = 'prepared'
RELEASE_EVENT_STATUSES = frozenset({'prepared', 'active', 'retired'})
_UTC_STAMP = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$')
_HEX_DIGEST = re.compile(r'^[0-9a-f]{64}$')


def _exact_mapping(value, required):
    if not isinstance(value, dict):
        raise ConfigError('type_invalid')
    keys = set(value)
    if required - keys:
        raise ConfigError('missing_field')
    if keys - required:
        raise ConfigError('unknown_field')


def _require_revision_int(value):
    if type(value) is not int:
        raise ConfigError('type_invalid')


def _require_hex_digest(value):
    if not isinstance(value, str) or _HEX_DIGEST.fullmatch(value) is None:
        raise ConfigError('digest_invalid')


def _require_event_time(value):
    """UTC 秒字符串或 JSON null。其他值 type_invalid。"""
    if value is None:
        return
    if not isinstance(value, str) or _UTC_STAMP.fullmatch(value) is None:
        raise ConfigError('type_invalid')


def _require_event_status(value):
    if not isinstance(value, str):
        raise ConfigError('type_invalid')
    if value not in RELEASE_EVENT_STATUSES:
        raise ConfigError('release_status_invalid')


def _require_event_kind(value):
    if not isinstance(value, str):
        raise ConfigError('type_invalid')
    if value not in PREPARE_OBJECT_KINDS:
        raise ConfigError('object_kind_unknown')


def validate_release_event(event):
    """已有事件的形状、时间、摘要与修订号。不读 activation_current。"""
    _exact_mapping(event, RELEASE_EVENT_KEYS)
    if event['schema'] != RELEASE_EVENT_SCHEMA:
        raise ConfigError('schema_unknown')
    _require_event_kind(event['object_kind'])
    _require_event_status(event['status'])
    _require_hex_digest(event['document_digest'])
    _require_hex_digest(event['request_digest'])
    _require_revision_int(event['release_revision'])
    _require_revision_int(event['store_revision'])
    require_prepare_idempotency_key(event['idempotency_key'])
    for field in ('prepared_at', 'activated_at', 'retired_at'):
        _require_event_time(event[field])
    body = {key: value for key, value in event.items() if key != 'event_digest'}
    if event['event_digest'] != canonical_digest(body):
        raise ConfigError('digest_invalid')


def _reject_event_duplicates(events):
    """重复 event_digest 失败关闭。"""
    digests = [event['event_digest'] for event in events]
    if len(digests) != len(set(digests)):
        raise ConfigError('identity_conflict')


def load_release_events(data):
    """父键缺席返回 None。存在则校验，不写回空数组。"""
    if not isinstance(data, dict):
        raise ConfigError('type_invalid')
    if 'release_events' not in data:
        return None
    events = data['release_events']
    if not isinstance(events, list):
        raise ConfigError('type_invalid')
    for event in events:
        validate_release_event(event)
    _reject_event_duplicates(events)
    return events


def empty_release_events():
    """缺席事件数组的内存空视图。返回值未挂到 Store。"""
    return []


def utc_timestamp(moment=None):
    """显式时刻或当前 UTC，格式 YYYY-MM-DDTHH:MM:SSZ。不读 Store。"""
    if moment is None:
        moment = datetime.now(timezone.utc)
    if moment.tzinfo is None:
        raise ConfigError('type_invalid')
    return moment.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def build_prepared_release_event(*, object_kind, document_digest, release_revision,
                                  idempotency_key, request_digest, store_revision,
                                  prepared_at=None):
    """密封 status=prepared 的事件。activated_at 与 retired_at 固定为 null。"""
    _require_event_kind(object_kind)
    _require_hex_digest(document_digest)
    _require_hex_digest(request_digest)
    _require_revision_int(release_revision)
    _require_revision_int(store_revision)
    require_prepare_idempotency_key(idempotency_key)
    stamp = utc_timestamp() if prepared_at is None else prepared_at
    _require_event_time(stamp)
    if stamp is None:
        raise ConfigError('type_invalid')
    body = {
        'schema': RELEASE_EVENT_SCHEMA,
        'object_kind': object_kind,
        'document_digest': document_digest,
        'release_revision': release_revision,
        'status': RELEASE_EVENT_STATUS_PREPARED,
        'prepared_at': stamp,
        'activated_at': None,
        'retired_at': None,
        'idempotency_key': idempotency_key,
        'request_digest': request_digest,
        'store_revision': store_revision,
    }
    body['event_digest'] = canonical_digest(body)
    return body
