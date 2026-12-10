"""Browser client for the interactive swimlane dashboard."""
_CLIENT_BOOT = r"""
function $(id) { return document.getElementById(id); }
const tokenNode = document.querySelector('meta[name="coop-session-token"]');
const token = tokenNode ? tokenNode.content : "";
let snapshot = null, preview = null, dirty = false, selectedNodeId = null, zoom = 1, eventStream = null;
let graph = {nodes: [], edges: [], lanes: [], width: 0, height: 0, maxCol: 0, source: "", activeTasks: 0};
const TAB_PANES = ["view-swimlane", "view-archify", "view-config"];
let activeProject = new URLSearchParams(location.search).get("project") || "";
function withProj(url) { return activeProject ? url + (url.includes("?") ? "&" : "?") + "project=" + encodeURIComponent(activeProject) : url; }
function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;"}[ch]));
}
function clip(value, size) { const text = String(value ?? ""); const unit = (ch) => ch.codePointAt(0) > 127 ? 185 : 100; let total = 0; for (const ch of text) total += unit(ch); if (total <= size * 100) return text; let used = 0, out = ""; for (const ch of text) { const w = unit(ch); if (used + w > (size - 1) * 100) break; out += ch; used += w; } return out + "…"; }
function svgEl(name, attrs) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", name);
  Object.entries(attrs || {}).forEach(([key, val]) => node.setAttribute(key, String(val)));
  return node;
}
function shown(value) { return esc(value && typeof value === "object" ? JSON.stringify(value) : value); }
"""
_CLIENT_GRAPH = r"""
function classifyStage(rawStatus, activeTasks) {
  const raw = String(rawStatus || "pending").trim(), isRunWord = /^(running|in_progress|executing|dispatched)$/i.test(raw);
  if (activeTasks > 0 && isRunWord) return {kind: "running", label: "running", tone: "var(--accent)", running: true};
  if (activeTasks === 0 && (isRunWord || /^active$/i.test(raw))) return {kind: "idle", label: "idle", tone: "var(--muted)", running: false};
  if (/^(done|completed|merged|merged_to_main|component_accepted|accepted|aligned|pass|clear)$/i.test(raw)) return {kind: "done", label: /^component_accepted$/i.test(raw) ? "accepted" : raw, tone: "var(--emerald)", running: false};
  if (/^ready$/i.test(raw)) return {kind: "ready", label: "ready · idle", tone: "var(--muted)", running: false};
  if (/^(block|blocked|failed|error|hold|stalled|paused|unaligned)/i.test(raw)) return {kind: "blocked", label: raw, tone: "var(--rose)", running: false};
  return {kind: "pending", label: raw || "pending", tone: "var(--muted)", running: false};
}
function textUnits(text) { let n = 0; for (let i = 0; i < text.length; i += 1) n += text.charCodeAt(i) > 127 ? 2 : 1; return n; }
function splitLanePiece(rest, budget, hard) {
  let used = 0, cut = 0, brk = -1;
  for (let i = 0; i < rest.length; i += 1) { const w = rest.charCodeAt(i) > 127 ? 2 : 1; if (used + w > budget) break; used += w; cut = i + 1; if (" /&-_".includes(rest[i])) brk = i; }
  const at = !hard && brk > 0 ? brk : Math.max(cut, 1);
  let piece = rest.slice(0, at).replace(/[\s/&_-]+$/, ""), next = rest.slice(at).replace(/^[\s/&_-]+/, "");
  if (!piece) { piece = rest.slice(0, Math.max(cut, 1)); next = rest.slice(piece.length); }
  return {piece: piece, rest: next};
}
function wrapLaneLabel(text) {
  let rest = String(text || "").replace(/\s+/g, " ").trim(), lines = [];
  while (rest && lines.length < 3) {
    if (textUnits(rest) <= 16) { lines.push(rest); break; }
    const last = lines.length === 2, part = splitLanePiece(rest, last ? 14 : 16, last);
    lines.push(last ? part.piece + "…" : part.piece); rest = last ? "" : part.rest;
  }
  return lines.length ? lines : [""];
}
function buildGraph(data) {
  const activeTasks = Math.max(0, Number(((data || {}).dev_execution_telemetry || {}).active_count) || 0);
  data = data || {}; const topo = data.swimlane_topology || {lanes: [], nodes: [], edges: [], topology_source: "empty"};
  const source = topo.topology_source || "empty", badge = $("topology-source");
  if (badge) badge.textContent = source + " · " + (topo.lanes || []).length + " lanes · " + (topo.cross_lane_edge_count || 0) + " cross-lane transitions";
  let lanes = (topo.lanes || []).map((lane) => ({id: String(lane.id || lane.label || "lane"), title: String(lane.label || lane.title || lane.id || "Lane"), variant: lane.variant || "normal"}));
  let raw = Array.isArray(topo.nodes) ? topo.nodes.map((node) => Object.assign({}, node)) : [];
  if (!lanes.length) { lanes = [{id: "project-workflow", title: String(data.project_id || "Project") + " Workflow", variant: "normal"}]; raw = [{id: "empty-workflow", lane_id: "project-workflow", col: 0, row: 0, title: "No workflow stages discovered", sublabel: source, status: "pending", depends_on: []}]; }
  const nodes = raw.map((node) => { const st = classifyStage(node.status, activeTasks); return {id: String(node.id), laneId: String(node.lane_id || lanes[0].id), col: Number(node.col) || 0, row: Number(node.row) || 0, w: 182, h: 58, title: node.title || node.id, sub: node.sublabel || node.sub || "", status: String(node.status || "pending"), stateKind: st.kind, stateLabel: st.label, stateTone: st.tone, isRunning: st.running, depends: Array.isArray(node.depends_on) ? node.depends_on.map(String) : [], meta: Object.assign({topology_source: source, sublabel: node.sublabel || ""}, node.kind ? {kind: node.kind} : {}, node.tag ? {tag: node.tag} : {}, node.meta || {})}; });
  lanes.forEach((lane) => { let maxRow = -1; nodes.forEach((node) => { if (node.laneId === lane.id) maxRow = Math.max(maxRow, node.row || 0); }); lane.h = Math.max(1, maxRow + 1) * 68 + 16; });
  const edges = (topo.edges || []).map((edge) => ({from: String(edge.from), to: String(edge.to), cross_lane: !!edge.cross_lane, dashed: !!edge.dashed, label: edge.label || ""}));
  const laid = layoutGraph(lanes, nodes, edges, source, Array.isArray(topo.phases) ? topo.phases : []); laid.activeTasks = activeTasks; return laid;
}
function portDy(idx, len) { return Math.max(-18, Math.min(18, Math.round((idx - (len - 1) / 2) * 8))); }
function assignEdgePorts(nodes, edges) {
  const byId = {}; nodes.forEach((node) => { byId[node.id] = node; });
  const forward = (edge) => !!(byId[edge.from] && byId[edge.to] && byId[edge.to].x > byId[edge.from].x);
  nodes.forEach((node) => {
    const out = edges.filter((edge) => edge.from === node.id && forward(edge)).sort((a, b) => (byId[a.to].y - byId[a.from].y) - (byId[b.to].y - byId[b.from].y));
    const inc = edges.filter((edge) => edge.to === node.id && forward(edge)).sort((a, b) => (byId[a.from].y - byId[a.to].y) - (byId[b.from].y - byId[b.to].y));
    out.forEach((edge, idx) => { edge.outDy = portDy(idx, out.length); }); inc.forEach((edge, idx) => { edge.inDy = portDy(idx, inc.length); });
  });
}
function layoutGraph(lanes, nodes, edges, source, phases) {
  const gutter = 148, colW = 272; let maxCol = 0, y = 30; const byId = {};
  lanes.forEach((lane, index) => { lane.y = y; lane.index = index; byId[lane.id] = lane; y += lane.h + 8; });
  nodes.forEach((item) => { maxCol = Math.max(maxCol, item.col || 0); const lane = byId[item.laneId] || lanes[0]; item.x = gutter + item.col * colW; item.y = lane.y + 8 + (item.row || 0) * 68; item.laneTitle = lane.title; });
  assignEdgePorts(nodes, edges);
  return {lanes: lanes, nodes: nodes, edges: edges, phases: phases, maxCol: maxCol, source: source, width: gutter + (maxCol + 1) * colW + 24, height: y + 12};
}
function edgePath(from, to, edge) {
  const port = edge || {};
  if (Math.abs(from.x - to.x) < 8) { const below = to.y >= from.y, x1 = from.x + from.w / 2, y1 = below ? from.y + from.h : from.y, x2 = to.x + to.w / 2, y2 = below ? to.y : to.y + to.h; return "M " + x1 + " " + y1 + " L " + x2 + " " + y2; }
  const forward = to.x > from.x, x1 = forward ? from.x + from.w : from.x, y1 = from.y + from.h / 2 + (port.outDy || 0);
  const x2 = forward ? to.x : to.x + to.w, y2 = to.y + to.h / 2 + (port.inDy || 0), dir = forward ? 1 : -1, sx = x1 + 8 * dir, tx = x2 - 10 * dir, span = Math.max(16, (tx - sx) * dir), bend = Math.min(60, span * 0.48);
  return "M " + x1 + " " + y1 + " L " + sx + " " + y1 + " C " + (sx + bend * dir) + " " + y1 + ", " + (tx - bend * dir) + " " + y2 + ", " + tx + " " + y2 + " L " + x2 + " " + y2;
}
"""
_CLIENT_DRAW = r"""
function edgeStroke(edge) { if (edge.dashed) return ["var(--rose)", "var(--rose)"]; if (edge.cross_lane) return ["var(--accent)", "var(--violet)"]; return ["var(--emerald)", "var(--emerald)"]; }
function paintEdge(svg, edge) {
  const from = graph.nodes.find((item) => item.id === edge.from), to = graph.nodes.find((item) => item.id === edge.to);
  if (!from || !to) return;
  const d = edgePath(from, to, edge), tone = edgeStroke(edge), mark = edge.cross_lane ? " edge-cross" : "";
  const attrs = {d: d, "data-from": edge.from, "data-to": edge.to, "data-cross": edge.cross_lane ? "1" : "0"};
  const path = svgEl("path", Object.assign({class: "edge-path" + mark, stroke: tone[0], "marker-end": "url(#arrowhead)"}, attrs));
  if (edge.dashed) path.setAttribute("stroke-dasharray", "5 4"); if (edge.label) path.setAttribute("data-label", edge.label);
  svg.appendChild(path);
  if (graph.activeTasks > 0 && (from.isRunning || to.isRunning)) svg.appendChild(svgEl("path", Object.assign({class: "edge-flow" + mark, stroke: tone[1]}, attrs)));
}
function paintNode(svg, item) {
  const group = svgEl("g", {class: "node-group node-" + item.stateKind, "data-id": item.id, transform: "translate(" + item.x + " " + item.y + ")"});
  group.appendChild(svgEl("rect", {class: "node-box", width: item.w, height: item.h, rx: 10}));
  group.appendChild(svgEl("circle", {cx: item.w - 14, cy: 14, r: 4, fill: item.stateTone || "var(--muted)", class: item.isRunning ? "node-dot-running" : "node-dot"}));
  [["node-title", 16, clip(item.title, 23)], ["node-sub", 30, clip(item.sub, 27)]].forEach(([cls, y, text]) => { const label = svgEl("text", {class: cls, x: 10, y: y}); label.textContent = text; group.appendChild(label); });
  group.appendChild(svgEl("rect", {x: 10, y: 38, width: 102, height: 16, rx: 8, fill: "var(--panel-2)", stroke: "var(--line)"}));
  const pill = svgEl("text", {class: "phase-pill", x: 16, y: 49}); pill.textContent = clip(item.stateLabel, 16); group.appendChild(pill);
  const tip = svgEl("title"); tip.textContent = item.title + (item.sub ? " — " + item.sub : ""); group.appendChild(tip); group.addEventListener("click", () => focusNode(item.id)); svg.appendChild(group);
}
function drawLaneTitle(svg, lane) {
  const lines = wrapLaneLabel(lane.title), startY = lane.y + (lane.h - (lines.length - 1) * 13) / 2 + 4;
  const title = svgEl("text", {class: "lane-title", x: 18, y: startY});
  const tip = svgEl("title"); tip.textContent = lane.title; title.appendChild(tip);
  lines.forEach((line, idx) => { const span = svgEl("tspan", {x: 18, dy: idx === 0 ? 0 : 13}); span.textContent = line; title.appendChild(span); });
  svg.appendChild(title);
}
function drawSwimlanes(data) {
  const svg = $("swimlane-svg"); if (!svg) return;
  graph = buildGraph(data || {});
  svg.setAttribute("viewBox", "0 0 " + graph.width + " " + graph.height); svg.replaceChildren();
  const defs = svgEl("defs"), marker = svgEl("marker", {id: "arrowhead", markerUnits: "userSpaceOnUse", markerWidth: 9, markerHeight: 7, refX: 8.5, refY: 3.5, orient: "auto"});
  marker.appendChild(svgEl("path", {d: "M0,0.5 L8.5,3.5 L0,6.5 Z", fill: "context-stroke"})); defs.appendChild(marker); svg.appendChild(defs);
  for (let col = 0; col <= graph.maxCol; col += 1) {
    const phase = graph.phases[col] || {}, label = svgEl("text", {class: "phase-pill", x: 148 + col * 272, y: 18});
    label.textContent = phase.label || phase.id || ("Wave " + col); svg.appendChild(label);
  }
  graph.lanes.forEach((lane) => {
    svg.appendChild(svgEl("rect", {class: "lane-bg", x: 8, y: lane.y, width: graph.width - 16, height: lane.h, rx: 12}));
    svg.appendChild(svgEl("rect", {class: "lane-accent", x: 8, y: lane.y, width: 5, height: lane.h}));
    drawLaneTitle(svg, lane);
    svg.appendChild(svgEl("line", {class: "lane-sep", x1: 140, y1: lane.y, x2: 140, y2: lane.y + lane.h}));
  });
  graph.edges.forEach((edge) => paintEdge(svg, edge)); graph.nodes.forEach((item) => paintNode(svg, item)); applyZoom();
  if (selectedNodeId && graph.nodes.some((item) => item.id === selectedNodeId)) focusNode(selectedNodeId); else { paintPassport(null); syncEdges(null); }
}
function applyZoom() { const svg = $("swimlane-svg"); if (!svg || !graph.width) return; svg.setAttribute("width", String(Math.round(graph.width * zoom))); svg.setAttribute("height", String(Math.round(graph.height * zoom))); }
function chips(values) { const list = values.filter(Boolean); return list.length ? list.map((item) => "<span class='chip'>" + esc(item) + "</span>").join("") : "<span class='chip'>none</span>"; }
function paintPassport(item) {
  const panel = $("passport-panel"); if (!panel) return;
  if (!item) { panel.innerHTML = "<div class='passport-card'><h3>Semantic Passport</h3><p class='muted'>Select a node to inspect swimlane, status, dependencies, and metadata.</p></div>"; return; }
  const down = graph.edges.filter((edge) => edge.from === item.id).map((edge) => edge.to);
  const up = item.depends && item.depends.length ? item.depends : graph.edges.filter((edge) => edge.to === item.id).map((edge) => edge.from);
  const rows = Object.entries(item.meta || {}).map(([key, val]) => "<div><dt>" + esc(key) + "</dt><dd>" + shown(val) + "</dd></div>").join("");
  const tone = /open|aligned|clear|accepted|active|ready/i.test(item.status) ? "badge-ok" : "badge-warn";
  const source = (item.meta && item.meta.topology_source) || graph.source || "";
  panel.innerHTML = "<div class='passport-card'><h3>" + esc(item.title) + "</h3><p>Swimlane</p><p>" + esc(item.laneTitle) + "</p><p>Status <span class='badge " + tone + "'>" + esc(item.status) + "</span></p><p>effective_state</p><p>" + esc(item.stateLabel || "") + "</p><p>topology_source</p><p>" + esc(source) + "</p><p>Sublabel</p><p>" + esc(item.sub || "") + "</p><p>Upstream depends_on</p><div class='chip-list'>" + chips(up.map(String)) + "</div><p>Downstream</p><div class='chip-list'>" + chips(down) + "</div><dl class='kv-list'>" + rows + "</dl></div>";
}
function syncEdges(activeId) {
  const only = $("cross-lane-only") && $("cross-lane-only").checked;
  document.querySelectorAll("#swimlane-svg .edge-path, #swimlane-svg .edge-flow").forEach((path) => {
    const linked = !!activeId && (path.getAttribute("data-from") === activeId || path.getAttribute("data-to") === activeId), intra = path.getAttribute("data-cross") !== "1";
    path.classList.toggle("highlighted", linked && !(only && intra)); path.classList.toggle("dimmed", (activeId ? !linked : false) || (only && intra));
  });
}
function focusNode(id) {
  selectedNodeId = id; const near = new Set([id]);
  const item = graph.nodes.find((node) => node.id === id);
  (item && item.depends || []).forEach((dep) => near.add(String(dep)));
  graph.edges.forEach((edge) => { if (edge.from === id || edge.to === id) { near.add(edge.from); near.add(edge.to); } });
  document.querySelectorAll("#swimlane-svg .node-group").forEach((group) => { const on = near.has(group.getAttribute("data-id")); group.classList.toggle("dimmed", !on); group.classList.toggle("selected", group.getAttribute("data-id") === id); });
  syncEdges(id); paintPassport(item || null);
}
"""
_CLIENT_UI = r"""
function setText(id, value) { const node = $(id); if (!node) return; (node.querySelector("[data-value], strong, b") || node).textContent = String(value); }
function cell(row, child) { const td = document.createElement("td"); if (child) td.appendChild(child); row.appendChild(td); return td; }
function drawPools(pools) {
  const body = $("pools"); if (!body) return; body.replaceChildren();
  const list = Array.isArray(pools) ? pools : [], maxWeight = Math.max(1, ...list.map((pool) => Number(pool.usage_weight) || 0));
  list.forEach((pool) => {
    const row = document.createElement("tr"); row.dataset.pool = pool.backend_pool_id;
    const name = document.createElement("td"); name.textContent = pool.backend_pool_id; row.appendChild(name);
    const enabled = document.createElement("input"); enabled.type = "checkbox"; enabled.checked = pool.configured_enabled ?? pool.allowed; cell(row, enabled);
    const weight = document.createElement("input"); weight.type = "number"; weight.min = "0"; weight.step = "any"; weight.value = pool.usage_weight;
    const meter = document.createElement("div"), fill = document.createElement("div");
    meter.className = "weight-meter"; fill.className = "weight-fill"; fill.style.width = Math.min(100, ((Number(pool.usage_weight) || 0) / maxWeight) * 100) + "%"; meter.appendChild(fill); cell(row, weight).appendChild(meter);
    const badge = document.createElement("span"); badge.className = "badge " + (pool.gate_status === "open" ? "badge-ok" : "badge-warn"); badge.textContent = pool.gate_status || ""; cell(row, badge);
    const limit = document.createElement("td"); limit.textContent = String(pool.concurrency_limit ?? ""); row.appendChild(limit); body.appendChild(row);
  });
}
function fillControls(view) {
  const effective = view.effective || {}, source = view.provenance || {};
  const put = (id, val) => { if ($(id)) $(id).value = val; }, show = (id, val) => { if ($(id)) $(id).textContent = val; };
  put("idle", effective.watchdog_idle_timeout_sec ?? ""); put("wall", effective.watchdog_wall_timeout_sec ?? ""); put("mode", effective.mode || "observe");
  show("idle-source", source.watchdog_idle_timeout_sec || ""); show("wall-source", source.watchdog_wall_timeout_sec || ""); show("mode-source", source.mode || "");
  put("swimlanes-json", JSON.stringify(effective.swimlanes || [], null, 2)); put("stages-json", JSON.stringify(effective.workflow_stages || [], null, 2));
  show("swimlanes-source", source.swimlanes || "default");
}
function fillSwitcher(data) {
  const node = $("bound-root"); if (node) node.textContent = (data.bound_project && data.bound_project.target_root) || (data.config_view && data.config_view.project_root) || "";
  const switcher = $("project-switcher"), current = String(data.project_id || ""); if (!switcher) return; switcher.replaceChildren();
  (data.registered_projects || []).forEach((row) => { const opt = document.createElement("option"); opt.value = row.project_id; opt.textContent = row.project_id; opt.selected = row.project_id === current; switcher.appendChild(opt); });
}
function syncArchifyLinks() {
  const href = withProj("/archify/workflow"), frame = $("archify-frame"); if (frame) frame.dataset.src = href;
  document.querySelectorAll('a[href*="/archify/workflow"]').forEach((link) => { link.href = href; });
}
function render(data) {
  snapshot = data; if (data.project_id && $("project-title")) $("project-title").textContent = String(data.project_id);
  fillSwitcher(data); syncArchifyLinks(); if ($("digest")) $("digest").textContent = (data.config_view || {}).effective_digest || "";
  const tel = data.dev_execution_telemetry || {}, devNode = $("dev-exec-status");
  if (devNode) devNode.textContent = Number(tel.active_count) > 0 ? ("Dev Tasks: " + tel.active_count + " running (Watchdog armed)") : (tel.execution_state === "watchdog_intervened" ? ("Dev Tasks: Idle (" + tel.recent_timeout_kills + " watchdog timeout kills)") : "Dev Tasks: Idle (0 running)");
  const pools = data.pools || [], watch = ((data.multi_agent_collaboration || {}).watchdog_summary) || {}, topo = data.swimlane_topology || {lanes: [], nodes: []};
  setText("kpi-pools", pools.filter((pool) => pool.gate_status === "open" || pool.allowed).length + "/" + pools.length);
  setText("kpi-slices", (topo.nodes || []).length + " stages / " + (topo.lanes || []).length + " lanes");
  setText("kpi-watchdog", (watch.completed_count || 0) + "/" + (watch.total_invocations || 0)); setText("kpi-quorum", (topo.cross_lane_edge_count || 0) + " cross-lane");
  if (!dirty) { drawPools(pools); fillControls(data.config_view || {}); }
  drawSwimlanes(data);
}
function jsonPatch(id, key) {
  const node = $(id); if (!node) return undefined;
  const prior = ((((snapshot || {}).config_view || {}).effective || {})[key]) || [], text = String(node.value || "").trim();
  if (!text) return JSON.stringify(prior) === "[]" ? undefined : [];
  const parsed = JSON.parse(text); if (!Array.isArray(parsed)) throw Error(id + " must be a JSON array");
  return JSON.stringify(parsed) !== JSON.stringify(prior) || parsed.length ? parsed : undefined;
}
function patch() {
  const gates = {}, weights = {}, body = {pool_gates: gates, pool_usage_weights: weights, mode: $("mode").value, watchdog_idle_timeout_sec: Number($("idle").value), watchdog_wall_timeout_sec: Number($("wall").value)};
  for (const row of $("pools").rows) { const inputs = row.querySelectorAll("input"); gates[row.dataset.pool] = inputs[0].checked; weights[row.dataset.pool] = Number(inputs[1].value); }
  const lanes = jsonPatch("swimlanes-json", "swimlanes"), stages = jsonPatch("stages-json", "workflow_stages");
  if (lanes !== undefined) body.swimlanes = lanes; if (stages !== undefined) body.workflow_stages = stages;
  return body;
}
function seatCard(role, cand) {
  const bits = cand && typeof cand === "object" ? [cand.profile_id, cand.origin_family, cand.backend_pool_id] : [cand];
  return "<article class='seat-card'><h3>" + esc(role) + "</h3><p>" + esc(bits.filter(Boolean).join(" · ") || "seat") + "</p></article>";
}
function impactCards(result) {
  const fields = (result.changed_fields || []).map((row) => "<span class='badge'>" + esc(row.field) + "</span>").join(""), alloc = result.allocation_preview;
  let seats = "<p class='muted'>Allocation preview waits for candidate profiles.</p>";
  if (alloc && alloc.ok === false) seats = "<p class='badge badge-warn'>" + esc(alloc.hold_reason || "hold") + "</p>";
  else if (alloc && alloc.allocation) {
    const cards = [];
    Object.entries(alloc.allocation.exec_assignments || {}).forEach(([role, cand]) => cards.push(seatCard(role, cand)));
    Object.entries(alloc.allocation.audit_assignments || {}).forEach(([role, cand]) => cards.push(seatCard(role, cand)));
    seats = "<div class='studio-grid'>" + (cards.join("") || "<p class='muted'>No seats assigned.</p>") + "</div>";
  }
  return "<div class='diff-grid'><article class='diff-card'><h3>Changed Fields</h3><div class='chip-list'>" + (fields || "<span class='chip'>none</span>") + "</div></article><article class='diff-card'><h3>Seat Routing Allocation Preview</h3>" + seats + "</article></div>";
}
function auditFlag(ok) { if (ok === true) return "<span class='badge badge-ok'>pass</span>"; if (ok === false) return "<span class='badge badge-warn'>hold</span>"; return "<span class='badge'>n/a</span>"; }
function auditCards(audit) {
  const rows = [["Architecture Modules", audit.architecture && audit.architecture.aligned], ["Links & Assets", audit.links_and_assets && audit.links_and_assets.ok], ["CLI Coverage", audit.cli_doc_coverage && audit.cli_doc_coverage.ok], ["Code Bindings", audit.code_doc_bindings ? audit.code_doc_bindings.aligned : null], ["Doc Hygiene", audit.doc_hygiene ? audit.doc_hygiene.ok : null]];
  const cards = rows.map(([label, ok]) => "<article class='diff-card'><h3>" + label + "</h3>" + auditFlag(ok) + "</article>").join("");
  return "<p><span class='" + (audit.aligned ? "badge badge-ok" : "badge badge-warn") + "'>" + (audit.aligned ? "aligned" : "needs review") + "</span></p><div class='diff-grid'>" + cards + "</div>";
}
async function post(path, body) {
  const response = await fetch(path, {method: "POST", body: JSON.stringify(body), headers: {"Content-Type": "application/json", "X-Coop-Session-Token": token}});
  const value = await response.json(); if (!response.ok) throw Error(value.error || response.status); return value;
}
async function refresh() { const response = await fetch(withProj("/api/v1/snapshot"), {cache: "no-store"}); if (!response.ok) throw Error("Snapshot unavailable"); render(await response.json()); }
function markDirty() { dirty = true; preview = null; if ($("apply")) $("apply").disabled = true; }
function clearPreview() { preview = null; if ($("apply")) $("apply").disabled = true; }
async function onPreview() {
  try {
    const request = {patch: patch(), target_scope: $("scope").value, project_id: activeProject || undefined}, result = await post("/api/v1/config/preview", request);
    preview = {request: request, sha: result.base_sha256}; $("apply").disabled = false; $("impact").innerHTML = impactCards(result);
  } catch (error) { $("impact").textContent = String(error); }
}
function reloadArchify() { const frame = $("archify-frame"); if (!frame || frame.dataset.loaded !== "1") return; const base = withProj("/archify/workflow"); frame.dataset.src = base; frame.src = base + (base.includes("?") ? "&" : "?") + "rev=" + Date.now(); }
async function onApply() {
  if (!preview) return;
  try {
    await post("/api/v1/config/apply", Object.assign({}, preview.request, {expected_sha256: preview.sha, project_id: activeProject || undefined}));
    preview = null; dirty = false; $("apply").disabled = true; await refresh(); $("impact").innerHTML = "<p class='badge badge-ok'>Applied</p>"; reloadArchify();
  } catch (error) { $("impact").textContent = String(error); }
}
async function onAudit() { try { $("audit-result").innerHTML = auditCards(await post("/api/v1/docs/audit", {project_id: activeProject || undefined})); } catch (error) { $("audit-result").textContent = String(error); } }
function showArchify() { const frame = $("archify-frame"); if (!frame || frame.dataset.loaded === "1") return; frame.dataset.src = withProj("/archify/workflow"); frame.src = frame.dataset.src; frame.dataset.loaded = "1"; }
function bindTabs() {
  document.querySelectorAll("[data-tab]").forEach((button) => button.addEventListener("click", () => {
    document.querySelectorAll("[data-tab]").forEach((item) => item.classList.toggle("active", item === button));
    TAB_PANES.forEach((id) => { const pane = $(id); if (pane) pane.classList.toggle("hidden", id !== button.dataset.tab); }); if (button.dataset.tab === "view-archify") showArchify();
  }));
}
function setConnection(text, kind) { const node = $("connection"); if (!node) return; node.textContent = text; node.className = "badge " + kind; }
function bindUi() {
  const root = document.documentElement, toggle = $("theme-toggle");
  if (!root.dataset.theme) root.dataset.theme = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  if (toggle) toggle.addEventListener("click", () => { root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark"; toggle.setAttribute("aria-pressed", root.dataset.theme === "dark" ? "true" : "false"); });
  if ($("zoom-in")) $("zoom-in").addEventListener("click", () => { zoom = Math.min(2.4, zoom + 0.15); applyZoom(); }); if ($("zoom-out")) $("zoom-out").addEventListener("click", () => { zoom = Math.max(0.4, zoom - 0.15); applyZoom(); });
  if ($("zoom-reset")) $("zoom-reset").addEventListener("click", () => { zoom = 1; applyZoom(); }); if ($("cross-lane-only")) $("cross-lane-only").addEventListener("change", () => { if (selectedNodeId) focusNode(selectedNodeId); else syncEdges(null); });
  bindTabs(); ["idle", "wall", "mode", "swimlanes-json", "stages-json"].forEach((id) => { if ($(id)) $(id).addEventListener("input", markDirty); });
  if ($("pools")) $("pools").addEventListener("input", markDirty); if ($("scope")) $("scope").addEventListener("change", clearPreview);
  if ($("preview")) $("preview").addEventListener("click", onPreview); if ($("apply")) $("apply").addEventListener("click", onApply); if ($("audit")) $("audit").addEventListener("click", onAudit);
  const switcher = $("project-switcher");
  if (switcher) switcher.addEventListener("change", () => { activeProject = switcher.value; history.replaceState(null, "", withProj("/")); dirty = false; preview = null; syncArchifyLinks(); connectEvents(); refresh().catch((error) => { if ($("impact")) $("impact").textContent = String(error); }); reloadArchify(); });
  syncArchifyLinks(); connectEvents(); refresh().catch((error) => { if ($("impact")) $("impact").textContent = String(error); });
}
function connectEvents() {
  if (eventStream) eventStream.close(); eventStream = new EventSource(withProj("/api/v1/events"));
  eventStream.onopen = () => setConnection("Monitor: Connected", "badge-ok"); eventStream.onerror = () => setConnection("Reconnecting", "badge-warn");
  eventStream.addEventListener("snapshot", (event) => { try { render(JSON.parse(event.data)); } catch (error) { if ($("impact")) $("impact").textContent = String(error); } });
}
bindUi();
"""
def get_dashboard_client_js() -> str:
    """Return the vanilla swimlane studio client script."""
    parts = (_CLIENT_BOOT, _CLIENT_GRAPH, _CLIENT_DRAW, _CLIENT_UI)
    return "\n".join(part.strip("\n") for part in parts)
