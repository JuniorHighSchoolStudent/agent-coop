"""CapabilityEvidenceRecord 的纯形状校验。

不读 Store，不执行选择，也不按 agent 品牌分支。
"""

from .authority_guard import ConfigError
from .store import canonical_digest

_TIERS = frozenset(("declared", "observed", "verified"))
_HEX = frozenset("0123456789abcdef")
_SCOPE_VALUES = frozenset(("profile", "runtime-identity"))
_RECORD_KEYS = frozenset((
    "schema",
    "evidence_id",
    "record_digest",
    "evidence_tier",
    "capability_kind",
    "scope",
    "declarer",
    "verifier",
    "verification_inputs",
    "verification_method",
    "verification_result",
    "validity",
    "referenced_evidence",
    "observed_subject_identity_digest",
    "probe_digest",
    "trust_basis",
    "recorded_at",
    "expires_at",
))
_SCOPE_KEYS = frozenset(("applicability", "profile_id", "runtime_identity_id"))
_METHODS = frozenset((
    "contract-replay",
    "independent-handshake",
    "independent-review",
))
_RESULTS = frozenset(("pass", "fail"))
_DECLARED_NULLS = (
    "verifier",
    "verification_inputs",
    "verification_method",
    "verification_result",
    "validity",
    "observed_subject_identity_digest",
    "probe_digest",
    "expires_at",
)
_OBSERVED_NULLS = (
    "declarer",
    "verifier",
    "verification_inputs",
    "verification_method",
    "verification_result",
    "validity",
    "expires_at",
)
_INPUT_KINDS = frozenset(("evidence-record", "policy-digest", "role-spec-digest"))
_MATCH = {"decision": "match", "code": "document_shape_match"}


def _exact(value, expected):
    if not isinstance(value, dict):
        raise ConfigError("type_invalid")
    keys = set(value)
    if expected - keys:
        raise ConfigError("missing_field")
    if keys - expected:
        raise ConfigError("unknown_field")


def _text(value):
    if not isinstance(value, str):
        raise ConfigError("type_invalid")


def _hex64(value):
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in _HEX for char in value)
    )


def _list(value):
    if not isinstance(value, list):
        raise ConfigError("type_invalid")
    return value


def _evidence_ref(item):
    if not isinstance(item, dict):
        raise ConfigError("baseline_reference_invalid")
    if set(item) != {"evidence_id", "record_digest"}:
        raise ConfigError("baseline_reference_invalid")
    if not isinstance(item.get("evidence_id"), str) or not _hex64(item.get("record_digest")):
        raise ConfigError("baseline_reference_invalid")


def _scope(value):
    _exact(value, _SCOPE_KEYS)
    if value.get("applicability") not in _SCOPE_VALUES:
        raise ConfigError("type_invalid")
    _text(value.get("profile_id"))
    _text(value.get("runtime_identity_id"))


def _party(value, keys, role_key, roles, required):
    if value is None:
        if required:
            raise ConfigError("type_invalid")
        return
    _exact(value, keys)
    _text(value.get(next(iter(keys - {role_key}))))
    if value.get(role_key) not in roles:
        raise ConfigError("type_invalid")


def _null_fields(record, names):
    for name in names:
        if record.get(name) is not None:
            raise ConfigError("type_invalid")


def _evidence_refs(value, nonempty):
    items = _list(value)
    if nonempty and not items:
        raise ConfigError("type_invalid")
    if not nonempty and items:
        raise ConfigError("type_invalid")
    for item in items:
        _evidence_ref(item)


def _optional_hex(value, required):
    if required:
        if not _hex64(value):
            raise ConfigError("type_invalid")
        return
    if value is not None and not _hex64(value):
        raise ConfigError("type_invalid")


def _verification_inputs(value, required):
    if value is None:
        if required:
            raise ConfigError("type_invalid")
        return
    for item in _list(value):
        _exact(item, frozenset(("input_kind", "evidence_id", "digest")))
        if item.get("input_kind") not in _INPUT_KINDS:
            raise ConfigError("type_invalid")
        _text(item.get("evidence_id"))
        if not _hex64(item.get("digest")):
            raise ConfigError("type_invalid")


def _method_result(record, required):
    method = record.get("verification_method")
    result = record.get("verification_result")
    if required:
        if method not in _METHODS or result not in _RESULTS:
            raise ConfigError("type_invalid")
        return
    if method is not None or result is not None:
        raise ConfigError("type_invalid")


def _validity(value, required):
    if value is None:
        if required:
            raise ConfigError("type_invalid")
        return
    _exact(value, frozenset(("valid_from", "valid_until", "revoked")))
    _text(value.get("valid_from"))
    _text(value.get("valid_until"))
    if type(value.get("revoked")) is not bool:
        raise ConfigError("type_invalid")


def _declared_body(record):
    _party(
        record.get("declarer"),
        frozenset(("declarer_id", "declarer_role")),
        "declarer_role",
        frozenset(("config-author", "registered-owner")),
        True,
    )
    if record.get("trust_basis") != "declarer-attributed":
        raise ConfigError("type_invalid")
    _null_fields(record, _DECLARED_NULLS)
    _evidence_refs(record.get("referenced_evidence"), False)


def _observed_body(record):
    if record.get("trust_basis") != "probe-appended":
        raise ConfigError("type_invalid")
    _optional_hex(record.get("probe_digest"), True)
    _optional_hex(record.get("observed_subject_identity_digest"), False)
    _null_fields(record, _OBSERVED_NULLS)
    _evidence_refs(record.get("referenced_evidence"), False)


def _verified_body(record):
    _party(
        record.get("verifier"),
        frozenset(("verifier_id", "verifier_seat")),
        "verifier_seat",
        frozenset(("independent-acceptor", "independent-reviewer")),
        True,
    )
    if record.get("trust_basis") != "independent-verifier":
        raise ConfigError("type_invalid")
    _verification_inputs(record.get("verification_inputs"), True)
    _method_result(record, True)
    _validity(record.get("validity"), True)
    if record.get("probe_digest") is not None:
        raise ConfigError("type_invalid")
    _optional_hex(record.get("observed_subject_identity_digest"), False)
    _evidence_refs(record.get("referenced_evidence"), True)
    if record.get("expires_at") is not None:
        _text(record.get("expires_at"))


def _record_body(record):
    _text(record.get("evidence_id"))
    _text(record.get("capability_kind"))
    _text(record.get("recorded_at"))
    _scope(record.get("scope"))
    tier = record.get("evidence_tier")
    if tier == "declared":
        _declared_body(record)
        return
    if tier == "observed":
        _observed_body(record)
        return
    _verified_body(record)


def _record_digest(record):
    digest = record.get("record_digest")
    body = {key: value for key, value in record.items() if key != "record_digest"}
    if not isinstance(digest, str) or digest != canonical_digest(body):
        raise ConfigError("digest_invalid")


def validate_capability_evidence_record(record):
    """校验 CapabilityEvidenceRecord。非法层级先于分层正文。"""
    _exact(record, _RECORD_KEYS)
    if record.get("schema") != "capability-evidence-record/1":
        raise ConfigError("schema_unknown")
    if record.get("evidence_tier") not in _TIERS:
        raise ConfigError("capability_tier_invalid")
    _record_digest(record)
    _record_body(record)
    return dict(_MATCH)
