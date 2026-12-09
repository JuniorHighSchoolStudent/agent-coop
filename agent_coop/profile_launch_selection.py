"""PCP-1：纯选择快照。只读已准入 bundle 与调用者给出的观察集。

evidence_required 匹配只在 profile_launch_evidence。本模块不写 Store，不读墙钟。
"""

from agent_coop.profile_launch_evidence import evidence_exclusion_code, snapshot_integrity_code
from agent_coop.profile_launch_policy import durable_eligibility_code, validate_admitted_bundle
from agent_coop.store import canonical_digest

_SUBJECT_KINDS = frozenset({"work_ref", "package"})
_TRIGGER_KINDS = frozenset({
    "probe",
    "policy-or-binding-activation",
    "product-selector-failed",
})
_REF_KEYS = (
    "observation_digest",
    "probe_digest",
    "observed_subject_identity_digest",
    "capability_evidence_refs",
    "expires_at",
)


def _reject(code):
    return {"decision": "reject", "code": code}


def _by_id(items, key, value):
    for item in items or ():
        if isinstance(item, dict) and item.get(key) == value:
            return item
    return None


def _input_code(current, snapshot):
    if not isinstance(current, dict) or not isinstance(snapshot, dict):
        return "reevaluation_subject_missing"
    kind = current.get("subject_kind")
    work_id = current.get("work_ref_or_package_id")
    if not isinstance(kind, str) or not isinstance(work_id, str) or work_id == "":
        return "reevaluation_subject_missing"
    if kind not in _SUBJECT_KINDS:
        return "reevaluation_subject_invalid"
    if snapshot.get("trigger_kind") not in _TRIGGER_KINDS:
        return "reevaluation_trigger_missing"
    if not isinstance(snapshot.get("trigger_digest"), str) or snapshot.get("trigger_digest") == "":
        return "reevaluation_trigger_missing"
    return None


def _identity(capability, runtime, permission_id):
    return {
        "capability_profile_id": capability.get("profile_id"),
        "runtime_identity_id": runtime.get("runtime_identity_id"),
        "runtime_profile_id": runtime.get("id"),
        "provider": runtime.get("provider"),
        "runtime": runtime.get("runtime"),
        "model": runtime.get("model"),
        "permission_set_id": permission_id,
        "account_group_id": capability.get("account_group_id"),
    }


def _candidates(bundle, role_instance_id):
    config = bundle["global_config"]
    entry = _by_id(bundle["assignment"].get("entries"), "role_instance_id", role_instance_id)
    refs = (entry or {}).get("allowed_constraint_refs") or {}
    found = []
    for capability in config.get("agent_capability_profiles") or ():
        for runtime_id in capability.get("eligible_runtime_profile_ids") or ():
            runtime = _by_id(config.get("runtime_profiles"), "id", runtime_id)
            if runtime is None:
                continue
            for permission_id in refs.get("permission_set_ids") or ():
                found.append(_identity(capability, runtime, permission_id))
    return found


def _expired(expires_at, recorded_at):
    if expires_at is None:
        return False
    if not isinstance(expires_at, str) or not isinstance(recorded_at, str):
        return True
    return expires_at <= recorded_at


def _observation_code(snapshot, identity, observation, policy):
    if observation.get("trust") != "store-admitted":
        return "observation_untrusted"
    if _expired(observation.get("expires_at"), snapshot.get("recorded_at")):
        return "observation_stale"
    evidence = evidence_exclusion_code(snapshot, identity, observation, policy)
    if evidence is not None:
        return evidence
    if observation.get("availability") != "available":
        return "candidate_unavailable"
    if (observation.get("quota") or {}).get("exhausted") is True:
        return "quota_exhausted"
    if (observation.get("resources") or {}).get("satisfied") is not True:
        return "resource_ineligible"
    if (observation.get("handshake") or {}).get("status") != "passed":
        return "handshake_failed"
    if (observation.get("session_independence") or {}).get("conflict") is True:
        return "independence_conflict"
    return None


def _live_code(snapshot, identity, digest, policy):
    matched = [
        item for item in snapshot.get("observations") or ()
        if isinstance(item, dict) and item.get("observed_subject_identity_digest") == digest
    ]
    matched.sort(key=lambda item: item.get("observation_digest") or "")
    if not matched:
        return "capability_insufficient"
    codes = [_observation_code(snapshot, identity, item, policy) for item in matched]
    return next((code for code in codes if code is None), codes[0])


def _rank(policy, identity):
    rules = (policy or {}).get("eligibility_rules") or {}
    for item in rules.get("preference_order") or ():
        if item.get("runtime_profile_id") == identity["runtime_profile_id"]:
            return (item.get("rank"), identity["runtime_profile_id"])
    return (10**9, identity["runtime_profile_id"])


def _classify(bundle, role_instance_id, snapshot):
    policy = _policy_for_role(bundle, role_instance_id)
    eligible = []
    exclusions = []
    for identity in _candidates(bundle, role_instance_id):
        digest = canonical_digest(identity)
        code = durable_eligibility_code(bundle, role_instance_id, identity)
        if code is not None:
            exclusions.append({"candidate_identity_digest": digest, "code": code})
            continue
        code = _live_code(snapshot, identity, digest, policy)
        if code is not None:
            exclusions.append({"candidate_identity_digest": digest, "code": code})
            continue
        eligible.append(identity)
    exclusions.sort(key=lambda item: item["candidate_identity_digest"])
    eligible.sort(key=lambda identity: _rank(policy, identity))
    return eligible, exclusions


def _policy_for_role(bundle, role_instance_id):
    entry = _by_id(
        (bundle.get("assignment") or {}).get("entries"),
        "role_instance_id",
        role_instance_id,
    )
    policy_id = None if entry is None else entry.get("selection_policy_id")
    return _by_id((bundle.get("global_config") or {}).get("selection_policies"), "id", policy_id)


def _set_digest(snapshot):
    rows = []
    recorded_at = snapshot.get("recorded_at")
    for item in snapshot.get("observations") or ():
        if not isinstance(item, dict) or item.get("trust") != "store-admitted":
            continue
        if _expired(item.get("expires_at"), recorded_at):
            continue
        refs = sorted(
            item.get("capability_evidence_refs") or [],
            key=lambda ref: ref.get("evidence_id") or "",
        )
        rows.append({key: item.get(key) if key != "capability_evidence_refs" else refs for key in _REF_KEYS})
    rows.sort(key=lambda item: item["observation_digest"] or "")
    projected = {
        "trigger_kind": snapshot.get("trigger_kind"),
        "trigger_digest": snapshot.get("trigger_digest"),
        "observations": rows,
    }
    return canonical_digest(projected)


def _closure_digest(bundle, role_instance_id, current):
    role = _by_id(
        (bundle.get("role_spec") or {}).get("role_instances"),
        "role_instance_id",
        role_instance_id,
    )
    requirements = None if role is None else role.get("dependency_requirements")
    return canonical_digest({
        "role_instance_id": role_instance_id,
        "subject_kind": current["subject_kind"],
        "work_ref_or_package_id": current["work_ref_or_package_id"],
        "dependency_requirements": requirements,
    })


def _wait(bundle, role_instance_id, current):
    return {
        "scope_kind": "role-and-work-closure",
        "role_instance_id": role_instance_id,
        "subject_kind": current["subject_kind"],
        "work_ref_or_package_id": current["work_ref_or_package_id"],
        "dependency_closure_digest": _closure_digest(bundle, role_instance_id, current),
    }


def _preimage(bundle, role_instance_id, current, snapshot):
    return {
        "project_id": bundle.get("project_id"),
        "subject_kind": current["subject_kind"],
        "work_ref_or_package_id": current["work_ref_or_package_id"],
        "role_instance_id": role_instance_id,
        "config_digest": bundle.get("global_config_digest"),
        "binding_digest": bundle.get("binding_digest"),
        "role_spec_digest": bundle.get("role_spec_digest"),
        "selection_policy_digest": canonical_digest(_policy_for_role(bundle, role_instance_id)),
        "trusted_observation_set_digest": _set_digest(snapshot),
    }


def _decision(bundle, role_instance_id, current, snapshot, eligible, exclusions):
    selected = "none"
    code = "no_eligible_candidate"
    scope = _wait(bundle, role_instance_id, current)
    if eligible:
        selected = canonical_digest(eligible[0])
        code = "candidate_selected"
        scope = "none"
    return {
        "schema": "selection-decision/1",
        "consumed_observation_reevaluation_key": canonical_digest(
            _preimage(bundle, role_instance_id, current, snapshot),
        ),
        "eligible_set_digest": canonical_digest(sorted(canonical_digest(item) for item in eligible)),
        "selected_candidate_digest": selected,
        "decision_code": code,
        "local_wait_scope": scope,
        "exclusions": exclusions,
    }


def evaluate_selection_snapshot(admitted_bundle, role_instance_id, subject, trusted_observation_set):
    """按封闭资格与观察快照给出一份 selection-decision/1。不写 Store，不读墙钟。

    先失败关闭校验 bundle。T4a 没有执行根，根门闩只留在 candidate 与 compile。
    """
    verdict = validate_admitted_bundle(admitted_bundle)
    if verdict.get("decision") != "match":
        return verdict
    code = _input_code(subject, trusted_observation_set)
    if code is not None:
        return _reject(code)
    code = snapshot_integrity_code(trusted_observation_set)
    if code is not None:
        return _reject(code)
    eligible, exclusions = _classify(admitted_bundle, role_instance_id, trusted_observation_set)
    return _decision(
        admitted_bundle,
        role_instance_id,
        subject,
        trusted_observation_set,
        eligible,
        exclusions,
    )
