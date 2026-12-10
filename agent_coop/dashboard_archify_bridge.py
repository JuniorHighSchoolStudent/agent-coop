"""把实况仪表快照投影为 Archify 多泳道 workflow 规格，并可选用本机渲染器离线编译。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ARCHIFY_WORKFLOW_SCHEMA_VERSION = 2
_ACCEPTED_SLICE_STATUSES = frozenset({"component_accepted", "merged_to_main", "accepted", "done"})
_MAIN_PATH = [
    "layered_cfg", "cas_preview", "diverse_alloc", "wave_dag", "watched_exec",
    "wal_freeze", "four_review", "dual_sup", "docs_verify", "main_merge", "sse_live",
]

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

def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}

def _list(value: object) -> list:
    return value if isinstance(value, list) else []

def _weight(pool: dict) -> float:
    value = pool.get("usage_weight") or 0
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)

def _top_pool_label(open_pools: list) -> str:
    if not open_pools:
        return "neutral 1.0x"
    top = max(open_pools, key=_weight)
    return f"{top.get('backend_pool_id')} ({top.get('usage_weight')}x)"

def _live_metrics(snapshot: dict) -> dict:
    effective = _dict(_dict(snapshot.get("config_view")).get("effective"))
    pools = _list(snapshot.get("pools"))
    open_pools = [pool for pool in pools if isinstance(pool, dict) and pool.get("allowed")]
    slices = _list(snapshot.get("roadmap_projection"))
    collab = _dict(snapshot.get("multi_agent_collaboration"))
    watchdog = _dict(collab.get("watchdog_summary"))
    audit = _dict(snapshot.get("doc_audit"))
    if audit.get("aligned") is True:
        doc_tag = "aligned"
    elif audit.get("available"):
        doc_tag = "ready"
    else:
        doc_tag = "optional"
    accepted = sum(1 for item in slices if isinstance(item, dict) and item.get("status") in _ACCEPTED_SLICE_STATUSES)
    return {
        "project_id": str(snapshot.get("project_id") or effective.get("project_id") or "project"),
        "mode": str(effective.get("mode") or "observe"),
        "open_pools": len(open_pools),
        "total_pools": len(pools),
        "top_pool_label": _top_pool_label(open_pools),
        "accepted_slices": accepted,
        "total_slices": len(slices),
        "families": len(_list(collab.get("origin_families"))),
        "wd_done": watchdog.get("completed_count", 0) or 0,
        "wd_total": watchdog.get("total_invocations", 0) or 0,
        "doc_tag": doc_tag,
        "blocker_count": len(_list(snapshot.get("open_blockers"))),
    }

def _node(node_id: str, lane: str, col: int, kind: str, label: str, sublabel: str, tag: str | None = None) -> dict:
    node = {"id": node_id, "lane": lane, "col": col, "type": kind, "label": label, "sublabel": sublabel}
    if tag:
        node["tag"] = tag
    return node

def _nodes(metrics: dict) -> list[dict]:
    pools = f"{metrics['open_pools']}/{metrics['total_pools']}"
    slices = f"{metrics['accepted_slices']}/{metrics['total_slices']}"
    watched = f"{metrics['wd_done']}/{metrics['wd_total']}"
    return [
        _node("layered_cfg", "config_ui", 0, "frontend", "三层配置合并", f"mode={metrics['mode']} · 启用池 {pools}", "Provenance"),
        _node("cas_preview", "config_ui", 1, "frontend", "干跑预览与 CAS 落盘", f"首选权重 {metrics['top_pool_label']}", "在途不可变"),
        _node("sse_live", "config_ui", 5, "frontend", "SSE 实时泳道回推", "/api/v1/events 增量同步", "Live"),
        _node("cap_probe", "scheduler_dag", 0, "backend", "能力探测快照", f"已识别家族 {metrics['families']} 个"),
        _node("diverse_alloc", "scheduler_dag", 1, "backend", "多源异族拓扑分配", "门禁 · 权重 · 审监下限", "家族互斥"),
        _node("wave_dag", "scheduler_dag", 2, "backend", "波次依赖 DAG 派发", f"切片进度 {slices}", "depends_on"),
        _node("watched_exec", "worker_watchdog", 2, "messagebus", "沙箱执行与看门狗", f"合格退出 {watched}", "防挂起"),
        _node("wal_freeze", "worker_watchdog", 3, "database", "WAL 提交与候选冻结", "密封回执 · 作者污染集"),
        _node("docs_verify", "worker_watchdog", 4, "database", "文档审计与全量验证", "docs audit + verify", metrics["doc_tag"]),
        _node("main_merge", "worker_watchdog", 5, "database", "主线合入与单源投影", "FF-Merge + sync-status", "SSOT"),
        _node("four_review", "quorum_gate", 3, "security", "四席异族内容评审", "剔除作者家族 · 只读核验", "Review"),
        _node("dual_sup", "quorum_gate", 4, "security", "双席异族独立监督", "证据链与阻断独立复核", "Supervision"),
        _node("hold_rework", "repair_hold", 3, "security", "阻断隔离与后继返修", f"当前待决阻断 {metrics['blocker_count']} 项", "Hold/Fix"),
    ]

def _edges() -> list[dict]:
    pairs = (
        ("cfg-to-preview", "layered_cfg", "cas_preview"),
        ("preview-to-alloc", "cas_preview", "diverse_alloc"),
        ("alloc-to-wave", "diverse_alloc", "wave_dag"),
        ("wave-to-exec", "wave_dag", "watched_exec"),
        ("exec-to-wal", "watched_exec", "wal_freeze"),
        ("wal-to-review", "wal_freeze", "four_review"),
        ("review-to-sup", "four_review", "dual_sup"),
        ("sup-to-docs", "dual_sup", "docs_verify"),
        ("docs-to-merge", "docs_verify", "main_merge"),
        ("merge-to-sse", "main_merge", "sse_live"),
        ("probe-to-alloc", "cap_probe", "diverse_alloc"),
        ("review-to-hold", "four_review", "hold_rework"),
    )
    edges = [{"id": edge_id, "from": source, "to": target} for edge_id, source, target in pairs]
    edges.append({
        "id": "hold-to-rework", "from": "hold_rework", "to": "watched_exec",
        "label": "后继修复包", "variant": "dashed", "role": "return",
        "fromSide": "left", "toSide": "bottom",
    })
    return edges

def _meta(project_id: str, output_rel_path: str) -> dict:
    return {
        "title": f"{project_id} · 多泳道依赖与状态转换流",
        "locale": "zh-CN", "quality_profile": "showcase", "output": output_rel_path,
        "legend": {"entries": {
            "frontend": {"label": "配置中心与实时控制台"},
            "backend": {"label": "异族选路与波次 DAG"},
            "messagebus": {"label": "沙箱执行与防挂起看门狗"},
            "database": {"label": "WAL 账本与受治文档真源"},
            "security": {"label": "异族审监门禁与阻断回路"},
        }},
    }

def _lanes() -> list[dict]:
    return [
        {"id": "config_ui", "label": "配置与控制台泳道 (Layered Config & Pool Gates)"},
        {"id": "scheduler_dag", "label": "选路与波次依赖泳道 (Allocator & Wave DAG)"},
        {"id": "worker_watchdog", "label": "无交集执行与看门狗泳道 (Workers, WAL & Verify)"},
        {"id": "quorum_gate", "label": "异族审监门禁泳道 (Cross-Family Quorum)"},
        {"id": "repair_hold", "label": "阻断隔离与返修回路泳道 (Hold & Rework)", "variant": "exception"},
    ]

def _phases() -> list[dict]:
    return [
        {"id": "p_config", "label": "1. 分层配置与预览", "fromCol": 0, "toCol": 1},
        {"id": "p_exec", "label": "2. 异族选路与波次执行", "fromCol": 2, "toCol": 3, "variant": "emphasis"},
        {"id": "p_quorum", "label": "3. 异族审监与主线闭环", "fromCol": 4, "toCol": 5, "variant": "security"},
    ]

def _cards(metrics: dict) -> list[dict]:
    summary = f"模式 {metrics['mode']} · 启用池 {metrics['open_pools']}/{metrics['total_pools']}"
    progress = f"切片 {metrics['accepted_slices']}/{metrics['total_slices']} · 家族 {metrics['families']}"
    watchdog = f"看门狗 {metrics['wd_done']}/{metrics['wd_total']} · 文档 {metrics['doc_tag']}"
    holds = f"待决阻断 {metrics['blocker_count']} 项 · 权重 {metrics['top_pool_label']}"
    return [
        {"dot": "cyan", "title": "实况摘要", "items": [summary, progress]},
        {"dot": "rose", "title": "门禁回路", "items": [watchdog, holds]},
    ]

def build_archify_workflow_spec(snapshot: dict, *, output_rel_path: str = "dashboard-swimlanes.html") -> dict:
    metrics = _live_metrics(snapshot)
    return {
        "schema_version": ARCHIFY_WORKFLOW_SCHEMA_VERSION,
        "diagram_type": "workflow",
        "meta": _meta(metrics["project_id"], output_rel_path),
        "lanes": _lanes(),
        "phases": _phases(),
        "mainPath": list(_MAIN_PATH),
        "nodes": _nodes(metrics),
        "edges": _edges(),
        "cards": _cards(metrics),
    }

def _compile_spec(node: str, renderer: Path, spec_path: Path, html_path: Path, spec: dict, timeout_sec: float) -> dict:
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
    if proc.returncode == 0 and html_path.is_file():
        html = html_path.read_text(encoding="utf-8")
        return {"available": True, "rendered": True, "cached": False, "reason": "ok", "spec": spec, "html": html}
    failed["detail"] = ((proc.stderr or proc.stdout) or "").strip()[:400]
    if html_path.is_file():
        html_path.unlink()
    return failed

def render_archify_workflow_html(snapshot: dict, *, cache_dir: Path | None = None, renderer_path: Path | None = None, node_executable: str | None = None, timeout_sec: float = 20.0) -> dict:
    spec = build_archify_workflow_spec(snapshot)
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
    html_path = folder / f"workflow_{digest}.html"
    if html_path.is_file():
        cached = html_path.read_text(encoding="utf-8")
        if cached:
            return {"available": True, "rendered": True, "cached": True, "reason": "ok", "spec": spec, "html": cached}
    spec_path = folder / f"workflow_{digest}.json"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    return _compile_spec(node, renderer, spec_path, html_path, spec, timeout_sec)
