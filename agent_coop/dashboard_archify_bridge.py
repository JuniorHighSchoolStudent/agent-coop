"""把实况仪表快照投影为 Archify 多泳道 workflow 规格，并可选用本机渲染器离线编译。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .project_swimlane_topology import build_project_swimlane_topology

ARCHIFY_WORKFLOW_SCHEMA_VERSION = 2
_KINDS = frozenset({"frontend", "backend", "database", "cloud", "security", "messagebus", "external"})
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")
_BUSY = frozenset({"running", "in_progress", "executing", "dispatched", "active"})
_STILL_BOOT = '<script data-coop-idle-motion="1">document.documentElement.setAttribute("data-motion","still");window.addEventListener("DOMContentLoaded",function(){if(window.Archify&&Archify.motionGovernor){Archify.motionGovernor.setMode("still",{persist:false});}});</script></body>'

def discover_archify_renderer(explicit_path: Path | None = None) -> Path | None:
    for candidate in _renderer_candidates(explicit_path):
        if candidate.is_file():
            return candidate
    return None
def _renderer_candidates(explicit_path: Path | None) -> list[Path]:
    candidates: list[Path] = []
    if explicit_path is not None:
        candidates.append(Path(explicit_path))
    env_renderer = os.environ.get("ARCHIFY_WORKFLOW_RENDERER")
    if env_renderer:
        candidates.append(Path(env_renderer))
    env_cli = os.environ.get("ARCHIFY_CLI")
    if env_cli:
        candidates.append(_cli_renderer(env_cli))
    skill = Path.home() / ".agents" / "skills" / "archify" / "renderers" / "workflow" / "render-workflow.mjs"
    candidates.append(skill)
    return candidates
def _cli_renderer(value: str) -> Path:
    cli_path = Path(value)
    if cli_path.name != "archify.mjs":
        return cli_path
    resolved = cli_path.resolve()
    if len(resolved.parents) < 2:
        return cli_path
    return resolved.parents[1] / "renderers" / "workflow" / "render-workflow.mjs"
def _clip(value: object, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    trimmed = text[:limit].rstrip()
    return trimmed or text[:limit]
def _active_task_count(snapshot: dict) -> int:
    tel = snapshot.get("dev_execution_telemetry")
    count = tel.get("active_count") if isinstance(tel, dict) else 0
    return count if type(count) is int and count > 0 else 0
def _compact_lane_label(raw: str) -> str:
    text = re.sub(r"^\d+\.\s+", "", " ".join(raw.split()))
    if len(text) <= 26:
        return text
    kept = text[:25].rstrip()
    if " " in kept:
        kept = kept.rsplit(" ", 1)[0].rstrip()
    return f"{kept or text[:25].rstrip()}…"
def _node_tag(node: dict, active_count: int) -> str:
    if node.get("tag") not in (None, ""):
        return _clip(node.get("tag"), 16)
    raw = str(node.get("status") or "").strip()
    low = raw.lower()
    if low in _BUSY:
        return "running" if active_count > 0 else "idle"
    if low == "component_accepted":
        return "accepted"
    if low == "ready":
        return "ready · idle"
    return _clip(raw, 14) if raw else ""
def _units(text: str) -> int:
    return sum(2 if ord(char) > 127 else 1 for char in text)
def _width(label: str, sublabel: str, tag: str) -> int:
    need = _units(label) * 68 - 60
    for extra in (sublabel, tag):
        if extra:
            need = max(need, _units(extra) * 36 + 80)
    return min(176, max(100, ((need + 39) // 40) * 4))
def _safe_ids(raws: list[str], prefix: str) -> list[str]:
    used: set[str] = set()
    safe: list[str] = []
    for raw in raws:
        cleaned = _UNSAFE.sub("_", str(raw or "").strip())
        if not cleaned or not cleaned[0].isalpha():
            cleaned = f"{prefix}{cleaned}"
        candidate, number = cleaned, 2
        while candidate in used:
            candidate = f"{cleaned}_{number}"
            number += 1
        used.add(candidate)
        safe.append(candidate)
    return safe
def _arch_col(col: object, max_col: int) -> int:
    number = col if type(col) is int and col >= 0 else 0
    if max_col <= 5:
        return min(5, number)
    return min(5, round(number * 5 / max_col))
def _max_col(topo: dict) -> int:
    raw = topo.get("max_col")
    if type(raw) is int and raw >= 0:
        return raw
    cols = [row["col"] for row in topo.get("nodes") or [] if isinstance(row, dict) and type(row.get("col")) is int]
    return max(cols) if cols else 0
def _lanes(rows: list, project_id: str) -> tuple[list[dict], dict[str, str]]:
    clean = [row for row in rows if isinstance(row, dict)]
    if not clean:
        return [{"id": "l_project", "label": _compact_lane_label(f"{project_id} Workflow") or "lane"}], {}
    safe = _safe_ids([str(row.get("id") or "") for row in clean], "l_")
    lanes, mapping = [], {}
    for row, lane_id in zip(clean, safe):
        label = row.get("label")
        text = label.strip() if isinstance(label, str) else ""
        lane = {"id": lane_id, "label": _compact_lane_label(text) or "lane"}
        if row.get("variant") == "exception":
            lane["variant"] = "exception"
        lanes.append(lane)
        mapping.setdefault(str(row.get("id") or ""), lane_id)
    return lanes, mapping
def _node_body(node: dict, lane_id: str, node_id: str, col: int, active_count: int) -> dict:
    label = _clip(node.get("label") or node.get("title") or node.get("id") or "stage", 26) or "stage"
    sublabel = _clip(node.get("sublabel"), 22)
    tag = _node_tag(node, active_count)
    kind = str(node.get("kind") or "")
    body = {
        "id": node_id, "lane": lane_id, "col": col,
        "type": kind if kind in _KINDS else "backend", "label": label,
        "width": _width(label, sublabel, tag),
    }
    if sublabel:
        body["sublabel"] = sublabel
    if tag:
        body["tag"] = tag
    return body
def _nodes(topo: dict, lanes: list[dict], lane_ids: dict[str, str], project_id: str, active_count: int) -> tuple[list[dict], dict[str, str]]:
    rows = [row for row in (topo.get("nodes") or []) if isinstance(row, dict)]
    if not rows or not lane_ids:
        label = _clip(project_id, 26) or "project"
        lane_id = lanes[0]["id"] if lanes else "l_project"
        node = {"id": "n_project", "lane": lane_id, "col": 0, "type": "backend", "label": label}
        node["width"] = _width(label, "", "")
        return [node], {}
    safe = _safe_ids([str(row.get("id") or "") for row in rows], "n_")
    mapping, groups, max_col = {}, {}, _max_col(topo)
    fallback = lanes[0]["id"]
    for row, node_id in zip(rows, safe):
        mapping.setdefault(str(row.get("id") or ""), node_id)
        lane_id = lane_ids.get(str(row.get("lane_id") or ""), fallback)
        col = _arch_col(row.get("col"), max_col)
        groups.setdefault((lane_id, col), []).append((row, lane_id, node_id, col))
    nodes: list[dict] = []
    for group in groups.values():
        mid = (len(group) - 1) / 2
        for index, item in enumerate(group):
            body = _node_body(*item, active_count)
            if len(group) > 1:
                body["yOffset"] = int(round((index - mid) * 112))
            nodes.append(body)
    return nodes, mapping
def _edge_variant(edge: dict) -> str:
    if edge.get("dashed"):
        return "security" if edge.get("cross_lane") else "dashed"
    if edge.get("cross_lane"):
        return "emphasis"
    return "default"
def _edges(rows: object, node_ids: dict[str, str]) -> list[dict]:
    kept = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        source = node_ids.get(str(row.get("from") or ""))
        target = node_ids.get(str(row.get("to") or ""))
        if source and target and source != target:
            kept.append((row, source, target))
    raws = [str(row.get("id") or f"{source}_{target}") for row, source, target in kept]
    return [
        {"id": edge_id, "from": source, "to": target, "variant": _edge_variant(row)}
        for edge_id, (row, source, target) in zip(_safe_ids(raws, "e_"), kept)
    ]
def _cards(topo: dict, active_count: int = 0) -> list[dict]:
    lanes = topo.get("lanes") if isinstance(topo.get("lanes"), list) else []
    nodes = topo.get("nodes") if isinstance(topo.get("nodes"), list) else []
    cross = topo.get("cross_lane_edge_count")
    count = cross if type(cross) is int else 0
    source = str(topo.get("topology_source") or "unknown")
    live = active_count > 0
    state = f"running {active_count}" if live else "idle (0 running)"
    return [
        {"dot": "cyan", "title": "Topology", "items": [f"source {source}", f"lanes {len(lanes)}"]},
        {"dot": "emerald", "title": "Stages", "items": [f"stages {len(nodes)}", f"cross-lane {count}"]},
        {"dot": "emerald" if live else "amber", "title": "Execution", "items": [state, "motion live" if live else "motion still"]},
    ]
def _meta(project_id: str, output_rel_path: str) -> dict:
    title = _clip(project_id, 60) or "project"
    return {"title": f"{title} workflow", "locale": "zh-CN", "quality_profile": "standard", "output": output_rel_path}

def build_archify_workflow_spec(snapshot: dict, *, output_rel_path: str = "dashboard-swimlanes.html") -> dict:
    topo = snapshot.get("swimlane_topology") or build_project_swimlane_topology(Path("."), snapshot)
    if not isinstance(topo, dict):
        topo = {}
    raw_id = topo.get("project_id") or snapshot.get("project_id") or "project"
    project_id = str(raw_id).strip() or "project"
    active = _active_task_count(snapshot)
    lanes, lane_ids = _lanes(list(topo.get("lanes") or []), project_id)
    nodes, node_ids = _nodes(topo, lanes, lane_ids, project_id, active)
    return {
        "schema_version": ARCHIFY_WORKFLOW_SCHEMA_VERSION, "diagram_type": "workflow",
        "meta": _meta(project_id, output_rel_path), "lanes": lanes, "nodes": nodes,
        "edges": _edges(topo.get("edges"), node_ids), "cards": _cards(topo, active),
    }
def _apply_motion_mode(html: str, active_count: int) -> str:
    if active_count > 0 or not html:
        return html
    head, sep, tail = html.partition("<html")
    attrs, end, rest = tail.partition(">") if sep else ("", "", tail)
    if sep and end and "data-motion=" not in attrs:
        html = f'{head}<html data-motion="still"{attrs}{end}{rest}'
    index = html.rfind("</body>")
    if index >= 0 and "data-coop-idle-motion" not in html:
        html = f"{html[:index]}{_STILL_BOOT}{html[index + len('</body>'):]}"
    return html
def _atomic_text(path: Path, text: str) -> None:
    temp = path.with_name("." + path.name + ".tmp")
    temp.write_text(text, encoding="utf-8", newline="")
    os.replace(temp, path)
def _compile_spec(node: str, renderer: Path, spec_path: Path, html_path: Path, spec: dict, timeout_sec: float, active_count: int) -> dict:
    if html_path.is_file():
        html_path.unlink()
    failed = {"available": True, "rendered": False, "cached": False, "reason": "archify_compile_failed", "spec": spec, "html": None}
    try:
        proc = subprocess.run(
            [node, str(renderer), str(spec_path), str(html_path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout_sec,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        failed["detail"] = str(exc)[:400]
        return failed
    if proc.returncode != 0 or not html_path.is_file():
        failed["detail"] = ((proc.stderr or proc.stdout) or "").strip()[:400]
        if html_path.is_file():
            html_path.unlink()
        return failed
    raw = html_path.read_text(encoding="utf-8")
    html = _apply_motion_mode(raw, active_count)
    if html != raw:
        _atomic_text(html_path, html)
    return {"available": True, "rendered": True, "cached": False, "reason": "ok", "spec": spec, "html": html}

def render_archify_workflow_html(snapshot: dict, *, cache_dir: Path | None = None, renderer_path: Path | None = None, node_executable: str | None = None, timeout_sec: float = 20.0) -> dict:
    spec = build_archify_workflow_spec(snapshot)
    active = _active_task_count(snapshot)
    mode = "live" if active > 0 else "still"
    if renderer_path is None:
        renderer = discover_archify_renderer(None)
    else:
        candidate = Path(renderer_path)
        renderer = candidate if candidate.is_file() else None
    node = node_executable or shutil.which("node")
    if renderer is None or not node:
        return {"available": False, "rendered": False, "cached": False, "reason": "archify_renderer_unavailable", "spec": spec, "html": None}
    folder = Path(cache_dir) if cache_dir is not None else Path(tempfile.gettempdir()) / "agent_coop_archify_cache"
    folder.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(spec, sort_keys=True, ensure_ascii=False).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:24]
    html_path = folder / f"workflow_{digest}_{mode}.html"
    if html_path.is_file():
        cached = html_path.read_text(encoding="utf-8")
        if cached:
            return {"available": True, "rendered": True, "cached": True, "reason": "ok", "spec": spec, "html": cached}
    spec_path = folder / f"workflow_{digest}_{mode}.json"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    return _compile_spec(node, renderer, spec_path, html_path, spec, timeout_sec, active)
