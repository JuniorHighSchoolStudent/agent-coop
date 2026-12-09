"""PCP-1：assignment 政策解析与候选资格的纯函数。

只读已准入 bundle 内的 role、assignment 与 policy。不读 Store、环境、观察或会话。
"""

from agent_coop.profile_launch_contracts import admitted_bundle_code, root_shape_code
from agent_coop.profile_launch_roots import execution_path_code
from agent_coop.store import canonical_digest

_IDENTITY_KEYS = frozenset({
    "capability_profile_id",
    "runtime_identity_id",
    "runtime_profile_id",
    "provider",
    "runtime",
    "model",
    "permission_set_id",
    "account_group_id",
})
_ROOT_KINDS = frozenset({"project-workspace", "registered-read-root"})


def _reject(code):
    return {"decision": "reject", "code": code}


def _by_id(items, key, value):
    for item in items or ():
        if isinstance(item, dict) and item.get(key) == value:
            return item
    return None


def validate_admitted_bundle(admitted_bundle):
    """只证明 bundle 内部一致：不证明 Store provenance。"""
    code = admitted_bundle_code(admitted_bundle)
    if code is not None:
        return _reject(code)
    return {"decision": "match", "code": "admitted_bundle_consistent"}


def _binding_body(bundle):
    """只读 bundle.project_binding。不接受 binding 别名，也不编造根。"""
    body = bundle.get("project_binding") if isinstance(bundle, dict) else None
    return body if isinstance(body, dict) else None


def _execution_root_code(bundle, root):
    shape = root_shape_code(root)
    if shape is not None:
        return shape
    kind = root.get("root_kind")
    if kind not in _ROOT_KINDS:
        return "execution_root_kind_unknown"
    if kind == "project-workspace" and root.get("root_ref") is not None:
        return "execution_root_ref_invalid"
    code = execution_path_code(kind, root, _binding_body(bundle))
    if code is not None:
        return code
    if root.get("binding_digest") != bundle.get("binding_digest"):
        return "execution_binding_digest_mismatch"
    return None


def _require_identity(candidate_identity):
    if not isinstance(candidate_identity, dict) or set(candidate_identity) != _IDENTITY_KEYS:
        raise TypeError("candidate_identity must be an 8-key object")
    if any(not isinstance(value, str) for value in candidate_identity.values()):
        raise TypeError("candidate_identity must be an 8-key object")


def _seat(bundle, role_instance_id):
    assignment = bundle["assignment"]
    entry = _by_id(assignment.get("entries"), "role_instance_id", role_instance_id)
    role = _by_id(bundle["role_spec"].get("role_instances"), "role_instance_id", role_instance_id)
    return entry, role


def _not_admitted(config, identity, entry):
    capability = _by_id(
        config.get("agent_capability_profiles"), "profile_id", identity["capability_profile_id"],
    )
    runtime = _by_id(config.get("runtime_profiles"), "id", identity["runtime_profile_id"])
    policy = _by_id(config.get("selection_policies"), "id", entry.get("selection_policy_id"))
    if capability is None or runtime is None or policy is None:
        return True
    aligned = (
        runtime.get("runtime_identity_id") == identity["runtime_identity_id"]
        and runtime.get("provider") == identity["provider"]
        and runtime.get("runtime") == identity["runtime"]
        and runtime.get("model") == identity["model"]
    )
    if not aligned:
        return True
    return _compatibility_miss(config, identity, entry)


def _compatibility_miss(config, identity, entry):
    refs = (entry.get("allowed_constraint_refs") or {}).get("compatibility_policy_ids") or []
    matched = False
    for policy_id in refs:
        policy = _by_id(config.get("compatibility_policies"), "id", policy_id)
        if policy is None:
            return True
        if policy.get("runtime_identity_id") == identity["runtime_identity_id"]:
            matched = True
    return not matched


def _rule_missing(role, policy):
    covered = {
        item.get("capability_kind")
        for item in policy.get("evidence_required") or ()
        if isinstance(item, dict)
    }
    return any(kind not in covered for kind in role.get("required_capabilities") or ())


def _kind_blocked(capability, role, policy_id):
    allowed = set(capability.get("allowed_capability_kinds") or ())
    required = role.get("required_capabilities") or ()
    if any(kind not in allowed for kind in required):
        return True
    return policy_id not in (capability.get("evidence_policy_refs") or ())


def _permission_blocked(config, role, identity, entry):
    refs = (entry.get("allowed_constraint_refs") or {}).get("permission_set_ids") or []
    permission_id = identity["permission_set_id"]
    permission = _by_id(config.get("permission_sets"), "id", permission_id)
    if permission_id not in refs or permission is None:
        return True
    requirements = set(role.get("permission_requirements") or ())
    grants = permission.get("permission_grants") or ()
    return any(grant not in requirements for grant in grants)


def _tier_blocked(config, capability):
    allowed = set(capability.get("allowed_evidence_tiers") or ())
    for policy_id in capability.get("evidence_policy_refs") or ():
        policy = _by_id(config.get("selection_policies"), "id", policy_id)
        if not isinstance(policy, dict):
            continue
        for item in policy.get("evidence_required") or ():
            if isinstance(item, dict) and item.get("required_tier") not in allowed:
                return True
    return False


def durable_eligibility_code(bundle, role_instance_id, identity):
    """耐久政策资格核。不读执行根、观察、环境或 Store。"""
    config = bundle["global_config"]
    entry, role = _seat(bundle, role_instance_id)
    if entry is None or role is None or _not_admitted(config, identity, entry):
        return "candidate_not_admitted"
    policy = _by_id(config.get("selection_policies"), "id", entry.get("selection_policy_id"))
    capability = _by_id(
        config.get("agent_capability_profiles"), "profile_id", identity["capability_profile_id"],
    )
    if _rule_missing(role, policy):
        return "capability_rule_missing"
    if _kind_blocked(capability, role, entry.get("selection_policy_id")):
        return "capability_kind_not_allowed"
    if _permission_blocked(config, role, identity, entry):
        return "permission_escalation"
    eligible = capability.get("eligible_runtime_profile_ids") or ()
    if identity["runtime_profile_id"] not in eligible:
        return "runtime_not_eligible"
    return _account_or_tier(config, capability, identity, entry)


def _account_or_tier(config, capability, identity, entry):
    refs = (entry.get("allowed_constraint_refs") or {}).get("account_group_ids") or []
    account = identity["account_group_id"]
    if account not in refs or capability.get("account_group_id") != account:
        return "account_ineligible"
    if _tier_blocked(config, capability):
        return "evidence_tier_not_allowed"
    return None


def _policy_binding(admitted_bundle, role_instance_id):
    entry, _role = _seat(admitted_bundle, role_instance_id)
    policy = _by_id(
        admitted_bundle["global_config"].get("selection_policies"),
        "id",
        entry["selection_policy_id"],
    )
    return {
        "role_instance_id": role_instance_id,
        "selection_policy_id": entry["selection_policy_id"],
        "selection_policy_digest": canonical_digest(policy),
        "allowed_constraint_refs": entry["allowed_constraint_refs"],
        "global_config_digest": admitted_bundle["global_config_digest"],
        "role_spec_digest": admitted_bundle["role_spec_digest"],
        "assignment_digest": admitted_bundle["assignment_digest"],
        "binding_digest": admitted_bundle["binding_digest"],
    }


def resolve_assignment(admitted_bundle, role_instance_id):
    """先过完整 admitted-bundle 门。失败只公开 decision 与 code。"""
    verdict = validate_admitted_bundle(admitted_bundle)
    if verdict.get("decision") != "match":
        return verdict
    return _policy_binding(admitted_bundle, role_instance_id)


def candidate_admissible(admitted_bundle, execution_root_ref, role_instance_id, candidate_identity):
    """先调用完整门。身份合格时，门失败先于执行根与耐久资格；畸形身份是 TypeError。"""
    verdict = validate_admitted_bundle(admitted_bundle)
    _require_identity(candidate_identity)
    if verdict.get("decision") != "match":
        return verdict
    root_code = _execution_root_code(admitted_bundle, execution_root_ref)
    if root_code is not None:
        return _reject(root_code)
    code = durable_eligibility_code(admitted_bundle, role_instance_id, candidate_identity)
    if code is not None:
        return _reject(code)
    return {"decision": "match", "code": "candidate_admissible"}
