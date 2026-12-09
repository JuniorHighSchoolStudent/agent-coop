"""PCP-1：bundle、project binding 与 execution root 的精确键和纯值一致性。

三种形状只在本模块声明。校验不读 Store、环境、cwd 或 latest，也不证明 provenance。
repair13 覆盖键的名单 owner 是 global_config_structures.OVERRIDE_KEYS。
"""

from pathlib import PureWindowsPath

from agent_coop.global_config_structures import OVERRIDE_KEYS
from agent_coop.store import canonical_digest

_BUNDLE_KEYS = frozenset((
    "schema",
    "store_identity",
    "store_revision",
    "project_id",
    "binding_digest",
    "project_binding",
    "global_config_digest",
    "role_spec_digest",
    "assignment_digest",
    "global_config",
    "role_spec",
    "assignment",
    "acceptance_evidence",
))
_BINDING_KEYS = frozenset((
    "schema",
    "project_id",
    "coordination_root",
    "project_root",
    "registered_read_roots",
    "global_config_digest",
    "role_spec_digest",
    "assignment_digest",
))
_ROOT_KEYS = frozenset((
    "schema",
    "binding_digest",
    "root_kind",
    "root_ref",
    "workspace_root",
))
_READ_ROOT_KEYS = frozenset(("root_ref", "root_kind", "path", "writable"))
_ALIGNED = (
    "project_id",
    "global_config_digest",
    "role_spec_digest",
    "assignment_digest",
)
_CONSISTENCY = "bundle_consistency_invalid"


def exact_field_code(body, required):
    """覆盖键先于缺键，缺键先于普通未知键。非对象视为缺字段。"""
    if not isinstance(body, dict):
        return "missing_field"
    extra = set(body).difference(required)
    if extra.intersection(OVERRIDE_KEYS):
        return "override_forbidden"
    if not required.issubset(body):
        return "missing_field"
    if extra:
        return "unknown_field"
    return None


def _read_roots_code(binding):
    """列表条目只验四键、只读和 root_ref 唯一。不解释 root_kind，不读路径。"""
    roots = binding.get("registered_read_roots")
    if not isinstance(roots, list):
        return "type_invalid"
    seen = []
    for item in roots:
        code = exact_field_code(item, _READ_ROOT_KEYS)
        if code is not None:
            return code
        if item.get("writable") is True:
            return "read_root_writable_forbidden"
        if item.get("writable") is not False:
            return "type_invalid"
        ref = item.get("root_ref")
        if ref in seen:
            return "root_ref_duplicate"
        seen.append(ref)
    return None


def bundle_shape_code(bundle):
    """admitted bundle 十三键、project binding 八键，以及读根条目形状。"""
    code = exact_field_code(bundle, _BUNDLE_KEYS)
    if code is not None:
        return code
    binding = bundle.get("project_binding")
    code = exact_field_code(binding, _BINDING_KEYS)
    if code is not None:
        return code
    return _read_roots_code(binding)


def root_shape_code(root):
    """execution-root-ref/1 五键。缺 root_kind 或空值仍是 execution_root_forbidden。"""
    if not isinstance(root, dict):
        return "execution_root_forbidden"
    if "root_kind" not in root or root.get("root_kind") is None:
        return "execution_root_forbidden"
    return exact_field_code(root, _ROOT_KEYS)


def _absolute_path(value):
    if not isinstance(value, str) or value == "":
        return False
    return PureWindowsPath(value).is_absolute()


def _sealed_digest(document):
    if not isinstance(document, dict):
        return None
    body = {key: value for key, value in document.items() if key != "digest"}
    return canonical_digest(body)


def _sealed_matches(document, declared):
    digest = _sealed_digest(document)
    if digest is None or digest != declared:
        return False
    return document.get("digest") == digest


def _config_matches(bundle):
    config = bundle.get("global_config")
    if not isinstance(config, dict):
        return False
    return canonical_digest(config) == bundle.get("global_config_digest")


def _workflow_anchored(bundle):
    """各席非空 workflow_policy_refs 必须点名当前 workflow_id。"""
    config = bundle.get("global_config")
    spec = bundle.get("role_spec")
    if not isinstance(config, dict) or not isinstance(spec, dict):
        return False
    workflow = config.get("workflow")
    if not isinstance(workflow, dict):
        return False
    workflow_id = workflow.get("workflow_id")
    if not isinstance(workflow_id, str) or workflow_id == "":
        return False
    instances = spec.get("role_instances")
    if not isinstance(instances, list):
        return False
    for instance in instances:
        if not isinstance(instance, dict):
            return False
        refs = instance.get("workflow_policy_refs")
        if refs in (None, []):
            continue
        if not isinstance(refs, list) or workflow_id not in refs:
            return False
    return True


def _projects_aligned(bundle):
    """role spec 与 assignment 的 project_id 等于 bundle，调用前四字段已对齐 binding。"""
    project_id = bundle.get("project_id")
    spec = bundle.get("role_spec")
    assignment = bundle.get("assignment")
    if not isinstance(spec, dict) or not isinstance(assignment, dict):
        return False
    return spec.get("project_id") == project_id and assignment.get("project_id") == project_id


def _drift_code(bundle):
    """根路径、binding 摘要、四字段、项目成员、两份密封正文与 workflow 锚点。"""
    binding = bundle["project_binding"]
    project_root = _absolute_path(binding.get("project_root"))
    coordination_root = _absolute_path(binding.get("coordination_root"))
    if not project_root or not coordination_root:
        return _CONSISTENCY
    if canonical_digest(binding) != bundle.get("binding_digest"):
        return _CONSISTENCY
    for field in _ALIGNED:
        if bundle.get(field) != binding.get(field):
            return _CONSISTENCY
    if not _projects_aligned(bundle):
        return _CONSISTENCY
    if not _sealed_matches(bundle.get("role_spec"), bundle.get("role_spec_digest")):
        return _CONSISTENCY
    if not _sealed_matches(bundle.get("assignment"), bundle.get("assignment_digest")):
        return _CONSISTENCY
    if not _workflow_anchored(bundle):
        return _CONSISTENCY
    return None


def _consistency_code(bundle):
    code = _drift_code(bundle)
    if code is not None:
        return code
    if not _config_matches(bundle):
        return _CONSISTENCY
    return None


def admitted_bundle_code(bundle):
    """精确键通过后，核对根路径、binding 摘要、四字段、项目成员与三份内嵌正文。"""
    shape = bundle_shape_code(bundle)
    if shape is not None:
        return shape
    return _consistency_code(bundle)
