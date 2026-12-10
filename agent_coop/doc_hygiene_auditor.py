import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from .collaboration_doc_governance import DocGovernanceError

DOC_GOVERNANCE_POLICY_SCHEMA = "doc-governance-policy/1"
DEFAULT_POLICY_REL_PATH = "coordination/doc-governance-policy.json"
_ALLOWED_METRICS = frozenset({"python_module_count", "cli_subcommand_count"})
_POLICY_KEYS = frozenset({
    "schema", "bindings_path", "package_dir", "forbidden_terms_by_path",
    "stale_phrases_by_path", "required_tokens_by_path",
    "frontmatter_requirements", "live_metric_assertions",
})


def _clean_rel_path(rel):
    if not isinstance(rel, str) or not rel.strip():
        raise DocGovernanceError("invalid_doc_governance_policy", str(rel))
    value = rel.strip().replace("\\", "/")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or re.match(r"^[A-Za-z]:", value):
        raise DocGovernanceError("invalid_doc_governance_policy", str(rel))
    return value


def _sequence(value):
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _str_list_map(raw):
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise DocGovernanceError("invalid_doc_governance_policy")
    result = {}
    for path, values in raw.items():
        if not _sequence(values) or any(not _text(item) for item in values):
            raise DocGovernanceError("invalid_doc_governance_policy")
        result[_clean_rel_path(path)] = list(values)
    return result


def _frontmatter_requirements(raw):
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise DocGovernanceError("invalid_doc_governance_policy")
    result = {}
    for path, requirements in raw.items():
        if not isinstance(requirements, Mapping) or any(
            not _text(key) or not _text(value) for key, value in requirements.items()
        ):
            raise DocGovernanceError("invalid_doc_governance_policy")
        result[_clean_rel_path(path)] = dict(requirements)
    return result


def _metric_assertion(item):
    keys = {"metric", "paths", "pattern", "require_match"}
    if not isinstance(item, Mapping) or set(item) - keys:
        raise DocGovernanceError("invalid_doc_governance_policy")
    metric, paths, pattern = item.get("metric"), item.get("paths"), item.get("pattern")
    if not isinstance(metric, str) or metric not in _ALLOWED_METRICS:
        raise DocGovernanceError("invalid_doc_governance_policy")
    if not _sequence(paths) or not paths or not _text(pattern):
        raise DocGovernanceError("invalid_doc_governance_policy")
    required = item.get("require_match", True)
    if not isinstance(required, bool):
        raise DocGovernanceError("invalid_doc_governance_policy")
    try:
        compiled = re.compile(pattern)
    except re.error as err:
        raise DocGovernanceError("invalid_doc_governance_policy") from err
    if compiled.groups != 1:
        raise DocGovernanceError("invalid_doc_governance_policy")
    return {"metric": metric, "paths": [_clean_rel_path(path) for path in paths],
            "pattern": pattern, "require_match": required}


def validate_doc_governance_policy(policy: Mapping) -> dict:
    if (not isinstance(policy, Mapping)
            or policy.get("schema") != DOC_GOVERNANCE_POLICY_SCHEMA
            or set(policy) - _POLICY_KEYS):
        raise DocGovernanceError("invalid_doc_governance_policy")
    bindings = policy.get("bindings_path")
    assertions = policy.get("live_metric_assertions")
    if assertions is None:
        assertions = ()
    if not _sequence(assertions):
        raise DocGovernanceError("invalid_doc_governance_policy")
    result = {
        "schema": DOC_GOVERNANCE_POLICY_SCHEMA,
        "bindings_path": None if bindings is None else _clean_rel_path(bindings),
        "package_dir": _clean_rel_path(policy.get("package_dir", "agent_coop")),
        "frontmatter_requirements": _frontmatter_requirements(
            policy.get("frontmatter_requirements")
        ),
        "live_metric_assertions": tuple(_metric_assertion(item) for item in assertions),
    }
    for key in ("forbidden_terms_by_path", "stale_phrases_by_path",
                "required_tokens_by_path"):
        result[key] = _str_list_map(policy.get(key))
    return result


def discover_default_doc_governance_policy_path(root: Path) -> Path | None:
    candidate = Path(root) / DEFAULT_POLICY_REL_PATH
    return candidate if candidate.is_file() else None


def _parse_frontmatter(text: str) -> dict[str, str] | None:
    text = text.replace("\r\n", "\n")
    if not text.startswith("---\n"):
        return None
    lines = text.split("\n")
    result = {}
    for line in lines[1:]:
        if line == "---":
            return result
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if ":" in line:
            key, value = line.split(":", 1)
            result[key.strip()] = value.strip()
    return None


def _referenced_paths(policy):
    paths = set()
    for key in ("forbidden_terms_by_path", "stale_phrases_by_path",
                "required_tokens_by_path", "frontmatter_requirements"):
        paths.update(policy[key])
    for assertion in policy["live_metric_assertions"]:
        paths.update(assertion["paths"])
    return paths


def _check_terms(policy, texts, violations):
    checks = (
        ("forbidden_terms_by_path", "unrelated_scope_term_detected", "term"),
        ("stale_phrases_by_path", "stale_status_claim_detected", "phrase"),
    )
    for key, code, field in checks:
        for path, terms in policy[key].items():
            if path not in texts:
                continue
            lines = texts[path].splitlines()
            for term in terms:
                for number, line in enumerate(lines, 1):
                    if term in line:
                        violations.append({"code": code, "path": path,
                                           "line": number, field: term})


def _check_required(policy, texts, violations):
    for path, tokens in policy["required_tokens_by_path"].items():
        if path in texts:
            for token in tokens:
                if token not in texts[path]:
                    violations.append({"code": "missing_required_doc_token",
                                       "path": path, "token": token})
    for path, requirements in policy["frontmatter_requirements"].items():
        if path not in texts:
            continue
        frontmatter = _parse_frontmatter(texts[path])
        if frontmatter is None:
            violations.append({"code": "frontmatter_drift_detected", "path": path,
                               "key": "*", "expected": "yaml_frontmatter", "actual": None})
            continue
        for key, expected in requirements.items():
            actual = frontmatter.get(key)
            if actual != expected:
                violations.append({"code": "frontmatter_drift_detected", "path": path,
                                   "key": key, "expected": expected, "actual": actual})


def _check_metrics(policy, texts, metrics, violations):
    for assertion in policy["live_metric_assertions"]:
        metric = assertion["metric"]
        for path in assertion["paths"]:
            if path not in texts:
                continue
            text = texts[path]
            matches = list(re.finditer(assertion["pattern"], text))
            if not matches and assertion["require_match"]:
                violations.append({"code": "missing_live_metric_claim", "path": path,
                                   "metric": metric})
            for match in matches:
                try:
                    claimed = int(match.group(1))
                except (TypeError, ValueError):
                    claimed = match.group(1)
                actual = metrics[metric]
                if claimed != actual:
                    violations.append({"code": "live_metric_drift_detected", "path": path,
                                       "line": text.count("\n", 0, match.start()) + 1,
                                       "metric": metric, "claimed": claimed, "actual": actual})


def audit_doc_hygiene_and_freshness(
    root: Path, policy: Mapping, *, known_cli_subcommands: Sequence[str] = (),
) -> dict:
    norm = validate_doc_governance_policy(policy)
    root = Path(root)
    package = root / norm["package_dir"]
    metrics = {
        "python_module_count": len(list(package.glob("*.py"))) if package.is_dir() else 0,
        "cli_subcommand_count": len(tuple(known_cli_subcommands)),
    }
    paths = _referenced_paths(norm)
    texts, violations = {}, []
    for rel in sorted(paths):
        path = root / rel
        if path.is_file():
            texts[rel] = path.read_text(encoding="utf-8-sig")
        else:
            violations.append({"code": "missing_governed_doc", "path": rel})
    _check_terms(norm, texts, violations)
    _check_required(norm, texts, violations)
    _check_metrics(norm, texts, metrics, violations)
    return {"ok": not violations, "checked_paths": sorted(paths),
            "live_metrics": metrics, "violations": violations}
