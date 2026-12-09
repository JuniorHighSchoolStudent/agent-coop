"""PCP-1 T3A：选择快照与 attempt-pin/2 的纯内存工厂。

不读墙钟，不读 Store。摘要只经 profile_launch_bundle_fixtures.canonical_digest。
attempt_binding 只接受已经 candidate_selected 的 bundle，并只从该对象派生 pin。
"""
import copy

from tests.global_config_policy_fixtures import capability_evidence_body
from tests.profile_launch_bundle_fixtures import (
    ROLE_INSTANCE_ID,
    admitted_bundle,
    candidate_identity,
    canonical_digest,
)

RECORDED_AT = "2026-10-16T00:00:00Z"
EXPIRES_AT = "2026-10-17T00:00:00Z"
WORK_REF = "pcp1-t3-work"
EVIDENCE_ID = "evidence-content-review"


def _isolated(value):
    return copy.deepcopy(value)


def subject():
    """重评估主体。subject_kind 固定为 work_ref。"""
    return _isolated({
        "subject_kind": "work_ref",
        "work_ref_or_package_id": WORK_REF,
    })


def _declared_record():
    record = capability_evidence_body("declared")
    record["evidence_id"] = EVIDENCE_ID
    record["capability_kind"] = "content-review"
    record["scope"]["profile_id"] = "capability-1"
    record["observed_subject_identity_digest"] = None
    record["recorded_at"] = RECORDED_AT
    record["expires_at"] = None
    body = {key: value for key, value in record.items() if key != "record_digest"}
    body["record_digest"] = canonical_digest(body)
    return body


def _observation_digest(observation):
    addressed = {
        "probe_digest": observation["probe_digest"],
        "observed_subject_identity_digest": observation["observed_subject_identity_digest"],
        "capability_evidence_refs": observation["capability_evidence_refs"],
        "availability": observation["availability"],
        "quota": observation["quota"],
        "resources": observation["resources"],
        "handshake": observation["handshake"],
        "session_independence": observation["session_independence"],
        "expires_at": observation["expires_at"],
        "trust": observation["trust"],
        "failure_reason": observation["failure_reason"],
    }
    return canonical_digest(addressed)


def _observation(record, identity_digest, probe_digest):
    observation = {
        "schema": "availability-observation/1",
        "observation_id": "observation-1",
        "probe_digest": probe_digest,
        "observed_subject_identity_digest": identity_digest,
        "capability_evidence_refs": [{
            "evidence_id": record["evidence_id"],
            "record_digest": record["record_digest"],
        }],
        "availability": "available",
        "quota": {"remaining": 1, "unit": "calls", "exhausted": False},
        "resources": {"policy_id": "resource-1", "satisfied": True, "reason": "within-capacity"},
        "handshake": {"status": "passed", "evidence_digest": probe_digest},
        "session_independence": {
            "actor_id": "actor-reviewer-1",
            "session_id": "dispatch-session-1",
            "conflict": False,
        },
        "recorded_at": RECORDED_AT,
        "expires_at": EXPIRES_AT,
        "trust": "store-admitted",
        "failure_reason": None,
    }
    observation["observation_digest"] = _observation_digest(observation)
    return observation


def trusted_observation_set(identity=None):
    """已排序、store-admitted、未过期且资格字段合格的输入快照。"""
    current = candidate_identity() if identity is None else identity
    identity_digest = canonical_digest(current)
    probe_digest = canonical_digest({"probe_id": "pcp1-t3-probe"})
    record = _declared_record()
    observation = _observation(record, identity_digest, probe_digest)
    observations = sorted([observation], key=lambda item: item["observation_digest"])
    return _isolated({
        "trigger_kind": "probe",
        "trigger_digest": probe_digest,
        "recorded_at": RECORDED_AT,
        "capability_evidence_records": [record],
        "observations": observations,
    })


def trusted_observation_set_projection(snapshot):
    observations = []
    for item in snapshot["observations"]:
        refs = sorted(item["capability_evidence_refs"], key=lambda ref: ref["evidence_id"])
        observations.append({
            "observation_digest": item["observation_digest"],
            "probe_digest": item["probe_digest"],
            "observed_subject_identity_digest": item["observed_subject_identity_digest"],
            "capability_evidence_refs": refs,
            "expires_at": item["expires_at"],
        })
    observations.sort(key=lambda item: item["observation_digest"])
    return {
        "trigger_kind": snapshot["trigger_kind"],
        "trigger_digest": snapshot["trigger_digest"],
        "observations": observations,
    }


def trusted_observation_set_digest(snapshot):
    return canonical_digest(trusted_observation_set_projection(snapshot))


def _policy_for(bundle):
    """返回 assignment entry 引用的那一条 selection policy。"""
    policies = bundle["global_config"]["selection_policies"]
    policy_id = bundle["assignment"]["entries"][0]["selection_policy_id"]
    for policy in policies:
        if policy.get("id") == policy_id:
            return policy
    raise KeyError(policy_id)


def _policy_digest(bundle):
    return canonical_digest(_policy_for(bundle))


def _reevaluation_key(bundle, observation_set):
    current = subject()
    preimage = {
        "project_id": bundle["project_id"],
        "subject_kind": current["subject_kind"],
        "work_ref_or_package_id": current["work_ref_or_package_id"],
        "role_instance_id": ROLE_INSTANCE_ID,
        "config_digest": bundle["global_config_digest"],
        "binding_digest": bundle["binding_digest"],
        "role_spec_digest": bundle["role_spec_digest"],
        "selection_policy_digest": _policy_digest(bundle),
        "trusted_observation_set_digest": trusted_observation_set_digest(observation_set),
    }
    return canonical_digest(preimage)


def _selection_decision_digest(bundle, observation_set, identity):
    identity_digest = canonical_digest(identity)
    decision = {
        "schema": "selection-decision/1",
        "consumed_observation_reevaluation_key": _reevaluation_key(bundle, observation_set),
        "eligible_set_digest": canonical_digest([identity_digest]),
        "selected_candidate_digest": identity_digest,
        "decision_code": "candidate_selected",
        "local_wait_scope": "none",
        "exclusions": [],
    }
    return canonical_digest(decision), decision["consumed_observation_reevaluation_key"]


def _manual_dispatch_digest():
    record = {
        "schema": "manual-dispatch-record/1",
        "record_id": "manual-dispatch-1",
        "project_id": "agent-coop",
        "role_instance_id": ROLE_INSTANCE_ID,
        "subject_kind": "work_ref",
        "work_ref_or_package_id": WORK_REF,
        "actor_id": "integrator-1",
        "reason": "manual-bootstrap",
        "recorded_at": RECORDED_AT,
        "proves_automated_claim": False,
        "proves_automated_lease": False,
        "evidence_category": "manual_bootstrap",
    }
    return "manual-dispatch-1", canonical_digest(record)


def _pinned_runtime_identity(bundle):
    """按 runtime profile 点名的 identity 取工件，不用另一条身份顶替。"""
    config = bundle["global_config"]
    identity_id = config["runtime_profiles"][0]["runtime_identity_id"]
    for identity in config["runtime_identities"]:
        if isinstance(identity, dict) and identity.get("id") == identity_id:
            return identity
    return {}


def _artifact_digests(bundle):
    identity = _pinned_runtime_identity(bundle)
    names = ("executable", "entry", "package", "config", "agent_artifact")
    return {
        name: _isolated(identity[name])
        for name in names
        if isinstance(identity.get(name), dict)
    }


def _pin_identity(bundle):
    """从同一 bundle 的画像、runtime 与许可登记派生候选身份。"""
    config = bundle["global_config"]
    capability = config["agent_capability_profiles"][0]
    runtime = config["runtime_profiles"][0]
    return {
        "capability_profile_id": capability["profile_id"],
        "runtime_identity_id": runtime["runtime_identity_id"],
        "runtime_profile_id": runtime["id"],
        "provider": runtime["provider"],
        "runtime": runtime["runtime"],
        "model": runtime["model"],
        "permission_set_id": config["permission_sets"][0]["id"],
        "account_group_id": capability["account_group_id"],
    }


def _dispatch_provenance(record_id, record_digest):
    return {
        "mode": "manual_bootstrap",
        "claim_id": None,
        "lease_epoch": None,
        "manual_dispatch_record_id": record_id,
        "manual_dispatch_record_digest": record_digest,
    }


def attempt_binding(bundle=None):
    """派生 attempt-pin/2。前置条件：bundle 必须已是 candidate_selected。

    本函数不做候选选择，不能用于任意重封结果。缺省用已准入 bundle；传入时只读该对象。
    """
    if bundle is None:
        bundle = admitted_bundle()
    identity = _pin_identity(bundle)
    observation_set = trusted_observation_set(identity)
    decision_digest, reevaluation_key = _selection_decision_digest(
        bundle, observation_set, identity,
    )
    record_id, record_digest = _manual_dispatch_digest()
    policy = _policy_for(bundle)
    return _isolated({
        "schema": "attempt-pin/2",
        "attempt_id": "attempt-1",
        "project_id": bundle["project_id"],
        "role_instance_id": ROLE_INSTANCE_ID,
        "config_revision": bundle["global_config"]["config_revision"],
        "config_digest": bundle["global_config_digest"],
        "binding_digest": bundle["binding_digest"],
        "role_spec_digest": bundle["role_spec_digest"],
        "assignment_digest": bundle["assignment_digest"],
        "selection_policy_id": policy["id"],
        "selection_policy_digest": canonical_digest(policy),
        "trusted_observation_set_digest": trusted_observation_set_digest(observation_set),
        "consumed_observation_reevaluation_key": reevaluation_key,
        "selection_decision_digest": decision_digest,
        "candidate_identity": identity,
        "artifact_digests": _artifact_digests(bundle),
        "dispatch_provenance": _dispatch_provenance(record_id, record_digest),
        "session": {
            "dispatch_session_id": "dispatch-session-1",
            "runtime_session_id": "unknown",
        },
        "evidence_category": "manual_bootstrap",
    })
