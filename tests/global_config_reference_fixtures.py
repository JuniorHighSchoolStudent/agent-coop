"""全局配置基线引用与验收证据的形状夹具。"""

from tests.global_config_contract_fixtures import (
    assignment,
    capability_profile,
    global_document,
    interpreter_document,
    role_spec,
)

ACCEPTANCE_EVIDENCE_KEYS = (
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
)


def baseline_reference():
    """最小基线证据引用。"""
    return {"evidence_id": "evidence-1", "record_digest": "a" * 64}


def global_with_baseline_reference(reference=None):
    """带单条基线证据引用的全局配置。"""
    if reference is None:
        reference = baseline_reference()
    document = global_document(interpreter_document())
    profile = capability_profile()
    profile["allowed_evidence_tiers"] = ["declared"]
    profile["baseline_evidence_refs"] = [reference]
    document["agent_capability_profiles"] = [profile]
    return document


def acceptance_evidence():
    """形状完整的验收证据，不表示已接收。"""
    assignment_digest = "b" * 64
    return {
        "schema": "acceptance-evidence/1",
        "evidence_id": "evidence-1",
        "project_id": "agent-coop",
        "assignment_digest": assignment_digest,
        "acceptor_role_instance_id": "reviewer-1",
        "authority_source": "release_rules.accept",
        "independence_input": [],
        "binding_algorithm": "sha256-digest-binding",
        "binding_payload": assignment_digest,
        "issued_at": "2026-10-16T00:00:00Z",
        "revoked": False,
        "stale": False,
    }


def configuration_set_inputs(global_config):
    """只为形状失败优先级提供输入，不伪造已接收结论。"""
    return (global_config, role_spec(), assignment(), [acceptance_evidence()])
