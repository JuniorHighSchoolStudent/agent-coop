"""跨切片配置集合的最小工厂。

组合合同、策略、注册表与引用夹具。workflow 保持空对象，
使交叉引用测试在 workflow 委派之前 fail closed。
本模块不声明配置集合已被产品接收。
"""

from agent_coop import global_config
from agent_coop.store import canonical_digest

from tests.global_config_contract_fixtures import (
    assignment,
    global_document,
    interpreter_document,
    role_spec,
    with_canonical_digest,
)
from tests.global_config_policy_fixtures import (
    degradation_policy,
    selection_policy,
)
from tests.global_config_reference_fixtures import acceptance_evidence
from tests.global_config_registry_fixtures import (
    account_group,
    permission_set,
    release_rules,
    resource_policy,
)


def cross_global_document():
    """从合同全局文档填入策略与注册表；workflow 保持空对象。"""
    document = global_document(interpreter_document())
    policy = selection_policy()
    policy["eligibility_rules"]["preference_order"] = []
    document["selection_policies"] = [policy]
    document["compatibility_policies"] = []
    document["degradation_policies"] = [degradation_policy()]
    document["permission_sets"] = [permission_set()]
    document["account_groups"] = [account_group()]
    document["resource_policies"] = [resource_policy()]
    document["release_rules"] = release_rules()
    document["workflow"] = {}
    return document


def cross_role_spec():
    """复用合同 role_spec，并为唯一 role instance 补上 accept duty。"""
    spec = role_spec()
    spec["role_instances"][0]["duties"] = ["accept"]
    return with_canonical_digest(spec)


def cross_assignment():
    """绑定全局配置与角色规格摘要，并用 with_canonical_digest 重算 digest。"""
    payload = assignment(
        global_config_digest=canonical_digest(cross_global_document()),
        role_spec_digest=cross_role_spec()["digest"],
        acceptance_refs=["acceptance-1"],
    )
    return with_canonical_digest(payload)


def cross_acceptance(assignment_digest):
    """从引用夹具建立验收证据，绑定给定 assignment digest；不表示已接收。"""
    evidence = acceptance_evidence()
    evidence["evidence_id"] = "acceptance-1"
    evidence["assignment_digest"] = assignment_digest
    evidence["binding_payload"] = assignment_digest
    return evidence


def configuration_set():
    """返回摘要一致的四元组；不声明已被产品接收。"""
    document = cross_global_document()
    spec = cross_role_spec()
    bound = cross_assignment()
    return (document, spec, bound, [cross_acceptance(bound["digest"])])


def configuration_set_code(inputs):
    """调用 validate_configuration_set，返回带 code 的 ValueError 的 code。"""
    try:
        result = global_config.validate_configuration_set(*inputs)
    except ValueError as exc:
        if not hasattr(exc, "code"):
            raise
        return exc.code
    if isinstance(result, dict) and "code" in result:
        return result["code"]
    return result
