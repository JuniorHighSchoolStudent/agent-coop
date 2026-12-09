"""角色规格、分配与验收证据的形状校验。

由 global_config_structures 按 schema 分派。无 I/O、Store 或品牌分支。
"""

from datetime import datetime

from .authority_guard import ConfigError
from .store import canonical_digest

ROLE_SPEC_KEYS = frozenset((
    "schema",
    "project_id",
    "revision",
    "supersedes",
    "role_instances",
    "digest",
))
ROLE_INSTANCE_KEYS = frozenset((
    "role_instance_id",
    "role_id",
    "duties",
    "required_capabilities",
    "permission_requirements",
    "independence",
    "dependency_requirements",
    "workflow_policy_refs",
))
DEPENDENCY_KEYS = frozenset((
    "upstream_role_instance_ids",
    "upstream_work_refs",
    "closure_rule",
))
ROLE_FORBIDDEN = frozenset((
    "agent_id",
    "provider",
    "model",
    "runtime_profile_id",
    "account_group_id",
    "capability_profile_id",
    "permission_set_id",
    "assignment",
    "runtime_identity_id",
    "agent_artifact",
    "agent_file",
    "agent_brand",
))
ASSIGNMENT_KEYS = frozenset((
    "schema",
    "assignment_id",
    "revision",
    "supersedes",
    "project_id",
    "global_config_digest",
    "role_spec_digest",
    "entries",
    "review_refs",
    "acceptance_refs",
    "digest",
))
ASSIGNMENT_ENTRY_KEYS = frozenset((
    "role_instance_id",
    "selection_policy_id",
    "allowed_constraint_refs",
))
CONSTRAINT_KEYS = frozenset((
    "compatibility_policy_ids",
    "permission_set_ids",
    "account_group_ids",
    "resource_policy_ids",
))
CONCRETE_IDENTITY = frozenset((
    "capability_profile_id",
    "runtime_profile_id",
    "runtime_identity_id",
    "permission_set_id",
    "account_group_id",
    "provider",
    "runtime",
    "model",
    "dispatch_session_id",
    "runtime_session_id",
))
ROLE_REQUIREMENTS = frozenset((
    "required_capabilities",
    "permission_requirements",
    "independence",
    "dependency_requirements",
    "duties",
    "workflow_policy_refs",
))
LIVE_AVAILABILITY = frozenset((
    "availability",
    "quota",
    "load",
    "observation",
    "observation_digest",
    "probe_digest",
))
ACCEPTANCE_KEYS = frozenset((
    "schema",
    "evidence_id",
    "project_id",
    "assignment_digest",
    "acceptor_role_instance_id",
    "authority_source",
    "independence_input",
    "binding_algorithm",
    "binding_payload",
    "issued_at",
    "revoked",
    "stale",
))
_ROLE_LISTS = (
    "duties",
    "required_capabilities",
    "permission_requirements",
    "workflow_policy_refs",
)
_ASSIGNMENT_LISTS = ("review_refs", "acceptance_refs")


def _match():
    return {"decision": "match", "code": "document_shape_match"}


def _classify(document, expected, groups=()):
    if not isinstance(document, dict):
        raise ConfigError("type_invalid")
    keys = set(document)
    if expected - keys:
        raise ConfigError("missing_field")
    extra = keys - expected
    for group, code in groups:
        if extra & group:
            raise ConfigError(code)
    if extra:
        raise ConfigError("unknown_field")


def _require_list(value):
    if not isinstance(value, list):
        raise ConfigError("type_invalid")


def _positive_int(value, invalid_code):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError("type_invalid")
    if value < 1:
        raise ConfigError(invalid_code)


def _require_digest(document):
    digest = document.get("digest")
    if not isinstance(digest, str):
        raise ConfigError("type_invalid")
    body = {key: value for key, value in document.items() if key != "digest"}
    if digest != canonical_digest(body):
        raise ConfigError("digest_invalid")


def _require_null_supersedes(document):
    if document.get("supersedes") is not None:
        raise ConfigError("supersedes_invalid")


def _dependency(value):
    _classify(value, DEPENDENCY_KEYS)
    _require_list(value.get("upstream_role_instance_ids"))
    _require_list(value.get("upstream_work_refs"))


def _role_instance(value):
    groups = ((ROLE_FORBIDDEN, "role_spec_coupled_field_forbidden"),)
    _classify(value, ROLE_INSTANCE_KEYS, groups)
    for key in _ROLE_LISTS:
        _require_list(value.get(key))
    _dependency(value.get("dependency_requirements"))


def validate_role_spec(document):
    """校验 ProjectRoleSpecRevision 的精确键、修订号与自摘要。"""
    _classify(document, ROLE_SPEC_KEYS)
    _positive_int(document.get("revision"), "revision_invalid")
    _require_null_supersedes(document)
    _require_digest(document)
    instances = document.get("role_instances")
    _require_list(instances)
    for item in instances:
        _role_instance(item)
    return _match()


def _constraints(value):
    _classify(value, CONSTRAINT_KEYS)
    for item in value.values():
        _require_list(item)


def _assignment_entry(value):
    groups = (
        (CONCRETE_IDENTITY, "assignment_concrete_identity_forbidden"),
        (ROLE_REQUIREMENTS, "assignment_role_requirement_duplicated"),
        (LIVE_AVAILABILITY, "assignment_live_availability_forbidden"),
    )
    _classify(value, ASSIGNMENT_ENTRY_KEYS, groups)
    _constraints(value.get("allowed_constraint_refs"))


def _unaccepted_assignment(document):
    """缺 acceptance_refs 先于精确键分类；空数组不抢其他失败码。"""
    if isinstance(document, dict) and "acceptance_refs" not in document:
        raise ConfigError("assignment_not_accepted")


def validate_assignment(document):
    """校验 AssignmentRevision 的精确键、条目约束与自摘要。"""
    _unaccepted_assignment(document)
    _classify(document, ASSIGNMENT_KEYS)
    _positive_int(document.get("revision"), "revision_invalid")
    _require_null_supersedes(document)
    _require_digest(document)
    for key in _ASSIGNMENT_LISTS:
        _require_list(document.get(key))
    entries = document.get("entries")
    _require_list(entries)
    for item in entries:
        _assignment_entry(item)
    if document.get("acceptance_refs") == []:
        raise ConfigError("assignment_not_accepted")
    return _match()


def _issued_at(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ConfigError("acceptance_issued_at_invalid")
    try:
        datetime.fromisoformat(value[:-1])
    except ValueError:
        raise ConfigError("acceptance_issued_at_invalid") from None


def validate_acceptance_evidence(document):
    """校验 AcceptanceEvidence 的具权来源、绑定、签发时间与布尔标记。"""
    _classify(document, ACCEPTANCE_KEYS)
    if document["schema"] != "acceptance-evidence/1":
        raise ConfigError("schema_unknown")
    if document.get("authority_source") != "release_rules.accept":
        raise ConfigError("acceptance_authority_invalid")
    algorithm = document.get("binding_algorithm")
    payload = document.get("binding_payload")
    digest = document.get("assignment_digest")
    if algorithm != "sha256-digest-binding" or payload != digest:
        raise ConfigError("acceptance_evidence_invalid")
    _issued_at(document.get("issued_at"))
    revoked = document.get("revoked")
    stale = document.get("stale")
    if type(revoked) is not bool or type(stale) is not bool:
        raise ConfigError("type_invalid")
    _require_list(document.get("independence_input"))
    return _match()
