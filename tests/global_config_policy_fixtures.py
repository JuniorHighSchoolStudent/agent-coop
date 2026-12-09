"""repair13 T2B2：selection、compatibility、degradation 与能力证据的合法形状。"""
from agent_coop.store import canonical_digest

from tests.global_config_contract_fixtures import global_document, interpreter_document

ELIGIBILITY_KEYS = (
    "schema",
    "candidate_source",
    "required_capability_match",
    "permission_match",
    "independence_match",
    "preference_order",
    "tie_break",
)
ELIGIBILITY_RULE_VALUE_FIELDS = (
    "candidate_source",
    "required_capability_match",
    "permission_match",
    "independence_match",
    "preference_order",
    "tie_break",
)
EVIDENCE_REQUIREMENT_KEYS = (
    "capability_kind",
    "required_tier",
    "required_trust",
    "required_scope",
    "max_age_seconds",
    "minimum_record_count",
)
COMPATIBILITY_POLICY_KEYS = (
    "id",
    "runtime_identity_id",
    "admissible_versions",
    "admissible_artifact_rules",
    "permission_expansion_allowed",
)
DEGRADATION_POLICY_KEYS = (
    "id",
    "applies_when",
    "allows_evidence_category",
    "failure_codes",
    "requires_manual_dispatch_record",
    "per_attempt_human_digest_authorization",
)
DEGRADATION_FIXED_VALUE_FIELDS = (
    "applies_when",
    "allows_evidence_category",
    "failure_codes",
    "requires_manual_dispatch_record",
    "per_attempt_human_digest_authorization",
)
CAPABILITY_EVIDENCE_RECORD_KEYS = (
    "schema",
    "evidence_id",
    "record_digest",
    "evidence_tier",
    "capability_kind",
    "scope",
    "declarer",
    "verifier",
    "verification_inputs",
    "verification_method",
    "verification_result",
    "validity",
    "referenced_evidence",
    "observed_subject_identity_digest",
    "probe_digest",
    "trust_basis",
    "recorded_at",
    "expires_at",
)
CAPABILITY_EVIDENCE_TIERS = (
    "declared",
    "observed",
    "verified",
)
SCOPE_KEYS = (
    "applicability",
    "profile_id",
    "runtime_identity_id",
)


def eligibility_rules():
    """可执行的 selection eligibility；键与冻结枚举一一对应。"""
    return {
        "schema": "selection-eligibility-rules/1",
        "candidate_source": "registered-runtime-profiles",
        "required_capability_match": "all-required-capabilities",
        "permission_match": "grants-subset-of-requirements",
        "independence_match": "role-spec-independence",
        "preference_order": [
            {"runtime_profile_id": "runtime-profile-1", "rank": 1},
        ],
        "tie_break": "runtime_profile_id-ascending",
    }


def evidence_requirement():
    """单条 evidence_required；两个计数字段为正整数。"""
    return {
        "capability_kind": "runtime-profile",
        "required_tier": "declared",
        "required_trust": "declarer-attributed",
        "required_scope": "profile",
        "max_age_seconds": 86400,
        "minimum_record_count": 1,
    }


def selection_policy():
    """eligibility 与 evidence_required 分属同一 selection policy 的两个字段。"""
    return {
        "id": "selection-1",
        "eligibility_rules": eligibility_rules(),
        "evidence_required": [evidence_requirement()],
    }


def compatibility_policy():
    """版本非空、工件规则 exact-set、权限扩张关闭。"""
    return {
        "id": "compatibility-1",
        "runtime_identity_id": "runtime-launchable",
        "admissible_versions": ["1"],
        "admissible_artifact_rules": "exact-set",
        "permission_expansion_allowed": False,
    }


def degradation_policy():
    """人工引导降级：只承接 product_selector_failed，且摘要授权保持关闭。"""
    return {
        "id": "degradation-1",
        "applies_when": "product_selector_failed",
        "allows_evidence_category": "manual_bootstrap",
        "failure_codes": ["product_selector_failed"],
        "requires_manual_dispatch_record": True,
        "per_attempt_human_digest_authorization": False,
    }


def degradation_out_of_range_value(field):
    """把一个冻结字段换成越界值；failure_codes 使用被禁止的 no_eligible_candidate。"""
    if field == "failure_codes":
        return ["no_eligible_candidate"]
    if field == "requires_manual_dispatch_record":
        return False
    if field == "per_attempt_human_digest_authorization":
        return True
    return "自由正文"


def evidence_scope():
    """CapabilityEvidenceRecord.scope 的三个键。"""
    return {
        "applicability": "profile",
        "profile_id": "capability-1",
        "runtime_identity_id": "runtime-launchable",
    }


def capability_evidence_body(evidence_tier):
    """不含 record_digest 的完整能力证据正文。"""
    return {
        "schema": "capability-evidence-record/1",
        "evidence_id": "evidence-1",
        "evidence_tier": evidence_tier,
        "capability_kind": "runtime-profile",
        "scope": evidence_scope(),
        "declarer": {"declarer_id": "owner-1", "declarer_role": "config-author"},
        "verifier": None,
        "verification_inputs": None,
        "verification_method": None,
        "verification_result": None,
        "validity": None,
        "referenced_evidence": [],
        "observed_subject_identity_digest": None,
        "probe_digest": None,
        "trust_basis": "declarer-attributed",
        "recorded_at": "2026-10-16T00:00:00Z",
        "expires_at": None,
    }


def canonical_record_digest(record):
    """对排除 record_digest 自身后的正文做 canonical SHA-256。"""
    body = {key: value for key, value in record.items() if key != "record_digest"}
    return canonical_digest(body)


def capability_evidence_record(evidence_tier="declared"):
    """封好 record_digest 的 CapabilityEvidenceRecord。"""
    record = capability_evidence_body(evidence_tier)
    record["record_digest"] = canonical_record_digest(record)
    return record


def policy_document():
    """把三类 policy 嵌入既有 global_document。"""
    document = global_document(interpreter_document())
    document["selection_policies"] = [selection_policy()]
    document["compatibility_policies"] = [compatibility_policy()]
    document["degradation_policies"] = [degradation_policy()]
    return document
