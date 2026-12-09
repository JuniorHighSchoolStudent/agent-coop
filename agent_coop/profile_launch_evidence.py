"""PCP-1：evidence_required 对观察引用记录的纯匹配。

年龄只等于 trusted snapshot recorded_at 减 record recorded_at。
不读墙钟，不写 Store，不按 provider、runtime 或 model 分支。
profile 范围对齐 capability_profile_id；runtime-identity 同时对齐 runtime_identity_id。
"""

from datetime import datetime

from agent_coop.authority_guard import ConfigError
from agent_coop.global_config_evidence import validate_capability_evidence_record
from agent_coop.store import canonical_digest

_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_MISMATCH = "capability_evidence_digest_mismatch"
_INSUFFICIENT = "capability_insufficient"
_DIGEST_INVALID = "digest_invalid"

_OBSERVATION_DIGEST_KEYS = (
    "probe_digest",
    "observed_subject_identity_digest",
    "capability_evidence_refs",
    "availability",
    "quota",
    "resources",
    "handshake",
    "session_independence",
    "expires_at",
    "trust",
    "failure_reason",
)


def _by_id(items, key, value):
    for item in items:
        if isinstance(item, dict) and item.get(key) == value:
            return item
    return None


def _resolved(records, ref):
    if not isinstance(ref, dict):
        return None
    evidence_id = ref.get("evidence_id")
    digest = ref.get("record_digest")
    if not isinstance(evidence_id, str) or evidence_id == "":
        return None
    if not isinstance(digest, str) or digest == "":
        return None
    record = _by_id(records, "evidence_id", evidence_id)
    if record is None or record.get("record_digest") != digest:
        return None
    return record


def _referenced(snapshot, observation):
    if not isinstance(observation, dict):
        return _MISMATCH, ()
    refs = observation.get("capability_evidence_refs")
    if refs is None:
        refs = []
    if not isinstance(refs, list):
        return _MISMATCH, ()
    if not refs:
        return None, ()
    records = snapshot.get("capability_evidence_records") if isinstance(snapshot, dict) else None
    if not isinstance(records, list):
        return _MISMATCH, ()
    found = []
    for ref in refs:
        record = _resolved(records, ref)
        if record is None:
            return _MISMATCH, ()
        found.append(record)
    return None, tuple(found)


def _record_digests(records):
    """每条 record 的形状与同 id 摘要唯一性；坏行或冲突 fail-closed。"""
    digests = {}
    for record in records:
        if not isinstance(record, dict):
            return _DIGEST_INVALID, None
        evidence_id = record.get("evidence_id")
        digest = record.get("record_digest")
        if not isinstance(evidence_id, str) or evidence_id == "":
            return _DIGEST_INVALID, None
        if not isinstance(digest, str) or digest == "":
            return _DIGEST_INVALID, None
        if evidence_id in digests and digests[evidence_id] != digest:
            return _MISMATCH, None
        digests[evidence_id] = digest
    return None, digests


def _declared(snapshot, referenced):
    """原引用记录 + 同 trustedsnapshot 中未引用且恰 declared 的合法记录。"""
    records = snapshot.get("capability_evidence_records") if isinstance(snapshot, dict) else None
    if not isinstance(records, list):
        return _MISMATCH, ()
    code, _digests = _record_digests(records)
    if code is not None:
        return code, ()
    referenced_ids = {record.get("evidence_id") for record in referenced}
    extra = []
    for record in records:
        if record.get("evidence_tier") != "declared":
            continue
        if record["evidence_id"] in referenced_ids:
            continue
        try:
            validate_capability_evidence_record(record)
        except ConfigError:
            return _DIGEST_INVALID, ()
        extra.append(record)
    return None, tuple(referenced) + tuple(extra)


def _stamp(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, _STAMP)
    except ValueError:
        return None


def _within_age(record, snapshot_at, max_age):
    if type(max_age) is not int or max_age < 1:
        return False
    recorded = _stamp(record.get("recorded_at"))
    trusted = _stamp(snapshot_at)
    if recorded is None or trusted is None:
        return False
    age = (trusted - recorded).total_seconds()
    return 0 <= age <= max_age


def _scope_aligned(scope, required_scope, identity):
    if not isinstance(scope, dict) or not isinstance(identity, dict):
        return False
    if scope.get("applicability") != required_scope:
        return False
    profile_ok = scope.get("profile_id") == identity.get("capability_profile_id")
    if required_scope == "profile":
        return profile_ok
    if required_scope == "runtime-identity":
        runtime_id = scope.get("runtime_identity_id")
        return profile_ok and runtime_id == identity.get("runtime_identity_id")
    return False


def _same_claim(record, requirement):
    return (
        record.get("capability_kind") == requirement.get("capability_kind")
        and record.get("evidence_tier") == requirement.get("required_tier")
        and record.get("trust_basis") == requirement.get("required_trust")
    )


def _matches(record, requirement, identity, snapshot_at):
    if not isinstance(record, dict) or not isinstance(requirement, dict):
        return False
    if not _same_claim(record, requirement):
        return False
    if requirement.get("required_tier") == "verified" and record.get("verification_result") != "pass":
        return False
    aligned = _scope_aligned(record.get("scope"), requirement.get("required_scope"), identity)
    if not aligned:
        return False
    return _within_age(record, snapshot_at, requirement.get("max_age_seconds"))


def _count(records, requirement, identity, snapshot_at):
    seen = set()
    matched = 0
    for record in records:
        if not isinstance(record, dict):
            continue
        evidence_id = record.get("evidence_id")
        if not isinstance(evidence_id, str) or evidence_id in seen:
            continue
        seen.add(evidence_id)
        if _matches(record, requirement, identity, snapshot_at):
            matched += 1
    return matched


def _minimum(requirement):
    count = requirement.get("minimum_record_count") if isinstance(requirement, dict) else None
    if type(count) is not int or count < 1:
        return None
    return count


def _satisfied(records, identity, policy, snapshot_at):
    required = policy.get("evidence_required") if isinstance(policy, dict) else None
    if not isinstance(required, list):
        return False
    for item in required:
        minimum = _minimum(item)
        if minimum is None or _count(records, item, identity, snapshot_at) < minimum:
            return False
    return True


def evidence_exclusion_code(snapshot, identity, observation, policy):
    """引用摘要不一致，或任一条 evidence_required 未满足时，返回排除码。"""
    code, referenced = _referenced(snapshot, observation)
    if code is not None:
        return code
    code, records = _declared(snapshot, referenced)
    if code is not None:
        return code
    snapshot_at = snapshot.get("recorded_at") if isinstance(snapshot, dict) else None
    if _satisfied(records, identity, policy, snapshot_at):
        return None
    return _INSUFFICIENT


def _observation_self_digest_matches(observation):
    """观察的 observation_digest 是否等于 repair13 11 字段预映像的规范摘要。"""
    if not isinstance(observation, dict):
        return False
    actual = observation.get("observation_digest")
    if not isinstance(actual, str):
        return False
    refs = sorted(
        observation.get("capability_evidence_refs") or [],
        key=lambda ref: ref.get("evidence_id") or "",
    )
    preimage = {key: observation.get(key) for key in _OBSERVATION_DIGEST_KEYS}
    preimage["capability_evidence_refs"] = refs
    return canonical_digest(preimage) == actual


def snapshot_integrity_code(snapshot):
    """复核快照内每条 record 与 observation 的 self-digest，返回 None 或 digest_invalid。"""
    if not isinstance(snapshot, dict):
        return _DIGEST_INVALID
    records = snapshot.get("capability_evidence_records")
    if not isinstance(records, list):
        return _DIGEST_INVALID
    for record in records:
        try:
            validate_capability_evidence_record(record)
        except ConfigError:
            return _DIGEST_INVALID
    observations = snapshot.get("observations")
    if not isinstance(observations, list):
        return _DIGEST_INVALID
    for observation in observations:
        if not _observation_self_digest_matches(observation):
            return _DIGEST_INVALID
    return None
