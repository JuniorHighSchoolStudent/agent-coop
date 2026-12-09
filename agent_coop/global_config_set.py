"""配置集合的纯交叉校验。不读 Store，不选择、不启动、不按品牌路由。"""

from .authority_guard import ConfigError
from .global_config_workflow import validate_workflow_delegation
from .store import canonical_digest

_CONSTRAINTS = (
    ("compatibility_policy_ids", "compatibility_policies"),
    ("permission_set_ids", "permission_sets"),
    ("account_group_ids", "account_groups"),
    ("resource_policy_ids", "resource_policies"),
)


def _validate_shapes(global_config, role_spec, assignment, acceptance_evidence):
    from .global_config import validate_document

    validate_document(global_config)
    validate_document(role_spec)
    validate_document(assignment)
    if not isinstance(acceptance_evidence, list):
        raise ConfigError("type_invalid")
    for item in acceptance_evidence:
        validate_document(item)


def _digests(global_config, role_spec, assignment):
    if assignment.get("global_config_digest") != canonical_digest(global_config):
        raise ConfigError("upstream_digest_mismatch")
    if assignment.get("role_spec_digest") != role_spec.get("digest"):
        raise ConfigError("upstream_digest_mismatch")


def _instances(role_spec):
    instances = role_spec.get("role_instances")
    return instances if isinstance(instances, list) else []


def _entries(assignment):
    entries = assignment.get("entries")
    return entries if isinstance(entries, list) else []


def _role_cardinality(instances):
    seen = set()
    for item in instances:
        role_id = item.get("role_instance_id") if isinstance(item, dict) else None
        if role_id in seen:
            raise ConfigError("role_instance_duplicate")
        seen.add(role_id)


def _role_dependencies(instances):
    known = {item.get("role_instance_id") for item in instances if isinstance(item, dict)}
    for item in instances:
        deps = item.get("dependency_requirements") if isinstance(item, dict) else None
        upstream = deps.get("upstream_role_instance_ids") if isinstance(deps, dict) else None
        if not isinstance(upstream, list):
            continue
        for role_id in upstream:
            if role_id not in known:
                raise ConfigError("reference_unknown")


def _entry_cardinality(entries, instances):
    seen = set()
    known = {item.get("role_instance_id") for item in instances if isinstance(item, dict)}
    for entry in entries:
        role_id = entry.get("role_instance_id") if isinstance(entry, dict) else None
        if role_id in seen:
            raise ConfigError("assignment_role_duplicate")
        seen.add(role_id)
    for entry in entries:
        role_id = entry.get("role_instance_id") if isinstance(entry, dict) else None
        if role_id not in known:
            raise ConfigError("role_instance_unknown")
    for item in instances:
        role_id = item.get("role_instance_id") if isinstance(item, dict) else None
        if role_id not in seen:
            raise ConfigError("role_instance_not_assigned")


def _registry_ids(document, key):
    found = set()
    items = document.get(key) if isinstance(document, dict) else None
    if not isinstance(items, list):
        return found
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            found.add(item["id"])
    return found


def _entry_references(entries, document):
    policies = _registry_ids(document, "selection_policies")
    registries = {field: _registry_ids(document, key) for field, key in _CONSTRAINTS}
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("selection_policy_id") not in policies:
            raise ConfigError("reference_unknown")
        refs = entry.get("allowed_constraint_refs")
        if not isinstance(refs, dict):
            raise ConfigError("reference_unknown")
        for field, _key in _CONSTRAINTS:
            values = refs.get(field)
            if not isinstance(values, list) or any(item not in registries[field] for item in values):
                raise ConfigError("reference_unknown")


def _evidence_by_id(acceptance_evidence):
    found = {}
    for item in acceptance_evidence:
        evidence_id = item.get("evidence_id") if isinstance(item, dict) else None
        if evidence_id in found:
            raise ConfigError("evidence_id_duplicate")
        found[evidence_id] = item
    return found


def _authority_duty(global_config):
    rules = global_config.get("release_rules") if isinstance(global_config, dict) else None
    accept = rules.get("accept") if isinstance(rules, dict) else None
    if isinstance(accept, dict):
        return accept.get("authority_duty")
    return None


def _acceptance(assignment, instances, global_config, acceptance_evidence):
    refs = assignment.get("acceptance_refs")
    if not isinstance(refs, list) or not refs:
        raise ConfigError("assignment_not_accepted")
    found = _evidence_by_id(acceptance_evidence)
    roles = {item.get("role_instance_id"): item for item in instances if isinstance(item, dict)}
    duty = _authority_duty(global_config)
    digest = assignment.get("digest")
    for ref in refs:
        item = found.get(ref)
        if item is None:
            raise ConfigError("reference_unknown")
        if item.get("assignment_digest") != digest:
            raise ConfigError("acceptance_evidence_invalid")
        role = roles.get(item.get("acceptor_role_instance_id"))
        if role is None:
            raise ConfigError("acceptor_role_instance_unknown")
        duties = role.get("duties") if isinstance(role.get("duties"), list) else []
        source = item.get("authority_source")
        if source != "release_rules.accept" or "accept" not in duties or duty != "accept":
            raise ConfigError("acceptance_authority_invalid")


def validate_configuration_set(global_config, role_spec, assignment, acceptance_evidence):
    """四值纯校验。形状通过后按固定顺序做交叉引用，最后委派 workflow。"""
    _validate_shapes(global_config, role_spec, assignment, acceptance_evidence)
    _digests(global_config, role_spec, assignment)
    instances = _instances(role_spec)
    _role_cardinality(instances)
    _role_dependencies(instances)
    entries = _entries(assignment)
    _entry_cardinality(entries, instances)
    _entry_references(entries, global_config)
    _acceptance(assignment, instances, global_config, acceptance_evidence)
    validate_workflow_delegation(global_config, role_spec, assignment)
    return {"decision": "valid", "code": "configuration_set_valid"}
