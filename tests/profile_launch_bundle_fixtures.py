"""PCP-1 T3A：已准入 bundle 的纯内存工厂。

对象每次返回前 deepcopy。摘要只调用 store.canonical_digest。
本模块不表示产品接收。
"""
import copy

from agent_coop.store import canonical_digest as store_canonical_digest

from tests.global_config_contract_fixtures import (
    assignment,
    capability_profile,
    global_document,
    interpreter_document,
    launchable_identity,
    role_spec,
    runtime_profile,
    with_canonical_digest,
)
from tests.global_config_policy_fixtures import (
    compatibility_policy,
    degradation_policy,
    selection_policy,
)
from tests.global_config_registry_fixtures import (
    account_group,
    permission_set,
    release_rules,
    resource_policy,
)

PROJECT_ID = "agent-coop"
ROLE_INSTANCE_ID = "reviewer-1"
WORKFLOW_ID = "pcp1-review"
_CONTRACT_SHA = "a" * 64
SELECTION_POLICY_ID = "selection-1"
CAPABILITY_KIND = "content-review"
PROJECT_ROOT = "D:/project/agent-coop"
COORDINATION_ROOT = "D:/project/agent-coop/coordination"
WORKSPACE_ROOT = "D:/project/agent-coop/src"
ACCEPTANCE_ID = "acceptance-1"


def canonical_digest(value):
    """复用 Store 的唯一规范摘要。"""
    return store_canonical_digest(value)


def _isolated(value):
    return copy.deepcopy(value)


def _contract_ref(artifact_id):
    return {"artifact_id": artifact_id, "sha256": _CONTRACT_SHA}


def workflow_document():
    """单 stage/slot 的 stage-contracts/1；slot 绑定 reviewer-1。"""
    return {
        "schema": "stage-contracts/1",
        "workflow_id": WORKFLOW_ID,
        "revision": 1,
        "workflow_bindings": {"review-slot": ROLE_INSTANCE_ID},
        "coverage_requirements": [{
            "coverage_id": "review-coverage",
            "contract_ref": _contract_ref("coverage"),
            "required_stage_ids": ["review"],
        }],
        "stages": [{
            "id": "review",
            "slot": "review-slot",
            "depends_on": [],
            "input_contract_refs": [_contract_ref("input")],
            "output_contract_refs": [_contract_ref("output")],
            "coverage_ids": ["review-coverage"],
        }],
    }


def global_config_document():
    """一份不含 roles/candidate_pools 的 GlobalConfigRevision。"""
    document = global_document(interpreter_document())
    document["runtime_identities"] = [launchable_identity()]
    profile = runtime_profile()
    profile["handshake_policy"]["evidence_source"] = "store-admitted"
    document["runtime_profiles"] = [profile]
    document["agent_capability_profiles"] = [_capability()]
    document["permission_sets"] = [permission_set()]
    document["account_groups"] = [account_group()]
    document["resource_policies"] = [resource_policy()]
    document["selection_policies"] = [_selection()]
    document["compatibility_policies"] = [compatibility_policy()]
    document["degradation_policies"] = [degradation_policy()]
    document["release_rules"] = release_rules()
    document["workflow"] = workflow_document()
    return _isolated(document)


def _capability():
    profile = capability_profile()
    profile["eligible_runtime_profile_ids"] = ["runtime-profile-1"]
    profile["account_group_id"] = account_group()["id"]
    profile["allowed_capability_kinds"] = [CAPABILITY_KIND]
    profile["allowed_evidence_tiers"] = ["declared"]
    profile["evidence_policy_refs"] = [SELECTION_POLICY_ID]
    profile["baseline_evidence_refs"] = []
    return profile


def _selection():
    policy = selection_policy()
    policy["id"] = SELECTION_POLICY_ID
    requirement = policy["evidence_required"][0]
    requirement["capability_kind"] = CAPABILITY_KIND
    requirement["required_tier"] = "declared"
    return policy


def role_spec_document():
    """reviewer-1 席位需求；independence 为空数组。"""
    spec = role_spec()
    instance = spec["role_instances"][0]
    instance["role_instance_id"] = ROLE_INSTANCE_ID
    instance["duties"] = [CAPABILITY_KIND, "accept"]
    instance["required_capabilities"] = [CAPABILITY_KIND]
    instance["permission_requirements"] = ["read"]
    instance["independence"] = []
    instance["workflow_policy_refs"] = [WORKFLOW_ID]
    return _isolated(with_canonical_digest(spec))


def assignment_document(global_config, role_spec):
    """一条允许集合 entry，摘要绑定调用者给出的两份文档。"""
    config = _isolated(global_config)
    spec = _isolated(role_spec)
    payload = assignment(
        project_id=PROJECT_ID,
        global_config_digest=canonical_digest(config),
        role_spec_digest=spec["digest"],
        acceptance_refs=[ACCEPTANCE_ID],
    )
    payload["entries"][0]["allowed_constraint_refs"] = {
        "compatibility_policy_ids": ["compatibility-1"],
        "permission_set_ids": [permission_set()["id"]],
        "account_group_ids": [account_group()["id"]],
        "resource_policy_ids": [resource_policy()["id"]],
    }
    return _isolated(with_canonical_digest(payload))


def acceptance_evidence(assignment):
    """绑定 assignment digest 的 bundle 内证据，不表示产品接收。"""
    digest = _isolated(assignment)["digest"]
    return _isolated({
        "schema": "acceptance-evidence/1",
        "evidence_id": ACCEPTANCE_ID,
        "project_id": PROJECT_ID,
        "assignment_digest": digest,
        "acceptor_role_instance_id": ROLE_INSTANCE_ID,
        "authority_source": "release_rules.accept",
        "independence_input": [],
        "binding_algorithm": "sha256-digest-binding",
        "binding_payload": digest,
        "issued_at": "2026-10-16T00:00:00Z",
        "revoked": False,
        "stale": False,
    })


def _project_binding(config, spec, bound):
    return {
        "schema": "project-binding/1",
        "project_id": PROJECT_ID,
        "coordination_root": COORDINATION_ROOT,
        "project_root": PROJECT_ROOT,
        "registered_read_roots": [],
        "global_config_digest": canonical_digest(config),
        "role_spec_digest": spec["digest"],
        "assignment_digest": bound["digest"],
    }


def admitted_bundle():
    """exact-key admitted-binding-bundle/1，三个 digest 与内嵌对象一致。"""
    config = global_config_document()
    spec = role_spec_document()
    bound = assignment_document(config, spec)
    evidence = acceptance_evidence(bound)
    binding = _project_binding(config, spec, bound)
    return _isolated({
        "schema": "admitted-binding-bundle/1",
        "store_identity": "registered-coordination-root",
        "store_revision": 1,
        "project_id": PROJECT_ID,
        "binding_digest": canonical_digest(binding),
        "project_binding": binding,
        "global_config_digest": canonical_digest(config),
        "role_spec_digest": spec["digest"],
        "assignment_digest": bound["digest"],
        "global_config": config,
        "role_spec": spec,
        "assignment": bound,
        "acceptance_evidence": [evidence],
    })


def refresh_bundle_digests(bundle):
    """重封 role/config/assignment 变更后的摘要链。纯值，不做 I/O。"""
    spec = with_canonical_digest(bundle["role_spec"])
    bundle["role_spec"] = spec
    bundle["role_spec_digest"] = spec["digest"]
    config = bundle["global_config"]
    config_digest = canonical_digest(config)
    bundle["global_config_digest"] = config_digest
    assignment = bundle["assignment"]
    assignment["global_config_digest"] = config_digest
    assignment["role_spec_digest"] = spec["digest"]
    sealed = with_canonical_digest(assignment)
    bundle["assignment"] = sealed
    bundle["assignment_digest"] = sealed["digest"]
    evidence = bundle["acceptance_evidence"][0]
    evidence["assignment_digest"] = sealed["digest"]
    evidence["binding_payload"] = sealed["digest"]
    binding = _project_binding(config, spec, sealed)
    bundle["binding_digest"] = canonical_digest(binding)
    bundle["project_binding"] = binding
    return bundle


def candidate_identity():
    """repair13 candidate_identity 的 8 个键。"""
    return _isolated({
        "capability_profile_id": "capability-1",
        "runtime_identity_id": "runtime-launchable",
        "runtime_profile_id": "runtime-profile-1",
        "provider": "deepseek",
        "runtime": "codebuddy",
        "model": "deepseek-v4-pro",
        "permission_set_id": permission_set()["id"],
        "account_group_id": account_group()["id"],
    })


def execution_root_ref(bundle=None):
    """project-workspace。binding_digest 取自传入 bundle，缺省时才新建。"""
    if bundle is None:
        bundle = admitted_bundle()
    return _isolated({
        "schema": "execution-root-ref/1",
        "binding_digest": bundle["binding_digest"],
        "root_kind": "project-workspace",
        "root_ref": None,
        "workspace_root": WORKSPACE_ROOT,
    })
