"""Runtime identity 与 RuntimeProfile 的纯形状校验。

无 I/O、Store 或进程启动。runtime、provider、model 只作为数据。
"""

from .authority_guard import ConfigError
from .paths import canonical_absolute

_IDENTITY_COMMON = frozenset((
    "id",
    "runtime",
    "version",
    "identity_status",
    "invocation_verified",
))
_LAUNCHABLE_ARTIFACTS = frozenset((
    "executable",
    "entry",
    "package",
    "config",
    "agent_artifact",
))
_ARTIFACT_KEYS = frozenset(("path", "sha256"))
_DECLARED_CONFIG_KEYS = frozenset((
    "path",
    "sha256",
    "provider",
    "underlying_model",
    "cli_version",
))
_OBSERVED_KEYS = frozenset(("provider", "underlying_model", "cli_version"))
_PARTIAL_KEYS = _IDENTITY_COMMON | frozenset((
    "declared_config",
    "observed",
    "declared_model",
))
_UNOBSERVABLE_KEYS = _IDENTITY_COMMON | frozenset(("declared_model", "observed"))
_LAUNCHABLE_KEYS = _IDENTITY_COMMON | _LAUNCHABLE_ARTIFACTS
_IDENTITY_STATUS = frozenset(("launchable", "partial", "unobservable"))
_PROFILE_KEYS = frozenset((
    "id",
    "runtime_identity_id",
    "provider",
    "runtime",
    "model",
    "model_parameter",
    "model_source",
    "env",
    "cwd_policy",
    "handshake_policy",
))
_MODEL_PARAMETER_KEYS = frozenset(("status", "flag", "phase1"))
_MODEL_STATUS = frozenset(("supported", "unsupported", "unobservable"))
_MODEL_PHASE1 = frozenset(("implemented", "unimplemented"))
_MODEL_SOURCE = frozenset(("profile-model", "declared-config"))
_CWD_POLICY = frozenset(("binding-workspace-root", "binding-execution-root"))
_HANDSHAKE_KEYS = frozenset((
    "required_observed_fields",
    "unobservable_fields",
    "evidence_source",
))
_EVIDENCE_SOURCE = frozenset(("adapter-observed", "store-admitted"))
_HEX = frozenset("0123456789abcdef")


def _expect(value, expected):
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


def _proven_path(path):
    if not isinstance(path, str) or not path:
        raise ConfigError("identity_unproven")
    try:
        canonical = canonical_absolute(path)
    except (TypeError, ValueError, OSError):
        raise ConfigError("identity_unproven") from None
    if path != canonical:
        raise ConfigError("identity_unproven")


def _proven_digest(value):
    if not isinstance(value, str) or len(value) != 64 or set(value) - _HEX:
        raise ConfigError("identity_unproven")


def _artifact(value):
    if not isinstance(value, dict):
        raise ConfigError("type_invalid")
    if not _ARTIFACT_KEYS <= set(value):
        raise ConfigError("identity_unproven")
    if set(value) - _ARTIFACT_KEYS:
        raise ConfigError("unknown_field")
    _proven_path(value.get("path"))
    _proven_digest(value.get("sha256"))


def _identity_status(identity):
    if "identity_status" not in identity:
        raise ConfigError("missing_field")
    status = identity.get("identity_status")
    if not isinstance(status, str):
        raise ConfigError("type_invalid")
    if status not in _IDENTITY_STATUS:
        raise ConfigError("identity_status_invalid")
    return status


def _common_texts(identity):
    for key in ("id", "runtime", "version"):
        _text(identity.get(key))
    if type(identity.get("invocation_verified")) is not bool:
        raise ConfigError("type_invalid")


def _launchable(identity):
    if set(identity) != _LAUNCHABLE_KEYS:
        raise ConfigError("identity_unproven")
    _common_texts(identity)
    for name in _LAUNCHABLE_ARTIFACTS:
        _artifact(identity.get(name))


def _declared_config(value):
    _expect(value, _DECLARED_CONFIG_KEYS)
    _proven_path(value.get("path"))
    _proven_digest(value.get("sha256"))
    for key in ("provider", "underlying_model", "cli_version"):
        _text(value.get(key))


def _partial(identity):
    _expect(identity, _PARTIAL_KEYS)
    _common_texts(identity)
    _declared_config(identity.get("declared_config"))
    _expect(identity.get("observed"), _OBSERVED_KEYS)
    for key in _OBSERVED_KEYS:
        _text(identity["observed"].get(key))
    _text(identity.get("declared_model"))


def _unobservable(identity):
    _expect(identity, _UNOBSERVABLE_KEYS)
    _common_texts(identity)
    _text(identity.get("declared_model"))
    observed = identity.get("observed")
    _expect(observed, _OBSERVED_KEYS)
    for key in _OBSERVED_KEYS:
        if observed.get(key) != "unknown":
            raise ConfigError("identity_observed_not_unknown")


def _identity(identity):
    if not isinstance(identity, dict):
        raise ConfigError("type_invalid")
    status = _identity_status(identity)
    if status == "launchable":
        _launchable(identity)
        return
    if status == "partial":
        _partial(identity)
        return
    _unobservable(identity)


def _model_parameter(value):
    _expect(value, _MODEL_PARAMETER_KEYS)
    if value.get("status") not in _MODEL_STATUS:
        raise ConfigError("type_invalid")
    if value.get("phase1") not in _MODEL_PHASE1:
        raise ConfigError("type_invalid")
    flag = value.get("flag")
    if not isinstance(flag, str) or not flag:
        raise ConfigError("type_invalid")


def _unique_strings(value):
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ConfigError("type_invalid")
    if len(value) != len(set(value)):
        raise ConfigError("handshake_policy_field_conflict")
    return set(value)


def _handshake(value):
    _expect(value, _HANDSHAKE_KEYS)
    required = _unique_strings(value.get("required_observed_fields"))
    unobservable = _unique_strings(value.get("unobservable_fields"))
    if required & unobservable:
        raise ConfigError("handshake_policy_field_conflict")
    if value.get("evidence_source") not in _EVIDENCE_SOURCE:
        raise ConfigError("evidence_source_invalid")


def _profile(profile):
    _expect(profile, _PROFILE_KEYS)
    for key in ("id", "runtime_identity_id", "provider", "runtime", "model"):
        _text(profile.get(key))
    _model_parameter(profile.get("model_parameter"))
    if profile.get("model_source") not in _MODEL_SOURCE:
        raise ConfigError("model_source_invalid")
    env = profile.get("env")
    if not isinstance(env, dict):
        raise ConfigError("type_invalid")
    if env:
        raise ConfigError("runtime_env_not_empty")
    if profile.get("cwd_policy") not in _CWD_POLICY:
        raise ConfigError("cwd_policy_invalid")
    _handshake(profile.get("handshake_policy"))


def _section(document, key, checker):
    items = document.get(key)
    if not isinstance(items, list):
        raise ConfigError("type_invalid")
    for item in items:
        checker(item)


def validate_runtime_sections(document):
    """校验 runtime_identities 与 runtime_profiles。纯函数。"""
    if not isinstance(document, dict):
        raise ConfigError("type_invalid")
    _section(document, "runtime_identities", _identity)
    _section(document, "runtime_profiles", _profile)
