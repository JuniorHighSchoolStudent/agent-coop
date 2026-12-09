"""Selection、compatibility 与 degradation 的纯形状校验。

能力证据校验的唯一实现在 global_config_evidence，本模块只再导出。
不读 Store，不执行选择，也不按 agent 品牌分支。
"""

from .authority_guard import ConfigError
from .global_config_evidence import validate_capability_evidence_record

_TIERS = frozenset(("declared", "observed", "verified"))
_HEX = frozenset("0123456789abcdef")
_PROFILE_KEYS = frozenset((
    "profile_id",
    "agent_id",
    "agent_version",
    "eligible_runtime_profile_ids",
    "account_group_id",
    "allowed_capability_kinds",
    "allowed_evidence_tiers",
    "evidence_policy_refs",
    "baseline_evidence_refs",
))
_PROFILE_STRINGS = (
    "profile_id",
    "agent_id",
    "agent_version",
    "account_group_id",
)
_PROFILE_LISTS = (
    "eligible_runtime_profile_ids",
    "allowed_capability_kinds",
    "evidence_policy_refs",
)
_SELECTION_KEYS = frozenset(("id", "eligibility_rules", "evidence_required"))
_ELIGIBILITY_KEYS = frozenset((
    "schema",
    "candidate_source",
    "required_capability_match",
    "permission_match",
    "independence_match",
    "preference_order",
    "tie_break",
))
_ELIGIBILITY_ENUMS = {
    "schema": "selection-eligibility-rules/1",
    "candidate_source": "registered-runtime-profiles",
    "required_capability_match": "all-required-capabilities",
    "permission_match": "grants-subset-of-requirements",
    "independence_match": "role-spec-independence",
    "tie_break": "runtime_profile_id-ascending",
}
_REQUIREMENT_KEYS = frozenset((
    "capability_kind",
    "required_tier",
    "required_trust",
    "required_scope",
    "max_age_seconds",
    "minimum_record_count",
))
_TRUST = frozenset((
    "declarer-attributed",
    "probe-appended",
    "independent-verifier",
))
_SCOPE_VALUES = frozenset(("profile", "runtime-identity"))
_COMPATIBILITY_KEYS = frozenset((
    "id",
    "runtime_identity_id",
    "admissible_versions",
    "admissible_artifact_rules",
    "permission_expansion_allowed",
))
_ARTIFACT_RULES = frozenset(("exact-set", "observed-complete"))
_DEGRADATION_KEYS = frozenset((
    "id",
    "applies_when",
    "allows_evidence_category",
    "failure_codes",
    "requires_manual_dispatch_record",
    "per_attempt_human_digest_authorization",
))


def _exact(value, expected, missing="missing_field", unknown="unknown_field"):
    if not isinstance(value, dict):
        raise ConfigError("type_invalid")
    keys = set(value)
    if expected - keys:
        raise ConfigError(missing)
    if keys - expected:
        raise ConfigError(unknown)


def _text(value):
    if not isinstance(value, str):
        raise ConfigError("type_invalid")


def _unique_strings(value):
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ConfigError("type_invalid")
    if len(value) != len(set(value)):
        raise ConfigError("type_invalid")


def _positive_int(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError("type_invalid")


def _hex64(value):
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in _HEX for char in value)
    )


def _list(value, code="type_invalid"):
    if not isinstance(value, list):
        raise ConfigError(code)
    return value


def _baseline_ref(item):
    if not isinstance(item, dict):
        raise ConfigError("baseline_reference_invalid")
    if set(item) != {"evidence_id", "record_digest"}:
        raise ConfigError("baseline_reference_invalid")
    if not isinstance(item.get("evidence_id"), str) or not _hex64(item.get("record_digest")):
        raise ConfigError("baseline_reference_invalid")


def _profile(profile):
    _exact(profile, _PROFILE_KEYS)
    for key in _PROFILE_STRINGS:
        _text(profile.get(key))
    for key in _PROFILE_LISTS:
        _unique_strings(profile.get(key))
    tiers = profile.get("allowed_evidence_tiers")
    _unique_strings(tiers)
    if any(item not in _TIERS for item in tiers):
        raise ConfigError("type_invalid")
    for item in _list(profile.get("baseline_evidence_refs"), "baseline_reference_invalid"):
        _baseline_ref(item)


def _preference(item, ranks):
    if not isinstance(item, dict) or set(item) != {"runtime_profile_id", "rank"}:
        raise ConfigError("eligibility_rule_not_executable")
    _text_or(item.get("runtime_profile_id"))
    rank = item.get("rank")
    if isinstance(rank, bool) or not isinstance(rank, int) or rank < 1 or rank in ranks:
        raise ConfigError("eligibility_rule_not_executable")
    ranks.add(rank)


def _text_or(value):
    if not isinstance(value, str):
        raise ConfigError("eligibility_rule_not_executable")


def _eligibility(rules):
    _exact(
        rules,
        _ELIGIBILITY_KEYS,
        "eligibility_rule_not_executable",
        "eligibility_rule_not_executable",
    )
    for key, expected in _ELIGIBILITY_ENUMS.items():
        if rules.get(key) != expected:
            raise ConfigError("eligibility_rule_not_executable")
    ranks = set()
    for item in _list(rules.get("preference_order"), "eligibility_rule_not_executable"):
        _preference(item, ranks)


def _requirement(item):
    _exact(item, _REQUIREMENT_KEYS)
    _text(item.get("capability_kind"))
    if item.get("required_tier") not in _TIERS:
        raise ConfigError("type_invalid")
    if item.get("required_trust") not in _TRUST:
        raise ConfigError("type_invalid")
    if item.get("required_scope") not in _SCOPE_VALUES:
        raise ConfigError("type_invalid")
    _positive_int(item.get("max_age_seconds"))
    _positive_int(item.get("minimum_record_count"))


def _selection(policy):
    _exact(policy, _SELECTION_KEYS)
    _text(policy.get("id"))
    _eligibility(policy.get("eligibility_rules"))
    kinds = []
    for item in _list(policy.get("evidence_required")):
        _requirement(item)
        kinds.append(item.get("capability_kind"))
    if len(kinds) != len(set(kinds)):
        raise ConfigError("evidence_requirement_duplicate")


def _compatibility(policy):
    _exact(policy, _COMPATIBILITY_KEYS)
    _text(policy.get("id"))
    _text(policy.get("runtime_identity_id"))
    versions = policy.get("admissible_versions")
    _unique_strings(versions)
    if not versions:
        raise ConfigError("type_invalid")
    if policy.get("admissible_artifact_rules") not in _ARTIFACT_RULES:
        raise ConfigError("type_invalid")
    if policy.get("permission_expansion_allowed") is not False:
        raise ConfigError("policy_permission_expansion_invalid")


def _failure_codes(value):
    if not isinstance(value, list) or not value:
        raise ConfigError("degradation_policy_invalid")
    if any(item != "product_selector_failed" for item in value):
        raise ConfigError("degradation_policy_invalid")
    if len(value) != len(set(value)):
        raise ConfigError("degradation_policy_invalid")


def _degradation(policy):
    _exact(policy, _DEGRADATION_KEYS)
    _text(policy.get("id"))
    if policy.get("applies_when") != "product_selector_failed":
        raise ConfigError("degradation_policy_invalid")
    if policy.get("allows_evidence_category") != "manual_bootstrap":
        raise ConfigError("degradation_policy_invalid")
    _failure_codes(policy.get("failure_codes"))
    if policy.get("requires_manual_dispatch_record") is not True:
        raise ConfigError("degradation_policy_invalid")
    if policy.get("per_attempt_human_digest_authorization") is not False:
        raise ConfigError("degradation_policy_invalid")


def _entries(document, key, check):
    for item in _list(document.get(key)):
        check(item)


def validate_policy_sections(document):
    """校验 profile 精确形状与三类政策。调用方已完成耦合字段检查。"""
    _entries(document, "agent_capability_profiles", _profile)
    _entries(document, "selection_policies", _selection)
    _entries(document, "compatibility_policies", _compatibility)
    _entries(document, "degradation_policies", _degradation)
