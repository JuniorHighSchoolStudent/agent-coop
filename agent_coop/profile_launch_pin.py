"""attempt-pin/2 的纯形状与值合同。

本模块是该合同的唯一 owner。不读 Store、环境或 latest，也不证明手工记录、
claim 或 lease 存在。覆盖键名单的 owner 是 global_config_structures.OVERRIDE_KEYS。
"""

from agent_coop.global_config_structures import OVERRIDE_KEYS
from agent_coop.profile_launch_contracts import exact_field_code

SCHEMA = "attempt-pin/2"
PIN_KEYS = frozenset((
    "schema", "attempt_id", "project_id", "role_instance_id", "config_revision",
    "config_digest", "binding_digest", "role_spec_digest", "assignment_digest",
    "selection_policy_id", "selection_policy_digest", "trusted_observation_set_digest",
    "consumed_observation_reevaluation_key", "selection_decision_digest",
    "candidate_identity", "artifact_digests", "dispatch_provenance", "session",
    "evidence_category",
))
CANDIDATE_KEYS = (
    "capability_profile_id", "runtime_identity_id", "runtime_profile_id",
    "permission_set_id", "account_group_id", "provider", "runtime", "model",
)
SESSION_KEYS = ("dispatch_session_id", "runtime_session_id")
PROVENANCE_KEYS = frozenset((
    "mode", "claim_id", "lease_epoch",
    "manual_dispatch_record_id", "manual_dispatch_record_digest",
))
ARTIFACT_NAMES = ("executable", "entry", "package", "config", "agent_artifact")
_EVIDENCE = frozenset(("manual_bootstrap", "product_select_candidate"))
_CHAIN = (
    ("config_digest", "global_config_digest"),
    ("binding_digest", "binding_digest"),
    ("role_spec_digest", "role_spec_digest"),
    ("assignment_digest", "assignment_digest"),
)
_HEX = frozenset("0123456789abcdef")
_MESSAGE = "attempt_binding must be an attempt-pin/2"


def open_attempt_pin(pin):
    """非对象，或 schema 键存在但值不对，保持 TypeError。缺 schema 留给精确键。"""
    if not isinstance(pin, dict):
        raise TypeError(_MESSAGE)
    if "schema" in pin and pin.get("schema") != SCHEMA:
        raise TypeError(_MESSAGE)


def pin_shape_code(pin):
    """顶层 19 键：覆盖键，然后缺键，然后普通额外键。"""
    return exact_field_code(pin, PIN_KEYS)


def artifact_names_code(pin):
    """工件名不齐仍是 identity_unproven。内容是否可启动由 compile 继续核对。"""
    digests = pin.get("artifact_digests") if isinstance(pin, dict) else None
    if not isinstance(digests, dict) or set(digests) != set(ARTIFACT_NAMES):
        return "identity_unproven"
    return None


def pin_value_code(bundle, pin):
    """前置：顶层精确键已通过。类型、会话、权威链、provenance 与证据类别。"""
    for code in (
        _authority_code(bundle, pin),
        _session_code(pin.get("session")),
        _candidate_code(pin.get("candidate_identity")),
        _provenance_code(pin.get("dispatch_provenance"), pin.get("evidence_category")),
    ):
        if code is not None:
            return code
    return None


def _authority_code(bundle, pin):
    if any(pin[key] is None for key, _name in _CHAIN):
        return "missing_field"
    revision = pin["config_revision"]
    if isinstance(revision, bool) or not isinstance(revision, int):
        return "type_invalid"
    config = bundle.get("global_config") if isinstance(bundle, dict) else None
    if not isinstance(config, dict):
        config = {}
    matched = revision == config.get("config_revision")
    matched = matched and pin.get("project_id") == bundle.get("project_id")
    matched = matched and all(pin[key] == bundle.get(name) for key, name in _CHAIN)
    if not matched:
        return "config_authority_inconsistent"
    return None


def _session_code(session):
    if not isinstance(session, dict) or set(session) != set(SESSION_KEYS):
        return "missing_field"
    if any(not isinstance(session[key], str) for key in SESSION_KEYS):
        return "type_invalid"
    if session["dispatch_session_id"] == session["runtime_session_id"]:
        return "session_identity_collapsed"
    if session["runtime_session_id"] != "unknown":
        return "type_invalid"
    return None


def _candidate_code(candidate):
    if candidate is None:
        return "missing_field"
    if not isinstance(candidate, dict):
        return "type_invalid"
    extra = set(candidate).difference(CANDIDATE_KEYS)
    if extra.intersection(OVERRIDE_KEYS):
        return "override_forbidden"
    if extra:
        return "dispatcher_profile_forbidden"
    if set(candidate) != set(CANDIDATE_KEYS):
        return "missing_field"
    return None


def _hex64(value):
    return isinstance(value, str) and len(value) == 64 and set(value) <= _HEX


def _provenance_keys(body):
    if not isinstance(body, dict):
        return "type_invalid"
    if not PROVENANCE_KEYS.issubset(body):
        return "missing_field"
    if set(body) != PROVENANCE_KEYS:
        return "unknown_field"
    return None


def _provenance_types(body):
    epoch = body.get("lease_epoch")
    claim = body.get("claim_id")
    record_id = body.get("manual_dispatch_record_id")
    record_digest = body.get("manual_dispatch_record_digest")
    if not isinstance(body.get("mode"), str):
        return "type_invalid"
    if claim is not None and not isinstance(claim, str):
        return "type_invalid"
    if isinstance(epoch, bool) or (epoch is not None and not isinstance(epoch, int)):
        return "type_invalid"
    if record_id is not None and not isinstance(record_id, str):
        return "type_invalid"
    if record_digest is not None and not _hex64(record_digest):
        return "type_invalid"
    return None


def _manual_record_code(body):
    """手工记录只验形状：非空 id 与 64 位小写 hex。不证明 Store 里有这条记录。"""
    record_id = body.get("manual_dispatch_record_id")
    if not isinstance(record_id, str) or record_id == "":
        return "type_invalid"
    if not _hex64(body.get("manual_dispatch_record_digest")):
        return "type_invalid"
    return None


def _bootstrap_code(body, category):
    if body.get("claim_id") is not None or body.get("lease_epoch") is not None:
        return "bootstrap_claim_fabricated"
    if category != "manual_bootstrap":
        return "dispatch_provenance_mode_inconsistent"
    return _manual_record_code(body)


def _product_code(body, category):
    claim = body.get("claim_id")
    epoch = body.get("lease_epoch")
    claim_ok = isinstance(claim, str) and claim != ""
    epoch_ok = type(epoch) is int and epoch > 0
    manuals_null = body.get("manual_dispatch_record_id") is None
    manuals_null = manuals_null and body.get("manual_dispatch_record_digest") is None
    aligned = claim_ok and epoch_ok and manuals_null
    if aligned and category == "product_select_candidate":
        return None
    return "dispatch_provenance_mode_inconsistent"


def _mode_code(body, category):
    mode = body.get("mode")
    if mode == "manual_bootstrap":
        return _bootstrap_code(body, category)
    if mode == "product":
        return _product_code(body, category)
    return "dispatch_provenance_mode_inconsistent"


def _provenance_code(body, category):
    code = _provenance_keys(body)
    if code is not None:
        return code
    code = _provenance_types(body)
    if code is not None:
        return code
    if category not in _EVIDENCE:
        return "attempt_evidence_category_invalid"
    return _mode_code(body, category)
