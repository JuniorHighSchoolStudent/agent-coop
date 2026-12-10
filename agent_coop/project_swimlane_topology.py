"""从项目工作流、架构分层或仓库目录推导业务泳道拓扑。"""
from __future__ import annotations
import json
from collections.abc import Mapping
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
PROJECT_SWIMLANE_TOPOLOGY_SCHEMA = "project-swimlane-topology/1"
PROJECT_WORKFLOW_SCHEMA = "project-business-workflow/1"
_KINDS = ("frontend", "backend", "database", "cloud", "security", "messagebus", "external")
_SKIP = frozenset({".git", ".agent-coop", ".archify", "node_modules", "__pycache__", "dist", "build", "target", ".venv", "venv", "coordination"})
_CONTAINERS = ("apps", "services", "packages", "crates", "modules", "cmd", "internal")
_DOMAINS = ("migrations", "schema", "db", "data", "core", "domain", "lib", "pkg", "src", "backend", "server", "api", "engine", "frontend", "web", "ui", "client", "docs", "tests", "test", "e2e")
_MANIFESTS = ("pyproject.toml", "package.json", "Cargo.toml", "go.mod", "README.md")
_BACKLOG = "Project Backlog & Foundation"
_META = {"migrations": (0, "database"), "schema": (0, "database"), "db": (0, "database"), "data": (0, "database"), "core": (0, "backend"), "domain": (0, "backend"), "lib": (0, "backend"), "pkg": (0, "backend"), "internal": (0, "backend"), "frontend": (2, "frontend"), "web": (2, "frontend"), "ui": (2, "frontend"), "client": (2, "frontend"), "apps": (2, "frontend"), "docs": (2, "external"), "tests": (3, "security"), "test": (3, "security"), "e2e": (3, "security")}
class ProjectSwimlaneError(ValueError):
    def __init__(self, code: str, message: str | None = None) -> None:
        self.code = code
        super().__init__(message or code)
def _text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None
def _slug(value: str) -> str:
    parts = [part for part in "".join(ch.lower() if ch.isalnum() else "-" for ch in value.strip()).split("-") if part]
    return "-".join(parts) or "lane"
def _lane_list(rows: object) -> list[dict]:
    if not isinstance(rows, list) or any(not isinstance(row, Mapping) for row in rows):
        raise ProjectSwimlaneError("swimlanes_invalid")
    lanes, seen = [], set()
    for row in rows:
        lane_id, label, variant = _text(row.get("id")), _text(row.get("label")), row.get("variant", "normal")
        if not lane_id or not label or variant not in ("normal", "exception") or lane_id in seen:
            raise ProjectSwimlaneError("swimlanes_invalid")
        seen.add(lane_id)
        lanes.append({"id": lane_id, "label": label, "variant": variant})
    return lanes
def _deps(raw: object, stage_id: str, known: set[str], *, strict: bool) -> list[str]:
    if not isinstance(raw, list):
        if strict:
            raise ProjectSwimlaneError("workflow_stages_invalid")
        return []
    deps: list[str] = []
    for dep in raw:
        dep_id = _text(dep)
        if strict and (not dep_id or dep_id == stage_id or dep_id not in known):
            raise ProjectSwimlaneError("workflow_stages_invalid")
        if dep_id and dep_id != stage_id and dep_id in known and dep_id not in deps:
            deps.append(dep_id)
    return deps
def _stage_fields(row: Mapping, known: set[str]) -> dict:
    stage_id, lane_id = _text(row.get("id")), _text(row.get("lane_id"))
    title, kind = row.get("title", stage_id), row.get("kind", "backend")
    sublabel, status = row.get("sublabel", ""), row.get("status", "pending")
    valid = stage_id and lane_id and isinstance(title, str) and title.strip() and isinstance(sublabel, str)
    if not valid or not isinstance(status, str) or kind not in _KINDS:
        raise ProjectSwimlaneError("workflow_stages_invalid")
    stage = {"id": stage_id, "lane_id": lane_id, "title": title.strip(), "sublabel": sublabel, "status": status, "kind": kind, "depends_on": _deps(row.get("depends_on", []), stage_id, known, strict=True)}
    if "tag" not in row:
        return stage
    if not isinstance(row.get("tag"), str):
        raise ProjectSwimlaneError("workflow_stages_invalid")
    stage["tag"] = row["tag"]
    return stage
def _stage_list(rows: object) -> list[dict]:
    if not isinstance(rows, list) or any(not isinstance(row, Mapping) for row in rows):
        raise ProjectSwimlaneError("workflow_stages_invalid")
    known: list[str] = []
    for row in rows:
        stage_id = _text(row.get("id"))
        if not stage_id or stage_id in known:
            raise ProjectSwimlaneError("workflow_stages_invalid")
        known.append(stage_id)
    return [_stage_fields(row, set(known)) for row in rows]
def _bind(lanes: list[dict], stages: list[dict]) -> list[dict]:
    if not lanes and stages:
        seen: set[str] = set()
        for stage in stages:
            if stage["lane_id"] not in seen:
                seen.add(stage["lane_id"])
                lanes.append({"id": stage["lane_id"], "label": stage["lane_id"], "variant": "normal"})
        return lanes
    ids = {lane["id"] for lane in lanes}
    if lanes and any(stage["lane_id"] not in ids for stage in stages):
        raise ProjectSwimlaneError("unknown_stage_swimlane")
    return lanes
def validate_swimlane_declarations(swimlanes, workflow_stages) -> tuple[list[dict], list[dict]]:
    lanes, stages = _lane_list(swimlanes), _stage_list(workflow_stages)
    try:
        TopologicalSorter({stage["id"]: set(stage["depends_on"]) for stage in stages}).prepare()
    except CycleError:
        raise ProjectSwimlaneError("cyclic_stage_dependency") from None
    return _bind(lanes, stages), stages
def _columns(stages: list[dict]) -> dict[str, int]:
    deps = {stage["id"]: stage["depends_on"] for stage in stages}
    cols: dict[str, int] = {}
    for stage_id in TopologicalSorter({key: set(val) for key, val in deps.items()}).static_order():
        cols[stage_id] = 1 + max((cols[parent] for parent in deps[stage_id]), default=-1)
    return cols
def _placed(stages: list[dict], cols: dict[str, int], variants: dict[str, str]) -> tuple[list[dict], list[dict]]:
    used, nodes, edges = {}, [], []
    lane_of = {stage["id"]: stage["lane_id"] for stage in stages}
    for stage in stages:
        col = cols[stage["id"]]
        row = used.get((stage["lane_id"], col), 0)
        used[(stage["lane_id"], col)] = row + 1
        node = {"id": stage["id"], "lane_id": stage["lane_id"], "title": stage["title"], "label": stage["title"], "sublabel": stage["sublabel"], "status": stage["status"], "kind": stage["kind"], "depends_on": list(stage["depends_on"]), "col": col, "row": row}
        if "tag" in stage:
            node["tag"] = stage["tag"]
        nodes.append(node)
        exception = variants.get(stage["lane_id"]) == "exception"
        for src in stage["depends_on"]:
            edges.append({"id": f"e-{src}-{stage['id']}", "from": src, "to": stage["id"], "kind": "rework" if exception else "dependency", "cross_lane": lane_of.get(src) != stage["lane_id"], "dashed": exception})
    return nodes, edges
def _topology(root: Path, snap: Mapping, eff: Mapping, source: str, lanes: list[dict], stages: list[dict]) -> dict:
    cols = _columns(stages)
    max_col = max(cols.values()) if cols else 0
    nodes, edges = _placed(stages, cols, {lane["id"]: lane.get("variant", "normal") for lane in lanes})
    project = snap.get("project_id") or eff.get("project_id") or root.name or "project"
    phases = [{"id": f"phase_{col}", "label": f"Wave {col}", "from_col": col, "to_col": col} for col in range(max_col + 1)]
    return {"schema": PROJECT_SWIMLANE_TOPOLOGY_SCHEMA, "project_id": str(project), "topology_source": source, "lanes": lanes, "phases": phases, "nodes": nodes, "edges": edges, "max_col": max_col, "cross_lane_edge_count": sum(bool(edge["cross_lane"]) for edge in edges)}
def _explicit(root: Path):
    for rel in ("coordination/project-workflow.json", ".git/agent-coop/project-workflow.json"):
        path = root / rel
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            raise ProjectSwimlaneError("workflow_file_invalid") from None
        if not isinstance(payload, Mapping) or payload.get("schema") not in (None, PROJECT_WORKFLOW_SCHEMA):
            raise ProjectSwimlaneError("workflow_file_invalid")
        return validate_swimlane_declarations(payload.get("swimlanes", []), payload.get("workflow_stages", []))
    return None
def _eff(snap: Mapping) -> dict:
    view = snap.get("config_view") or {}
    effective = view.get("effective") if isinstance(view, Mapping) else {}
    return dict(effective) if isinstance(effective, Mapping) else {}
def _item_id(item: object) -> str:
    found = (_text(item.get("roadmap_item_id")) or _text(item.get("id"))) if isinstance(item, Mapping) else None
    if not found:
        raise ProjectSwimlaneError("workflow_stages_invalid")
    return found
def _caps(value: object) -> set[str]:
    if not isinstance(value, list):
        return set()
    return {text for item in value if (text := _text(item))}
def _owning(item: Mapping, layers: list) -> str:
    caps = _caps(item.get("capability_ids"))
    for layer in layers:
        if isinstance(layer, Mapping) and _text(layer.get("arch_layer")) and caps & _caps(layer.get("capability_ids")):
            return _text(layer.get("arch_layer"))
    return _text(item.get("lane")) or _BACKLOG
def _roadmap_stage(item: Mapping, lane_id: str, known: set[str]) -> dict:
    item_id = _item_id(item)
    sublabel = item.get("requirement") or item.get("next_action") or ""
    status = item.get("status") or "pending"
    if not isinstance(sublabel, str):
        sublabel = ""
    if not isinstance(status, str) or not status.strip():
        status = "pending"
    return {"id": item_id, "lane_id": lane_id, "title": item_id, "sublabel": sublabel, "status": status, "kind": "backend", "depends_on": _deps(item.get("depends_on") or [], item_id, known, strict=False)}
def _lane_ids(labels: list[str], layers: list) -> tuple[list[dict], dict[str, str]]:
    order = [text for layer in layers if isinstance(layer, Mapping) and (text := _text(layer.get("arch_layer"))) and text in labels]
    order = list(dict.fromkeys(order))
    order.extend(label for label in labels if label not in order)
    taken, ids, lanes = set(), {}, []
    for label in order:
        lane_id, number = _slug(label), 2
        while lane_id in taken:
            lane_id, number = f"{_slug(label)}-{number}", number + 1
        taken.add(lane_id)
        ids[label] = lane_id
        lanes.append({"id": lane_id, "label": label, "variant": "normal"})
    return lanes, ids
def _roadmap(items: list, layers: list) -> tuple[list[dict], list[dict]]:
    known = [_item_id(item) for item in items]
    if len(known) != len(set(known)):
        raise ProjectSwimlaneError("workflow_stages_invalid")
    labels = [_owning(item, layers) for item in items]
    lanes, ids = _lane_ids(labels, layers)
    return lanes, [_roadmap_stage(item, ids[label], set(known)) for item, label in zip(items, labels)]
def _with_blockers(snap: Mapping, lanes: list[dict], stages: list[dict]) -> tuple[list[dict], list[dict]]:
    blockers = snap.get("open_blockers")
    if not isinstance(blockers, list) or not blockers:
        return lanes, stages
    stage_ids, taken, extra = {stage["id"] for stage in stages}, set(), []
    taken.update(stage_ids)
    for index, blocker in enumerate(blockers):
        if not isinstance(blocker, Mapping) or blocker.get("active") is False:
            continue
        base = _text(blocker.get("blocker_id")) or _text(blocker.get("id")) or f"blocker-{index}"
        bid = base if base not in taken else _slug(f"blocker-{base}")
        while bid in taken:
            bid += "-x"
        taken.add(bid)
        dep = _text(blocker.get("roadmap_item_id"))
        sublabel = blocker.get("exit_condition") or blocker.get("owner") or ""
        extra.append({"id": bid, "lane_id": "open_blockers", "title": bid, "sublabel": sublabel if isinstance(sublabel, str) else "", "status": "pending", "kind": "security", "depends_on": [dep] if dep and dep in stage_ids else []})
    if not extra:
        return lanes, stages
    return [*lanes, {"id": "open_blockers", "label": "Active Project Blockers", "variant": "exception"}], [*stages, *extra]
def _is_dir(path: Path) -> bool:
    try:
        return bool(path.name) and path.name not in _SKIP and not path.name.startswith(".") and path.is_dir() and not path.is_symlink()
    except OSError:
        return False
def _unit(name: str, group: str, rel: str) -> dict:
    tier, kind = _META.get(group, (1, "backend"))
    return {"id": rel, "lane_id": rel, "label": name, "title": name, "tier": tier, "kind": kind, "sublabel": rel}
def _units(root: Path) -> list[dict]:
    units, left = [], 8
    for name in _CONTAINERS:
        if left <= 0 or not _is_dir(root / name):
            continue
        try:
            children = sorted((entry for entry in (root / name).iterdir() if _is_dir(entry)), key=lambda entry: entry.name)
        except OSError:
            children = []
        for child in children[:left]:
            units.append(_unit(child.name, name, f"{name}/{child.name}"))
        left -= min(left, len(children))
    for name in _DOMAINS:
        if _is_dir(root / name):
            units.append(_unit(name, name, name))
    return units
def _root_name(root: Path) -> str:
    return root.resolve().name.strip() or "application"
def _fallback(root: Path) -> dict:
    found = [name for name in _MANIFESTS if (root / name).is_file()]
    unit = _unit(_root_name(root), "src", _root_name(root))
    unit["sublabel"] = ", ".join(found)
    return unit
def _gates(commands: object, project: str, taken: set[str]) -> list[dict]:
    units = []
    if not isinstance(commands, list):
        return units
    for index, command in enumerate(commands):
        if not isinstance(command, (list, tuple)):
            continue
        words = [text for part in list(command)[:3] if (text := _text(part))]
        if not words:
            continue
        title, stage_id = " ".join(words), f"gate-{index + 1}"
        if stage_id in taken:
            stage_id = _slug(f"{stage_id}-{title}")
        taken.add(stage_id)
        units.append({"id": stage_id, "lane_id": "verification", "label": f"{project} verification", "title": title, "tier": 3, "kind": "security", "sublabel": title})
    return units
def _pack(units: list[dict]) -> tuple[list[dict], list[dict]]:
    ordered = sorted(units, key=lambda unit: (unit["tier"], unit["id"]))
    grouped: dict[int, list[str]] = {}
    for unit in ordered:
        grouped.setdefault(unit["tier"], []).append(unit["id"])
    deps, prior = {}, []
    for tier in sorted(grouped):
        deps[tier], prior = list(prior), grouped[tier]
    lanes, seen = [], set()
    for unit in sorted(units, key=lambda unit: (unit["tier"], unit["lane_id"], unit["id"])):
        if unit["lane_id"] not in seen:
            seen.add(unit["lane_id"])
            lanes.append({"id": unit["lane_id"], "label": unit["label"], "variant": "normal"})
    stages = [{"id": unit["id"], "lane_id": unit["lane_id"], "title": unit["title"], "sublabel": unit["sublabel"], "status": "pending", "kind": unit["kind"], "depends_on": [dep for dep in deps[unit["tier"]] if dep != unit["id"]]} for unit in ordered]
    return lanes, stages
def discover_repository_business_domains(project_root: Path, gate_commands: list[list[str]] | None = None) -> tuple[list[dict], list[dict]]:
    root = Path(project_root)
    units = _units(root) or [_fallback(root)]
    units.extend(_gates(gate_commands, _root_name(root), {unit["id"] for unit in units}))
    return validate_swimlane_declarations(*_pack(units))
def build_project_swimlane_topology(project_root: Path, snapshot: Mapping | None = None) -> dict:
    root = Path(project_root)
    snap = dict(snapshot) if isinstance(snapshot, Mapping) else {}
    eff = _eff(snap)
    explicit = _explicit(root)
    if explicit is not None:
        return _topology(root, snap, eff, "explicit_workflow_file", explicit[0], explicit[1])
    if eff.get("swimlanes") or eff.get("workflow_stages"):
        declared = validate_swimlane_declarations(eff.get("swimlanes") or [], eff.get("workflow_stages") or [])
        return _topology(root, snap, eff, "project_config_swimlanes", declared[0], declared[1])
    roadmap = snap.get("roadmap_projection")
    if isinstance(roadmap, list) and roadmap:
        layers = snap.get("architecture_layers") if isinstance(snap.get("architecture_layers"), list) else []
        declared = validate_swimlane_declarations(*_with_blockers(snap, *_roadmap(roadmap, layers)))
        return _topology(root, snap, eff, "project_layers_and_roadmap", declared[0], declared[1])
    return _topology(root, snap, eff, "discovered_repo_domains", *discover_repository_business_domains(root, eff.get("gate_commands") or []))
