"""把 role instance 投影为 stage_contracts 的 roles 并委派校验。

profile_ref.sha256 是 assignment digest，标识 selection-policy 绑定，
不是 runtime_profile_id。不另建 workflow schema。
"""

from .authority_guard import ConfigError
from .stage_contracts import validate_stage_contracts


def _ref(artifact_id, digest):
    return {"artifact_id": artifact_id, "sha256": digest}


def _independent_from(value):
    """列表原样作为 independent_from；字符串 independent 表示无对席。"""
    if isinstance(value, list):
        return list(value)
    return []


def _roles(role_spec, assignment):
    spec_digest = role_spec.get("digest")
    assignment_digest = assignment.get("digest")
    roles = {}
    for instance in role_spec.get("role_instances") or []:
        role_id = instance.get("role_instance_id")
        roles[role_id] = {
            "contract_ref": _ref("role-spec", spec_digest),
            "profile_ref": _ref("selection-policy-binding", assignment_digest),
            "requires": list(instance.get("required_capabilities") or []),
            "independent_from": _independent_from(instance.get("independence")),
        }
    return roles


def validate_workflow_delegation(global_config, role_spec, assignment):
    """结构错误或 report.valid 不为 true 时统一为 workflow_invalid。"""
    workflow = global_config.get("workflow") if isinstance(global_config, dict) else None
    try:
        report = validate_stage_contracts(workflow, _roles(role_spec, assignment))
    except ValueError:
        raise ConfigError("workflow_invalid") from None
    if not isinstance(report, dict) or report.get("valid") is not True:
        raise ConfigError("workflow_invalid")
    return report
