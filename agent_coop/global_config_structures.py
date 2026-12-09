"""配置文档形状校验。实现细节，由 global_config.validate_document 调用。

无 I/O、Store、运行时启动或品牌分支。
"""

from .authority_guard import ConfigError
from .global_config_policies import (
    validate_capability_evidence_record,
    validate_policy_sections,
)
from .global_config_registries import validate_registry_sections
from .global_config_revisions import (
    validate_acceptance_evidence,
    validate_assignment,
    validate_role_spec,
)
from .global_config_runtime import validate_runtime_sections

OVERRIDE_KEYS = frozenset((
    "override",
    "overrides",
    "fallback",
    "fallback_model",
    "latest",
    "use_latest",
    "temporary",
    "environment_overlay",
    "inline_profile",
    "inline_permission",
    "cwd_override",
    "worktree_override",
    "default_model",
    "user_cli_default",
    "caller_model",
))
GLOBAL_KEYS = frozenset((
    "schema",
    "deployment_id",
    "config_revision",
    "supersedes",
    "interpreter",
    "rejected_launchers",
    "runtime_identities",
    "runtime_profiles",
    "agent_capability_profiles",
    "permission_sets",
    "account_groups",
    "resource_policies",
    "selection_policies",
    "compatibility_policies",
    "degradation_policies",
    "release_rules",
    "workflow",
    "protected_roots",
))
CAPABILITY_COUPLED = frozenset((
    "project_id",
    "role_id",
    "role_instance_id",
    "role",
    "assignment",
    "assignment_id",
    "permission_set_id",
    "provider",
    "model",
    "runtime",
    "tools",
    "write_files",
    "invocation",
    "permission_grants",
    "subagents",
))
CAPABILITY_EVIDENCE_COPY = frozenset((
    "declared_capabilities",
    "observed_capabilities",
    "verified_capabilities",
    "observability",
))
_KNOWN_SCHEMAS = {
    "global-config-revision/1": "_global",
    "project-role-spec-revision/1": "_role_spec",
    "assignment-revision/1": "_assignment",
    "acceptance-evidence/1": "_acceptance",
    "capability-evidence-record/1": "_capability_evidence",
}


def _reject_overrides(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key in OVERRIDE_KEYS:
                raise ConfigError("override_forbidden")
            _reject_overrides(item)
        return
    if isinstance(value, list):
        for item in value:
            _reject_overrides(item)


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


def _positive_int(value, invalid_code):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError("type_invalid")
    if value < 1:
        raise ConfigError(invalid_code)


def _require_null_supersedes(document):
    if document.get("supersedes") is not None:
        raise ConfigError("supersedes_invalid")


def _capability_profiles(document):
    profiles = document.get("agent_capability_profiles")
    if not isinstance(profiles, list):
        raise ConfigError("type_invalid")
    groups = (
        (CAPABILITY_COUPLED, "capability_profile_coupled_field_forbidden"),
        (CAPABILITY_EVIDENCE_COPY, "capability_profile_evidence_copy_forbidden"),
    )
    for profile in profiles:
        if not isinstance(profile, dict):
            raise ConfigError("type_invalid")
        extra = set(profile)
        for group, code in groups:
            if extra & group:
                raise ConfigError(code)


def _global(document):
    _classify(document, GLOBAL_KEYS)
    if document.get("deployment_id") != "agent-coop":
        raise ConfigError("deployment_id_invalid")
    _positive_int(document.get("config_revision"), "config_revision_invalid")
    _require_null_supersedes(document)
    validate_runtime_sections(document)
    _capability_profiles(document)
    validate_policy_sections(document)
    validate_registry_sections(document)
    return {"decision": "match", "code": "document_shape_match"}


def _schema_name(document):
    schema = document.get("schema")
    if schema in _KNOWN_SCHEMAS:
        return schema
    if "schema" in document:
        raise ConfigError("schema_unknown")
    if "binding_algorithm" in document or "issued_at" in document:
        return "acceptance-evidence/1"
    if "role_instances" in document:
        return "project-role-spec-revision/1"
    if "assignment_id" in document or "entries" in document:
        return "assignment-revision/1"
    if "deployment_id" in document or "config_revision" in document:
        return "global-config-revision/1"
    raise ConfigError("schema_unknown")


def validate_structure_document(document):
    """按 schema 分派形状校验。未知 schema 保持失败，不回成成功。"""
    _reject_overrides(document)
    if not isinstance(document, dict):
        raise ConfigError("type_invalid")
    kind = _KNOWN_SCHEMAS[_schema_name(document)]
    if kind == "_global":
        return _global(document)
    if kind == "_role_spec":
        return validate_role_spec(document)
    if kind == "_assignment":
        return validate_assignment(document)
    if kind == "_capability_evidence":
        return validate_capability_evidence_record(document)
    return validate_acceptance_evidence(document)
