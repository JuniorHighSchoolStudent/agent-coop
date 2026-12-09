"""全局配置合同测试的 fixture 与最小工厂。"""
import hashlib

from agent_coop import global_config
from agent_coop.store import canonical_digest

ANACONDA_EXECUTABLE = "C:/Users/june/miniconda3/python.exe"
ANACONDA_VERSION = "3.12.3 | packaged by Anaconda"
ANACONDA_SHA256 = "21dab2c22e692fcdfcc3070b71dba9226d6c8bdb1f95bc2750ef5f2864611f90"


def interpreter_document():
    return {
        "interpreter": {
            "id": "anaconda-cpython",
            "distribution": "anaconda",
            "executable": ANACONDA_EXECUTABLE,
            "version": ANACONDA_VERSION,
            "sha256": ANACONDA_SHA256,
            "launch": "pinned-executable-only",
        },
        "rejected_launchers": [
            {"id": "py", "reason": "launcher-name-forbidden"},
            {"id": "python", "reason": "bare-name-forbidden"},
            {"id": "path-discovery", "reason": "discovery-forbidden"},
            {"id": "windowsapps-alias", "reason": "alias-forbidden"},
        ],
    }


FORBIDDEN_OVERRIDE_KEYS = (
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
)
ROLE_INSTANCE_COUPLED_FIELDS = (
    "agent_id",
    "provider",
    "model",
    "runtime_profile_id",
    "account_group_id",
    "capability_profile_id",
    "permission_set_id",
    "assignment",
)
ROLE_INSTANCE_ARTIFACT_FIELDS = (
    "runtime_identity_id",
    "agent_artifact",
    "agent_file",
    "agent_brand",
)
CAPABILITY_COUPLED_FIELDS = (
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
)
CAPABILITY_POLICY_FIELDS = (
    "tools",
    "write_files",
    "invocation",
    "permission_grants",
    "subagents",
)
CAPABILITY_EVIDENCE_COPY_FIELDS = (
    "declared_capabilities",
    "observed_capabilities",
    "verified_capabilities",
    "observability",
)
ASSIGNMENT_CONCRETE_IDENTITY_FIELDS = (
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
)
ASSIGNMENT_ROLE_REQUIREMENT_FIELDS = (
    "required_capabilities",
    "permission_requirements",
    "independence",
    "dependency_requirements",
    "duties",
    "workflow_policy_refs",
)
ASSIGNMENT_LIVE_AVAILABILITY_FIELDS = (
    "availability",
    "quota",
    "load",
    "observation",
    "observation_digest",
    "probe_digest",
)
RELEASE_LEAK_KEYS = (
    "active",
    "bundle",
    "argv",
    "release",
)


def validation_result(document):
    try:
        result = global_config.validate_document(document)
    except ValueError as exc:
        if not hasattr(exc, "code"):
            raise
        return exc
    return result


def validation_code(document):
    result = validation_result(document)
    if isinstance(result, dict):
        return result["code"]
    if isinstance(result, ValueError):
        return result.code
    return result


def global_document(interpreter_document):
    return {
        "schema": "global-config-revision/1",
        "deployment_id": "agent-coop",
        "config_revision": 1,
        "supersedes": None,
        "interpreter": interpreter_document["interpreter"],
        "rejected_launchers": interpreter_document["rejected_launchers"],
        "runtime_identities": [],
        "runtime_profiles": [],
        "agent_capability_profiles": [],
        "permission_sets": [],
        "account_groups": [],
        "resource_policies": [],
        "selection_policies": [],
        "compatibility_policies": [],
        "degradation_policies": [],
        "release_rules": {},
        "workflow": {},
        "protected_roots": [],
    }


def override_placement(interpreter_factory, key):
    top = global_document(interpreter_factory())
    top[key] = "forbidden"
    declared = global_document(interpreter_factory())
    declared["runtime_identities"] = [{"declared_config": {key: "forbidden"}}]
    observed = global_document(interpreter_factory())
    observed["runtime_identities"] = [{"observed": {key: "forbidden"}}]
    invocation = global_document(interpreter_factory())
    invocation["permission_sets"] = [{"invocation": {key: "forbidden"}}]
    project_binding = {"schema": "project-binding/1", key: "forbidden"}
    attempt_pin = {"schema": "attempt-pin/2", key: "forbidden"}
    return (
        ("global-top", top),
        ("runtime-declared-config", declared),
        ("runtime-observed", observed),
        ("permission-invocation", invocation),
        ("project-binding", project_binding),
        ("attempt-pin", attempt_pin),
    )


def with_canonical_digest(payload):
    body = {key: value for key, value in payload.items() if key != "digest"}
    sealed = dict(body)
    sealed["digest"] = canonical_digest(body)
    return sealed


def _role_instance():
    return {
        "role_instance_id": "reviewer-1",
        "role_id": "reviewer",
        "duties": [],
        "required_capabilities": [],
        "permission_requirements": [],
        "independence": "independent",
        "dependency_requirements": {
            "upstream_role_instance_ids": [],
            "upstream_work_refs": [],
            "closure_rule": "unproven-output-downstream",
        },
        "workflow_policy_refs": [],
    }


def role_spec(**overrides):
    document = {
        "schema": "project-role-spec-revision/1",
        "project_id": "agent-coop",
        "revision": 1,
        "supersedes": None,
        "role_instances": [_role_instance()],
    }
    document.update(overrides)
    return with_canonical_digest(document)


def role_spec_with_instance_field(field):
    document = role_spec()
    document["role_instances"][0][field] = "forbidden"
    return with_canonical_digest(document)


def capability_profile():
    return {
        "profile_id": "capability-1",
        "agent_id": "agent-1",
        "agent_version": "1",
        "eligible_runtime_profile_ids": [],
        "account_group_id": "account-group-1",
        "allowed_capability_kinds": [],
        "allowed_evidence_tiers": [],
        "evidence_policy_refs": [],
        "baseline_evidence_refs": [],
    }


def capability_document(interpreter_document, field):
    document = global_document(interpreter_document)
    profile = capability_profile()
    profile[field] = "forbidden"
    document["agent_capability_profiles"] = [profile]
    return document


def _assignment_entry():
    return {
        "role_instance_id": "reviewer-1",
        "selection_policy_id": "selection-1",
        "allowed_constraint_refs": {
            "compatibility_policy_ids": [],
            "permission_set_ids": [],
            "account_group_ids": [],
            "resource_policy_ids": [],
        },
    }


def assignment(**overrides):
    document = {
        "schema": "assignment-revision/1",
        "assignment_id": "assignment-1",
        "revision": 1,
        "supersedes": None,
        "project_id": "agent-coop",
        "global_config_digest": "a" * 64,
        "role_spec_digest": "b" * 64,
        "entries": [_assignment_entry()],
        "review_refs": [],
        "acceptance_refs": [],
    }
    document.update(overrides)
    return with_canonical_digest(document)


def assignment_with_entry_field(field):
    document = assignment()
    document["entries"][0][field] = "forbidden"
    return with_canonical_digest(document)


def reject_without_release_keys(test_case, document, code):
    result = validation_result(document)
    if isinstance(result, dict):
        observed = result["code"]
        payload = result
    else:
        observed = result.code
        payload = vars(result)
    test_case.assertEqual(observed, code)
    for key in RELEASE_LEAK_KEYS:
        test_case.assertNotIn(key, payload)


# repair13 §9.4：runtime identity 与 runtime profile 的冻结形状。
IDENTITY_COMMON_KEYS = (
    "id",
    "runtime",
    "version",
    "identity_status",
    "invocation_verified",
)
LAUNCHABLE_ARTIFACTS = (
    "executable",
    "entry",
    "package",
    "config",
    "agent_artifact",
)
ARTIFACT_ENTRY_KEYS = (
    "path",
    "sha256",
)
DECLARED_CONFIG_KEYS = (
    "path",
    "sha256",
    "provider",
    "underlying_model",
    "cli_version",
)
OBSERVED_FIELDS = (
    "provider",
    "underlying_model",
    "cli_version",
)
RUNTIME_PROFILE_KEYS = (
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
)
HANDSHAKE_POLICY_KEYS = (
    "required_observed_fields",
    "unobservable_fields",
    "evidence_source",
)
VALID_EVIDENCE_SOURCE = "adapter-observed"


def _digest(label):
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _artifact(name):
    return {
        "path": "D:/runtime/" + name,
        "sha256": _digest("runtime-artifact:" + name),
    }


def _identity_common(identity_id, identity_status, invocation_verified):
    return {
        "id": identity_id,
        "runtime": "codebuddy",
        "version": "1",
        "identity_status": identity_status,
        "invocation_verified": invocation_verified,
    }


def _declared_config():
    return {
        "path": "D:/runtime/declared_config",
        "sha256": _digest("runtime-artifact:declared_config"),
        "provider": "deepseek",
        "underlying_model": "deepseek-v4-pro",
        "cli_version": "1",
    }


def _partial_observed():
    return {
        "provider": "deepseek",
        "underlying_model": "unknown",
        "cli_version": "unknown",
    }


def _unobservable_observed():
    return {field: "unknown" for field in OBSERVED_FIELDS}


def launchable_identity():
    """五个工件各含 path 与 sha256 的 launchable identity。"""
    identity = _identity_common("runtime-launchable", "launchable", True)
    for name in LAUNCHABLE_ARTIFACTS:
        identity[name] = _artifact(name)
    return identity


def partial_identity():
    """仅有 declared_config、observed 与 declared_model 的 partial identity。"""
    identity = _identity_common("runtime-partial", "partial", False)
    identity["declared_config"] = _declared_config()
    identity["observed"] = _partial_observed()
    identity["declared_model"] = "deepseek-v4-pro"
    return identity


def unobservable_identity():
    """observed 各值均为字符串 unknown 的 unobservable identity。"""
    identity = _identity_common("runtime-unobservable", "unobservable", False)
    identity["declared_model"] = "deepseek-v4-pro"
    identity["observed"] = _unobservable_observed()
    return identity


def handshake_policy():
    """键正好为 required_observed_fields、unobservable_fields、evidence_source。"""
    return {
        "required_observed_fields": ["provider", "cli_version"],
        "unobservable_fields": ["underlying_model"],
        "evidence_source": VALID_EVIDENCE_SOURCE,
    }


def runtime_profile():
    """绑定 launchable identity 的 runtime profile；model_source 固定为 profile-model。"""
    return {
        "id": "runtime-profile-1",
        "runtime_identity_id": "runtime-launchable",
        "provider": "deepseek",
        "runtime": "codebuddy",
        "model": "deepseek-v4-pro",
        "model_parameter": {
            "status": "supported",
            "flag": "--model",
            "phase1": "implemented",
        },
        "model_source": "profile-model",
        "env": {},
        "cwd_policy": "binding-workspace-root",
        "handshake_policy": handshake_policy(),
    }


def with_runtime_identity(interpreter_document, identity):
    document = global_document(interpreter_document)
    document["runtime_identities"] = [identity]
    return document


def with_runtime_profile(interpreter_document, profile):
    document = global_document(interpreter_document)
    document["runtime_profiles"] = [profile]
    return document
