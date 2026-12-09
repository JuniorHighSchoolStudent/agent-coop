"""PCP-1 T3：身份只取 pin，展开只取 bundle，不读 Store、环境或 latest。"""

from agent_coop.authority_guard import ConfigError
from agent_coop.profile_launch_contracts import OVERRIDE_KEYS, root_shape_code
from agent_coop.profile_launch_roots import workspace_allowed
from agent_coop.profile_launch_pin import (
    ARTIFACT_NAMES,
    CANDIDATE_KEYS,
    artifact_names_code,
    open_attempt_pin,
    pin_shape_code,
    pin_value_code,
)
from agent_coop.profile_launch_policy import (
    candidate_admissible,
    resolve_assignment,
    validate_admitted_bundle,
)
from agent_coop.store import canonical_digest

_SCHEMA_BUNDLE = "admitted-binding-bundle/1"
_SCHEMA_ROOT = "execution-root-ref/1"
_SCHEMA_PROFILE = "resolved-launch-profile/1"
_POLICY_SURFACE = frozenset((
    "tools", "write_files", "invocation", "permission_grants", "subagents",
))
_BUNDLE_COPIED = (
    "store_identity", "store_revision", "project_id", "binding_digest",
    "global_config_digest", "role_spec_digest", "assignment_digest",
)
_PIN_COPIED = ("attempt_id", "trusted_observation_set_digest", "selection_decision_digest")
_HEX = "0123456789abcdef"
_MISMATCH_CODES = {
    "provider": "actual_runtime_mismatch",
    "runtime": "actual_runtime_mismatch",
    "runtime_profile_id": "actual_profile_mismatch",
    "model": "actual_model_mismatch",
    "tools": "actual_tools_mismatch",
    "permission": "actual_permission_mismatch",
    "permission_set_id": "actual_permission_mismatch",
    "interpreter": "actual_interpreter_mismatch",
}


def _fail(code):
    raise ConfigError(code)


def _by_id(items, key, value):
    for item in items or ():
        if isinstance(item, dict) and item.get(key) == value:
            return item
    return None


def _open(body, schema, message):
    """非对象，或 schema 键存在但值不对，保持 TypeError。缺 schema 留给精确键。"""
    if not isinstance(body, dict):
        raise TypeError(message)
    if "schema" in body and body.get("schema") != schema:
        raise TypeError(message)


def _fail_if(code):
    if code is not None:
        _fail(code)


def _admission_code(bundle):
    if any(bundle.get(key) is None for key in _BUNDLE_COPIED):
        return "admission_provenance_invalid"
    identity = bundle.get("store_identity")
    if identity != "registered-coordination-root":
        # 仅额外准入既有 C1 opaque 形状 store: + 32 小写 hex；其余形状仍拒绝。
        valid = (isinstance(identity, str)
                 and len(identity) == 38
                 and identity.startswith("store:")
                 and all(char in _HEX for char in identity[6:]))
        if not valid:
            return "admission_provenance_invalid"
    return None


def _gate_inputs(bundle, pin):
    """非对象/schema 为 TypeError。pin 十九键后立即做完整 bundle 门。"""
    _open(bundle, _SCHEMA_BUNDLE, "admitted_bundle must be an admitted-binding-bundle/1")
    open_attempt_pin(pin)
    _fail_if(pin_shape_code(pin))
    verdict = validate_admitted_bundle(bundle)
    if verdict.get("decision") != "match":
        _fail(verdict.get("code"))
    _fail_if(_admission_code(bundle))
    _fail_if(artifact_names_code(pin))
    _fail_if(pin_value_code(bundle, pin))


def _bound_policy(bundle, pin):
    resolved = resolve_assignment(bundle, pin.get("role_instance_id"))
    if resolved.get("decision") == "reject":
        _fail(resolved.get("code"))
    same_policy = pin.get("selection_policy_id") == resolved.get("selection_policy_id")
    same_digest = pin.get("selection_policy_digest") == resolved.get("selection_policy_digest")
    if not same_policy or not same_digest:
        _fail("config_authority_inconsistent")


def _seat(bundle, pin, candidate, config):
    found = _by_id(config.get("runtime_profiles"), "id", candidate.get("runtime_profile_id"))
    if found is None:
        _fail("candidate_not_admitted")
    model = found.get("model")
    if not isinstance(model, str) or model == "":
        _fail("model_required")
    parameter = found.get("model_parameter")
    status = parameter.get("status") if isinstance(parameter, dict) else None
    if status == "unobservable":
        _fail("model_parameter_unobservable")
    if status != "supported":
        _fail("model_parameter_unsupported")
    role = _by_id(
        (bundle.get("role_spec") or {}).get("role_instances"),
        "role_instance_id",
        pin.get("role_instance_id"),
    )
    capability = _by_id(
        config.get("agent_capability_profiles"),
        "profile_id",
        candidate.get("capability_profile_id"),
    )
    if role is None or capability is None:
        _fail("candidate_not_admitted")
    leaked = _POLICY_SURFACE.intersection(role) or _POLICY_SURFACE.intersection(capability)
    if leaked:
        _fail("dispatcher_profile_forbidden")
    entries = (bundle.get("assignment") or {}).get("entries") or ()
    role_id = pin.get("role_instance_id")
    if _by_id(entries, "role_instance_id", role_id) is None:
        _fail("candidate_not_admitted")
    _bound_policy(bundle, pin)
    return found


def _launchable(bundle, pin, candidate):
    identity = _by_id(
        bundle["global_config"].get("runtime_identities"),
        "id",
        candidate.get("runtime_identity_id"),
    )
    if identity is None or identity.get("identity_status") != "launchable":
        _fail("identity_unproven")
    if identity.get("invocation_verified") is not True:
        _fail("identity_unproven")
    digests = pin.get("artifact_digests")
    if not isinstance(digests, dict) or set(digests) != set(ARTIFACT_NAMES):
        _fail("identity_unproven")
    for name in ARTIFACT_NAMES:
        artifact = identity.get(name)
        pinned = digests.get(name)
        if not isinstance(artifact, dict) or set(artifact) != {"path", "sha256"}:
            _fail("identity_unproven")
        digest = artifact.get("sha256")
        path = artifact.get("path")
        hex_ok = isinstance(digest, str) and len(digest) == 64
        hex_ok = hex_ok and all(char in _HEX for char in digest)
        if pinned != artifact or not hex_ok or not isinstance(path, str) or path == "":
            _fail("identity_unproven")
    return identity


def _reject_partial(config, runtime, candidate):
    identity_id = candidate.get("runtime_identity_id")
    if runtime.get("runtime_identity_id") != identity_id:
        return
    identity = _by_id(config.get("runtime_identities"), "id", identity_id)
    if isinstance(identity, dict) and identity.get("identity_status") == "partial":
        _fail("identity_unproven")


def _profile_body(bundle, pin, candidate, config, runtime, cwd):
    identity = _launchable(bundle, pin, candidate)
    permission = _by_id(config.get("permission_sets"), "id", candidate.get("permission_set_id"))
    if permission is None:
        _fail("candidate_not_admitted")
    invocation = permission["invocation"]
    if invocation is None:
        argv = [config["interpreter"]["executable"]]
    else:
        argv = [invocation["executable"]] + list(invocation["argv"])
    parameter = runtime["model_parameter"]
    pinned = pin["artifact_digests"]
    body = {"schema": _SCHEMA_PROFILE}
    for key in _BUNDLE_COPIED:
        body[key] = bundle[key]
    for key in _PIN_COPIED:
        body[key] = pin[key]
    body["role_instance_id"] = pin["role_instance_id"]
    for key in CANDIDATE_KEYS:
        body[key] = candidate[key]
    body["model_parameter_status"] = parameter["status"]
    body["argv"] = argv + [parameter["flag"], runtime["model"]]
    body["env"] = dict(runtime.get("env") or {})
    body["cwd"] = cwd
    body["tools"] = list(permission.get("tools") or ())
    body["interpreter"] = config.get("interpreter")
    body["agent_artifact"] = dict(identity["agent_artifact"])
    body["artifact_digests"] = {name: dict(pinned[name]) for name in ARTIFACT_NAMES}
    body["handshake_policy"] = runtime.get("handshake_policy")
    return body


def compile_launch(admitted_bundle, attempt_binding, execution_root_ref):
    _open(execution_root_ref, _SCHEMA_ROOT, "execution_root_ref must be an execution-root-ref/1")
    _gate_inputs(admitted_bundle, attempt_binding)
    _fail_if(root_shape_code(execution_root_ref))
    candidate = attempt_binding["candidate_identity"]
    config = admitted_bundle["global_config"]
    runtime = _seat(admitted_bundle, attempt_binding, candidate, config)
    _reject_partial(config, runtime, candidate)
    _launchable(admitted_bundle, attempt_binding, candidate)
    verdict = candidate_admissible(
        admitted_bundle,
        execution_root_ref,
        attempt_binding["role_instance_id"],
        candidate,
    )
    if verdict.get("decision") != "match":
        _fail(verdict.get("code"))
    body = _profile_body(
        admitted_bundle,
        attempt_binding,
        candidate,
        config,
        runtime,
        execution_root_ref.get("workspace_root"),
    )
    body["profile_digest"] = canonical_digest(body)
    return body


def _expected_matches(bundle, pin, expected, candidate, config, runtime):
    if not isinstance(expected, dict) or expected.get("schema") != _SCHEMA_PROFILE:
        _fail("handshake_expected_profile_mismatch")
    naked = {key: value for key, value in expected.items() if key != "profile_digest"}
    if canonical_digest(naked) != expected.get("profile_digest"):
        _fail("resolved_profile_digest_mismatch")
    binding = bundle.get("project_binding") if isinstance(bundle, dict) else None
    if not workspace_allowed(expected.get("cwd"), binding):
        _fail("handshake_expected_profile_mismatch")
    rebuilt = _profile_body(bundle, pin, candidate, config, runtime, expected.get("cwd"))
    rebuilt["profile_digest"] = canonical_digest(rebuilt)
    if rebuilt != expected:
        _fail("handshake_expected_profile_mismatch")


def assess_handshake(admitted_bundle, attempt_binding, expected, actual, /):
    _gate_inputs(admitted_bundle, attempt_binding)
    candidate = attempt_binding["candidate_identity"]
    config = admitted_bundle["global_config"]
    runtime = _seat(admitted_bundle, attempt_binding, candidate, config)
    _reject_partial(config, runtime, candidate)
    _expected_matches(admitted_bundle, attempt_binding, expected, candidate, config, runtime)
    if not isinstance(actual, dict):
        _fail("type_invalid")
    blocked = _observed_block(expected, actual)
    if blocked is not None:
        return blocked
    policy = expected.get("handshake_policy") or {}
    for field in policy.get("unobservable_fields") or ():
        forged = actual.get(field + "_verified") is True
        present = field in actual and actual[field] != "unknown"
        if forged or present:
            return {"decision": "reject", "code": "model_unobservable_not_verified"}
    if policy.get("unobservable_fields"):
        return {
            "decision": "held",
            "code": "handshake_unobservable_pending",
            "actual_model_verified": False,
        }
    return {"decision": "verified", "code": "handshake_verified"}


def _observed_block(expected, actual):
    """缺 required 字段保持 local_block。有 pinned 对照才按既有谱系比较。"""
    policy = expected.get("handshake_policy") or {}
    for field in policy.get("required_observed_fields") or ():
        if field not in actual or actual[field] is None:
            return {
                "decision": "local_block",
                "code": "handshake_required_observed_missing",
                "missing_field": field,
            }
        if field not in expected or actual[field] == expected[field]:
            continue
        code = _MISMATCH_CODES.get(field, "handshake_expected_profile_mismatch")
        return {"decision": "reject", "code": code}
    return None


def reject_caller_overrides(fields):
    if not isinstance(fields, dict):
        raise TypeError("fields must be a dict")
    for key in fields:
        if key in OVERRIDE_KEYS:
            return {"decision": "reject", "code": "override_forbidden", "key": key}
    return {"decision": "accept", "code": "no_caller_override"}
