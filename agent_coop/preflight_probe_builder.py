"""Official capability preflight probe classification and evidence packaging.

Scope: classify probe outcomes into evidence tiers and package verified profile
records bound to the exact receipts and classification that produced them.
Owner: onboarding inspection component. Status: AC-ONB-INSPECT slice.

Trust boundary: a classification is minted only inside this module's
closure-private registry and is never a plain dict. Ordinary in-process callers
are guarded against accidental or forged dicts, against subclassing the view,
against `dict.__setitem__` base-method mutation, and against minting one by
setting a module attribute. Hostile `gc` / `__closure__` reflection is outside
the Python userland boundary this module defends.
"""

from __future__ import annotations

import math
import re
import weakref
from collections.abc import Mapping
from types import MappingProxyType
from weakref import WeakKeyDictionary

EVIDENCE_TIERS = ("observed_catalog", "verified_readonly_invocation", "verified_isolated_write")

READONLY_PERMISSION_SET_ID = "readonly_zero_shell_zero_write"
WRITE_PERMISSION_SET_ID = "verified_isolated_worktree_write"
ALLOWED_CAPABILITY_TIERS = ("tier_s1", "tier_s", "tier_s2", "tier_e1", "tier_e2", "tier_e3")

_UNKNOWN_MARKER = "unknown"
_SHA256_PATTERN = "[0-9a-f]{64}"
_TEXT_FIELDS = (
    "profile_id", "runtime_id", "runtime_version", "origin_family",
    "exact_model_id", "account_group_id", "permission_set_id", "tier",
)
_DIGEST_FIELDS = ("executable_sha256", "raw_output_sha256")
_REQUIRED_RECORD_FIELDS = _TEXT_FIELDS + _DIGEST_FIELDS + (
    "credit_multiplier", "recorded_at", "ttl_seconds", "launch_argv",
)


class PreflightProbeError(ValueError):
    """Raised when a verified profile record cannot be packaged."""


class _SealToken:
    """Opaque weak-referenceable token owned by exactly one sealed view."""

    __slots__ = ("__weakref__",)


class _SealedView(Mapping):
    """Classification view only this module can mint, and that never mutates."""

    __slots__ = ("__weakref__", "_token", "_getter")

    def __init__(self, token, getter) -> None:
        object.__setattr__(self, "_token", token)
        object.__setattr__(self, "_getter", getter)

    def __setattr__(self, name: object, value: object) -> None:
        raise TypeError("immutable classification")

    def __delattr__(self, name: object) -> None:
        raise TypeError("immutable classification")

    def __getitem__(self, key: object) -> object:
        return self._getter()[key]

    def __iter__(self):
        return iter(self._getter())

    def __len__(self) -> int:
        return len(self._getter())


def _is_sha256(value: object) -> bool:
    """Accept only lowercase 64-hex digests."""
    return isinstance(value, str) and bool(re.fullmatch(_SHA256_PATTERN, value))


def _is_known_text(value: object) -> bool:
    """Accept only non-empty strings that are not the unknown marker."""
    if not isinstance(value, str):
        return False
    text = value.strip()
    return bool(text) and text.lower() != _UNKNOWN_MARKER


def _is_rc_zero(value: object) -> bool:
    """Only a real int 0 is success; False and 0.0 never count as zero."""
    return type(value) is int and value == 0


def _metadata_is_valid(executable_sha256, account_group_id, raw_output_sha256) -> bool:
    """Fail-closed receipt check: digests must be 64-hex and group must be known."""
    return (
        _is_sha256(executable_sha256)
        and _is_sha256(raw_output_sha256)
        and _is_known_text(account_group_id)
    )


def _compute_probe_payload(
    *, auth_ok, handshake_rc, readonly_invocation_rc, isolated_write_rc, executable_sha256,
    account_group_id, raw_output_sha256, exact_model_id=None, permission_set_id=None,
    semantic_error: object = False, observed_model_id: object = None,
) -> dict:
    """Derive the plain-data classification payload from raw probe receipts."""
    scope = (exact_model_id, permission_set_id)
    base = {"dispatch_readonly": False, "dispatch_write": False, "bound_scope": scope}
    if auth_ok is not True:
        return {**base, "evidence_tier": "unauthenticated", "exclusion_code": "unauthenticated", "bound_identity": None}
    if not _metadata_is_valid(executable_sha256, account_group_id, raw_output_sha256):
        return {**base, "evidence_tier": "incomplete_metadata", "exclusion_code": "metadata_or_raw_receipt_missing", "bound_identity": None}
    identity = (executable_sha256, account_group_id, raw_output_sha256)
    base["bound_identity"] = identity
    codes = (handshake_rc, readonly_invocation_rc, isolated_write_rc)
    if any(value is not None and type(value) is not int for value in codes):
        return {**base, "evidence_tier": "invalid_return_code", "exclusion_code": "invalid_return_code"}
    if type(semantic_error) is not bool:
        return {**base, "evidence_tier": "invalid_probe_flag", "exclusion_code": "invalid_probe_flag"}
    if semantic_error is True:
        return {**base, "evidence_tier": "semantic_probe_error", "exclusion_code": "semantic_probe_error"}
    if observed_model_id is not None and not _is_known_text(observed_model_id):
        return {**base, "evidence_tier": "incomplete_metadata", "exclusion_code": "metadata_or_raw_receipt_missing"}
    if not _is_rc_zero(handshake_rc):
        return {**base, "evidence_tier": "handshake_failed", "exclusion_code": "handshake_failed"}
    if _is_rc_zero(isolated_write_rc):
        return {**base, "evidence_tier": "verified_isolated_write", "dispatch_write": True, "exclusion_code": None}
    if _is_rc_zero(readonly_invocation_rc):
        return {**base, "evidence_tier": "verified_readonly_invocation", "dispatch_readonly": True, "exclusion_code": None}
    return {**base, "evidence_tier": "observed_catalog", "exclusion_code": "handshake_only_not_role_verified"}


def _validate_numbers(credit_multiplier, recorded_at, ttl_seconds) -> None:
    """Reject boolean, non-finite and out-of-range numeric inputs."""
    if type(recorded_at) is not int:
        raise PreflightProbeError("recorded_at must be an int")
    if type(ttl_seconds) is not int or ttl_seconds <= 0:
        raise PreflightProbeError("ttl_seconds must be a positive int")
    numeric = isinstance(credit_multiplier, (int, float)) and not isinstance(credit_multiplier, bool)
    if not numeric or not math.isfinite(credit_multiplier) or credit_multiplier < 0:
        raise PreflightProbeError("credit_multiplier must be a finite non-boolean number >= 0")


def _normalize_launch_argv(launch_argv) -> tuple[str, ...]:
    """Coerce launch arguments to a non-empty tuple of non-empty strings."""
    if isinstance(launch_argv, (str, bytes)) or not isinstance(launch_argv, (list, tuple)):
        raise PreflightProbeError("launch_argv must be a sequence of strings")
    items = tuple(launch_argv)
    if not items:
        raise PreflightProbeError("launch_argv must not be empty")
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise PreflightProbeError("launch_argv entries must be non-empty strings")
    return items


def _validate_record_fields(fields: dict) -> tuple[str, ...]:
    """Validate supplied fields and return the normalized launch argv."""
    for name in _REQUIRED_RECORD_FIELDS:
        if name not in fields:
            raise PreflightProbeError(f"missing record field: {name}")
    for name in _TEXT_FIELDS:
        if not _is_known_text(fields[name]):
            raise PreflightProbeError(f"{name} must be a known non-empty string")
    if fields["tier"] not in ALLOWED_CAPABILITY_TIERS:
        raise PreflightProbeError("tier must be a declared capability tier")
    for name in _DIGEST_FIELDS:
        if not _is_sha256(fields[name]):
            raise PreflightProbeError(f"{name} must be a 64-hex digest")
    _validate_numbers(fields["credit_multiplier"], fields["recorded_at"], fields["ttl_seconds"])
    return _normalize_launch_argv(fields["launch_argv"])


def _assemble_record(trusted: Mapping, argv: tuple[str, ...], fields: dict) -> dict:
    """Assemble the record consumed by quorum and topology consumers."""
    record = {name: fields[name] for name in _REQUIRED_RECORD_FIELDS}
    record["launch_argv"] = argv
    tier = trusted["evidence_tier"]
    verified = tier in EVIDENCE_TIERS
    if fields["permission_set_id"] == READONLY_PERMISSION_SET_ID:
        eligible = bool(trusted.get("dispatch_readonly"))
    elif fields["permission_set_id"] == WRITE_PERMISSION_SET_ID:
        eligible = bool(trusted.get("dispatch_write"))
    else:
        eligible = False
    record.update({
        "evidence_tier": tier,
        "exclusion_code": trusted.get("exclusion_code"),
        "dispatch_eligible": eligible,
        "available": verified,
        "quota_exhausted": False,
        "handshake_passed": verified,
        "capability_tier": fields["tier"],
        "model_id": fields["exact_model_id"],
        "expires_at": fields["recorded_at"] + fields["ttl_seconds"],
    })
    return record


def _package_verified_record(trusted: Mapping, argv: tuple[str, ...], fields: dict) -> dict:
    """Bind a record to its trusted payload; reject identity or scope drift."""
    identity = (fields["executable_sha256"], fields["account_group_id"], fields["raw_output_sha256"])
    bound_identity = trusted.get("bound_identity")
    dispatch = bool(trusted.get("dispatch_readonly") or trusted.get("dispatch_write"))
    if (dispatch or bound_identity is not None) and bound_identity != identity:
        raise ValueError("classification_binding_mismatch")
    expected_scope = (fields["exact_model_id"], fields["permission_set_id"])
    bound_scope = trusted.get("bound_scope")
    if dispatch:
        if not (isinstance(bound_scope, tuple) and len(bound_scope) == 2
                and _is_known_text(bound_scope[0]) and _is_known_text(bound_scope[1])
                and bound_scope == expected_scope):
            raise ValueError("classification_binding_mismatch")
    elif bound_scope != (None, None) and (
        (bound_scope[0] is not None and bound_scope[0] != expected_scope[0])
        or (bound_scope[1] is not None and bound_scope[1] != expected_scope[1])
    ):
        raise ValueError("classification_binding_mismatch")
    return _assemble_record(trusted, argv, fields)


def _bind_authority():
    """Mint classifications through a closure-private registry nobody else sees."""
    registry: WeakKeyDictionary[_SealToken, tuple[weakref.ref, MappingProxyType]] = WeakKeyDictionary()

    def classify_probe_outcome(
        *, auth_ok, handshake_rc, readonly_invocation_rc, isolated_write_rc,
        executable_sha256, account_group_id, raw_output_sha256,
        exact_model_id=None, permission_set_id=None,
        semantic_error: object = False, observed_model_id: object = None,
    ):
        proxy = MappingProxyType(_compute_probe_payload(
            auth_ok=auth_ok, handshake_rc=handshake_rc,
            readonly_invocation_rc=readonly_invocation_rc, isolated_write_rc=isolated_write_rc,
            executable_sha256=executable_sha256, account_group_id=account_group_id,
            raw_output_sha256=raw_output_sha256, exact_model_id=exact_model_id,
            permission_set_id=permission_set_id, semantic_error=semantic_error,
            observed_model_id=observed_model_id))
        tok = _SealToken()
        sealed = _SealedView(tok, lambda: proxy)
        registry[tok] = (weakref.ref(sealed), proxy)
        return sealed

    def build_verified_profile_record(*, classification: Mapping, **fields: object) -> dict:
        argv = _validate_record_fields(fields)
        tok = object.__getattribute__(classification, "_token") if type(classification) is _SealedView else None
        entry = registry.get(tok) if type(tok) is _SealToken else None
        if entry is None or entry[0]() is not classification:
            raise ValueError("classification_binding_mismatch")
        return _package_verified_record(entry[1], argv, fields)

    return classify_probe_outcome, build_verified_profile_record


classify_probe_outcome, build_verified_profile_record = _bind_authority()
del _bind_authority
