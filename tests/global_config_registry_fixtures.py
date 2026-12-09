"""全局配置注册表切片的键集合与最小合法工厂。

复用合同 fixture 的 ``global_document`` 与 ``interpreter_document``，
只填充 permission set、account group、resource policy 与 release rules。
"""

from tests.global_config_contract_fixtures import (
    global_document,
    interpreter_document,
)

PERMISSION_SET_KEYS = (
    "id",
    "permission_grants",
    "tools",
    "write_files",
    "subagents",
    "invocation",
)
ACCOUNT_GROUP_KEYS = (
    "id",
    "capacity",
    "capacity_evidence",
    "model_call_limit",
)
RESOURCE_POLICY_KEYS = (
    "id",
    "max_parallel",
    "model_call_limit",
)
RELEASE_RULE_KEYS = (
    "accept",
    "supervise",
)
ACCEPT_KEYS = (
    "authority_duty",
)
SUPERVISE_KEYS = (
    "casts_content_vote",
)

PERMISSION_SET_ID = "permission-read"
PERMISSION_GRANTS = ["read"]
PERMISSION_TOOL = "tool-read"
ACCOUNT_GROUP_ID = "account-1"
RESOURCE_POLICY_ID = "resource-1"
RESOURCE_MAX_PARALLEL = 4


def permission_set():
    """合法 permission set：单一工具字符串，空写入，关闭子代理。"""
    return {
        "id": PERMISSION_SET_ID,
        "permission_grants": list(PERMISSION_GRANTS),
        "tools": [PERMISSION_TOOL],
        "write_files": [],
        "subagents": False,
        "invocation": None,
    }


def account_group():
    """合法 account group：容量与调用上限均为 null，证据为 unknown。"""
    return {
        "id": ACCOUNT_GROUP_ID,
        "capacity": None,
        "capacity_evidence": "unknown",
        "model_call_limit": None,
    }


def resource_policy():
    """合法 resource policy：并行上限为 4，模型调用上限为 null。"""
    return {
        "id": RESOURCE_POLICY_ID,
        "max_parallel": RESOURCE_MAX_PARALLEL,
        "model_call_limit": None,
    }


def release_rules():
    """合法 release rules：accept 只含职责，supervise 只含内容票标记。"""
    return {
        "accept": {"authority_duty": "accept"},
        "supervise": {"casts_content_vote": False},
    }


def registry_document():
    """在合同全局文档上填入四组注册表合法值。"""
    document = global_document(interpreter_document())
    document["permission_sets"] = [permission_set()]
    document["account_groups"] = [account_group()]
    document["resource_policies"] = [resource_policy()]
    document["release_rules"] = release_rules()
    return document
