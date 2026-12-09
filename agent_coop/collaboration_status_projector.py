import hashlib
import json
import re
from collections.abc import Mapping, Sequence

from .collaboration_doc_governance import (
    ALLOWED_COVERAGES,
    ALLOWED_MATURITY_STAGES,
    DocGovernanceError,
    audit_design_arch_roadmap_alignment,
    evaluate_doc_update_gate,
    normalize_identity_set,
    stage_governed_doc_successor,
    validate_roadmap_items,
)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _records(value, code):
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise DocGovernanceError(code)
    if any(not isinstance(item, Mapping) for item in value):
        raise DocGovernanceError(code)
    return value


def _pool_concurrency(pool_states, pools):
    concurrency, seen = [], set()
    for pool in pool_states:
        raw_id = pool.get("backend_pool_id")
        pool_id = raw_id.strip().casefold() if isinstance(raw_id, str) else ""
        limit, ceiling = pool.get("adaptive_limit"), pool.get("ceiling")
        paused = pool.get("hard_paused")
        if (not pool_id or pool_id == "unknown" or pool_id in seen or type(paused) is not bool
                or type(limit) is not int or limit < (0 if paused else 1)
                or type(ceiling) is not int or ceiling < max(1, limit)):
            raise DocGovernanceError("invalid_pool_states")
        seen.add(pool_id)
        pools.add(pool_id)
        concurrency.append({"backend_pool_id": pool_id, "adaptive_limit": limit,
                            "ceiling": ceiling, "hard_paused": paused})
    return sorted(concurrency, key=lambda item: item["backend_pool_id"])


def _collaboration(capabilities, pool_states, watchdog_invocations):
    families, pools = set(), set()
    zero_bytes, zero_overlap = True, True
    for cap in capabilities:
        proof = cap["collaboration_proof"]
        authors = normalize_identity_set(proof.get("author_families")) or set()
        reviewers = normalize_identity_set(proof.get("reviewer_families")) or set()
        supervisors = normalize_identity_set(proof.get("supervisor_families")) or set()
        families.update(authors | reviewers | supervisors)
        pools.update(normalize_identity_set(proof.get("backend_pools")) or set())
        value = proof.get("coordinator_code_bytes")
        zero_bytes = zero_bytes and type(value) is int and value == 0
        zero_overlap = zero_overlap and authors.isdisjoint(reviewers | supervisors) and reviewers.isdisjoint(supervisors)
    for invocation in watchdog_invocations:
        if ("qualified_stop_proven" not in invocation or type(invocation.get("qualified_stop_proven")) is not bool
                or not _text(invocation.get("status"))):
            raise DocGovernanceError("invalid_watchdog_invocations")
    concurrency = _pool_concurrency(pool_states, pools)
    summary = {"total_invocations": len(watchdog_invocations),
               "completed_count": sum(w.get("status") == "completed" for w in watchdog_invocations),
               "timed_out_or_stalled_count": sum(w.get("status") in ("wall_timed_out", "idle_stalled", "timed_out", "stalled") for w in watchdog_invocations),
               "all_stop_proven": bool(watchdog_invocations) and all(w["qualified_stop_proven"] is True for w in watchdog_invocations)}
    return {"origin_families": sorted(families), "backend_pools": sorted(pools), "pool_concurrency": concurrency,
            "watchdog_summary": summary, "zero_coordinator_code_bytes": zero_bytes, "zero_author_reviewer_overlap": zero_overlap}


def _layers(capabilities):
    layers = {}
    for cap in capabilities:
        layer = layers.setdefault(cap["arch_layer"], {"capability_ids": set(), "modules": set(), "design_refs": set()})
        layer["capability_ids"].add(cap["capability_id"])
        layer["modules"].update(cap["component_modules"])
        layer["design_refs"].update(cap["design_refs"])
    return [{"arch_layer": name, **{key: sorted(value) for key, value in values.items()}}
            for name, values in sorted(layers.items())]


def _active_blockers(blockers):
    result = []
    for blocker in blockers:
        if blocker.get("active") is False:
            continue
        if not all(_text(blocker.get(key)) for key in ("blocker_id", "owner", "exit_condition")):
            raise DocGovernanceError("invalid_open_blockers")
        if "roadmap_item_id" in blocker and not _text(blocker["roadmap_item_id"]):
            raise DocGovernanceError("invalid_open_blockers")
        result.append(dict(blocker))
    return sorted(result, key=lambda b: (b["blocker_id"], b["owner"], b["exit_condition"]))


def _base_status(item, caps, blockers):
    mature = ("bounded_overlay_accepted", "dogfood_verified", "merged_to_main", "released")
    if item["coverage"] == "full_item" and not blockers and any(
        c["coverage"] == "full_item" and c["maturity_stage"] in ("merged_to_main", "released")
        and c["merged_to_main"] is True and (c["maturity_stage"] != "released" or c["released"] is True)
        for c in caps
    ):
        return "accepted"
    if any(c["maturity_stage"] in mature for c in caps):
        return "component_accepted"
    return "blocked" if blockers else "pending"


def _roadmap(items, capabilities, blockers):
    caps_by_item, blockers_by_item = {}, {}
    for cap in capabilities:
        caps_by_item.setdefault(cap["roadmap_item_id"], []).append(cap)
    for blocker in blockers:
        blockers_by_item.setdefault(blocker.get("roadmap_item_id"), []).append(blocker)
    statuses = {item["roadmap_item_id"]: _base_status(item, caps_by_item.get(item["roadmap_item_id"], []),
                                                      blockers_by_item.get(item["roadmap_item_id"], [])) for item in items}
    actions = {"accepted": None, "component_accepted": "complete remaining slice & main merge gates",
               "blocked": "clear open blockers", "ready": "ready to dispatch", "pending": "await upstream dependencies"}
    result = []
    for item in items:
        rid = item["roadmap_item_id"]
        status = statuses[rid]
        if status == "pending" and all(statuses[dep] == "accepted" for dep in item["depends_on"]):
            status = "ready"
        result.append({**item, "status": status, "next_action": actions[status],
                       "capability_ids": sorted(c["capability_id"] for c in caps_by_item.get(rid, [])),
                       "blocker_ids": sorted(b["blocker_id"] for b in blockers_by_item.get(rid, []))})
    return result


def _verify_staged(staged_successors):
    digests = []
    for successor in staged_successors:
        digest = successor.get("proposal_digest")
        if successor.get("schema") != "governed-doc-successor-proposal/1" or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise DocGovernanceError("invalid_staged_successors")
        body = {k: v for k, v in successor.items() if k != "proposal_digest"}
        try:
            encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError, UnicodeError):
            raise DocGovernanceError("invalid_staged_successors") from None
        if hashlib.sha256(encoded).hexdigest() != digest:
            raise DocGovernanceError("invalid_staged_successors")
        digests.append(digest)
    return digests


def project_collaboration_and_roadmap_status(*, project_id: str, recorded_at: str, capabilities: Sequence[Mapping], roadmap_items: Sequence[Mapping], doc_refs: Mapping[str, Mapping], active_pins: Sequence[Mapping] = (), staged_successors: Sequence[Mapping] = (), pool_states: Sequence[Mapping] = (), watchdog_invocations: Sequence[Mapping] = (), open_blockers: Sequence[Mapping] = (), disk_sha_fn=None) -> dict:
    if not _text(project_id) or not _text(recorded_at):
        raise DocGovernanceError("invalid_projection_header")
    audit = audit_design_arch_roadmap_alignment(capabilities, roadmap_items=roadmap_items)
    if not audit["aligned"]:
        raise DocGovernanceError("alignment_audit_failed", json.dumps(audit["violations"]))
    gate = evaluate_doc_update_gate(doc_refs, active_pins=active_pins, disk_sha_fn=disk_sha_fn)
    if not gate["all_pins_intact"]:
        raise DocGovernanceError("active_pin_drift_detected")
    _records(staged_successors, "invalid_staged_successors")
    _records(pool_states, "invalid_pool_states")
    _records(watchdog_invocations, "invalid_watchdog_invocations")
    _records(open_blockers, "invalid_open_blockers")
    blockers = _active_blockers(open_blockers)
    items = validate_roadmap_items(roadmap_items)
    digests = _verify_staged(staged_successors)
    body = {"schema": "collaboration-design-arch-roadmap-status/1", "project_id": project_id, "recorded_at": recorded_at,
            "multi_agent_collaboration": _collaboration(capabilities, pool_states, watchdog_invocations),
            "architecture_layers": _layers(capabilities),
            "doc_governance": {"slots": gate["slots"], "all_pins_intact": gate["all_pins_intact"],
                               "unreferenced_drifted_pins": list(gate["unreferenced_drifted_pins"]),
                               "staged_successor_digests": digests},
            "roadmap_projection": _roadmap(items, capabilities, blockers), "open_blockers": blockers}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return dict(body, projection_digest=hashlib.sha256(encoded).hexdigest())


def _cell(value):
    if isinstance(value, (list, tuple)):
        value = ", ".join(str(x) for x in value)
    return str(value if value is not None else "").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _label(value):
    return str(value).replace('"', "'").replace("[", "(").replace("]", ")").replace("<", "(").replace(">", ")").replace("\r", " ").replace("\n", " ")


def _mermaid(projection):
    lines = ["```mermaid", "flowchart LR"]
    nodes = {}
    for layer in projection.get("architecture_layers", []):
        node = f"N{len(nodes)}"
        nodes[("layer", layer["arch_layer"])] = node
        lines.append(f'    {node}["{_label(layer["arch_layer"])}"]')
    for item in projection.get("roadmap_projection", []):
        node = f"N{len(nodes)}"
        nodes[("item", item["roadmap_item_id"])] = node
        lines.append(f'    {node}["{_label(item["roadmap_item_id"])}: {_label(item["status"])}"]')
    for item in projection.get("roadmap_projection", []):
        target = nodes[("item", item["roadmap_item_id"])]
        for dep in item.get("depends_on", []):
            if ("item", dep) in nodes:
                lines.append(f'    {nodes[("item", dep)]} --> {target}')
        for layer in projection.get("architecture_layers", []):
            if set(layer.get("capability_ids", [])) & set(item.get("capability_ids", [])):
                lines.append(f'    {nodes[("layer", layer["arch_layer"])]} --> {target}')
    return lines + ["```"]


def _render_projection(projection):
    collab = projection["multi_agent_collaboration"]
    projection["architecture_layers"]
    lines = [f'# {_cell(projection["project_id"])}', "", f'- recorded_at: {_cell(projection["recorded_at"])}',
             f'- projection_digest: {_cell(projection["projection_digest"])}',
             f'- all_pins_intact: {_cell(projection["doc_governance"]["all_pins_intact"])}', "",
             "## 多 Agent 协作与防挂起看门狗运行摘要", "", "| 指标 | 值 |", "| --- | --- |"]
    for key in ("origin_families", "backend_pools", "pool_concurrency", "watchdog_summary", "zero_coordinator_code_bytes", "zero_author_reviewer_overlap"):
        lines.append(f'| {_cell(key)} | {_cell(collab.get(key))} |')
    lines += ["", "## 架构分层与 Roadmap 依赖拓扑", ""] + _mermaid(projection)
    lines += ["", "## Design / Architecture / Roadmap 文档治理状态", "", "| 文档 | 决策 | 引用漂移 | 固定漂移 |", "| --- | --- | --- | --- |"]
    for name, slot in sorted(projection["doc_governance"]["slots"].items()):
        lines.append(f'| {_cell(name)} | {_cell(slot["decision"])} | {_cell(slot["ref_drift"])} | {_cell(slot["pin_drift"])} |')
    lines += ["", "## Roadmap 切片状态投影", "", "| 条目 | 状态 | 依赖 | 下一步 |", "| --- | --- | --- | --- |"]
    for item in projection["roadmap_projection"]:
        lines.append(f'| {_cell(item["roadmap_item_id"])} | {_cell(item["status"])} | {_cell(item["depends_on"])} | {_cell(item["next_action"])} |')
    lines += ["", "## 当前待决阻断与退出条件", "", "| 阻断 | 负责人 | 退出条件 |", "| --- | --- | --- |"]
    for blocker in projection["open_blockers"]:
        lines.append(f'| {_cell(blocker["blocker_id"])} | {_cell(blocker["owner"])} | {_cell(blocker["exit_condition"])} |')
    return "\n".join(lines) + "\n"


def render_markdown_status_projection(projection: Mapping) -> str:
    try:
        if not isinstance(projection, Mapping) or projection.get("schema") != "collaboration-design-arch-roadmap-status/1":
            raise ValueError("invalid schema")
        digest = projection.get("projection_digest")
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise ValueError("invalid digest")
        body = {k: v for k, v in projection.items() if k != "projection_digest"}
        encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if hashlib.sha256(encoded).hexdigest() != digest:
            raise ValueError("digest mismatch")
        return _render_projection(projection)
    except (KeyError, TypeError, ValueError, AttributeError, UnicodeError):
        raise DocGovernanceError("invalid_projection_payload") from None
