"""Browser client for the interactive swimlane dashboard."""
_CLIENT_BOOT = r"""
function $(id) { return document.getElementById(id); }
const tokenNode = document.querySelector('meta[name="coop-session-token"]');
const token = tokenNode ? tokenNode.content : "";
let snapshot = null, preview = null, dirty = false, selectedNodeId = null, zoom = 1, eventStream = null;
let graph = {nodes: [], edges: [], lanes: [], width: 0, height: 0, maxCol: 0, source: ""};
const TAB_PANES = ["view-swimlane", "view-archify", "view-config"];
let activeProject = new URLSearchParams(location.search).get("project") || "";
function withProj(url) { return activeProject ? url + (url.includes("?") ? "&" : "?") + "project=" + encodeURIComponent(activeProject) : url; }
function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;"}[ch]));
}
function clip(value, size) { const text = String(value ?? ""); return text.length > size ? text.slice(0, size - 1) + "..." : text; }
function svgEl(name, attrs) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", name);
  Object.entries(attrs || {}).forEach(([key, val]) => node.setAttribute(key, String(val)));
  return node;
}
function shown(value) { return esc(value && typeof value === "object" ? JSON.stringify(value) : value); }
"""
_CLIENT_GRAPH = r"""
function buildGraph(data) {
  const topo = data.swimlane_topology || {lanes: [], nodes: [], edges: [], topology_source: "empty"};
  const source = topo.topology_source || "empty";
  const badge = $("topology-source");
  if (badge) badge.textContent = source + " · " + (topo.lanes || []).length + " lanes · " + (topo.cross_lane_edge_count || 0) + " cross-lane transitions";
  let lanes = (topo.lanes || []).map((lane) => ({id: String(lane.id || lane.label || "lane"), title: String(lane.label || lane.title || lane.id || "Lane"), variant: lane.variant || "normal"}));
  let raw = Array.isArray(topo.nodes) ? topo.nodes.map((node) => Object.assign({}, node)) : [];
  if (!lanes.length) {
    lanes = [{id: "project-workflow", title: String(data.project_id || "Project") + " Workflow", variant: "normal"}];
    raw = [{id: "empty-workflow", lane_id: "project-workflow", col: 0, row: 0, title: "No workflow stages discovered", sublabel: source, status: "pending", depends_on: []}];
  }
  const nodes = raw.map((node) => ({
    id: String(node.id), laneId: String(node.lane_id || lanes[0].id), col: Number(node.col) || 0, row: Number(node.row) || 0, w: 236, h: 64,
    title: node.title || node.id, sub: node.sublabel || node.sub || "", status: String(node.status || "pending"),
    depends: Array.isArray(node.depends_on) ? node.depends_on.map(String) : [],
    meta: Object.assign({topology_source: source, sublabel: node.sublabel || ""}, node.kind ? {kind: node.kind} : {}, node.tag ? {tag: node.tag} : {}, node.meta || {})
  }));
  lanes.forEach((lane) => { let maxRow = -1; nodes.forEach((node) => { if (node.laneId === lane.id) maxRow = Math.max(maxRow, node.row || 0); }); lane.h = Math.max(1, maxRow + 1) * 76 + 46; });
  const edges = (topo.edges || []).map((edge) => ({from: String(edge.from), to: String(edge.to), cross_lane: !!edge.cross_lane, dashed: !!edge.dashed, label: edge.label || ""}));
  return layoutGraph(lanes, nodes, edges, source, Array.isArray(topo.phases) ? topo.phases : []);
}
function layoutGraph(lanes, nodes, edges, source, phases) {
  const gutter = 300, colW = 252; let maxCol = 0, y = 30; const byId = {};
  lanes.forEach((lane, index) => { lane.y = y; lane.index = index; byId[lane.id] = lane; y += lane.h + 8; });
  nodes.forEach((item) => {
    maxCol = Math.max(maxCol, item.col || 0);
    const lane = byId[item.laneId] || lanes[0];
    item.x = gutter + item.col * colW; item.y = lane.y + 28 + (item.row || 0) * 76; item.laneTitle = lane.title;
  });
  return {lanes: lanes, nodes: nodes, edges: edges, phases: phases, maxCol: maxCol, source: source, width: gutter + (maxCol + 1) * colW + 24, height: y + 12};
}
function edgePath(from, to) {
  const vertical = Math.abs(from.x - to.x) < 8 && to.y >= from.y;
  const x1 = vertical ? from.x + from.w / 2 : from.x + from.w, y1 = vertical ? from.y + from.h : from.y + from.h / 2;
  const x2 = vertical ? to.x + to.w / 2 : to.x, y2 = vertical ? to.y : to.y + to.h / 2;
  const bend = Math.max(28, Math.abs((vertical ? y2 - y1 : x2 - x1)) * 0.42), c1x = vertical ? x1 : x1 + bend, c1y = vertical ? y1 + bend : y1, c2x = vertical ? x2 : x2 - bend, c2y = vertical ? y2 - bend : y2;
  return "M " + x1 + " " + y1 + " C " + c1x + " " + c1y + ", " + c2x + " " + c2y + ", " + x2 + " " + y2;
}
"""
_CLIENT_DRAW = r"""
function edgeStroke(edge) {
  if (edge.dashed) return ["var(--rose)", "var(--rose)"];
  if (edge.cross_lane) return ["var(--accent)", "var(--violet)"];
  return ["var(--emerald)", "var(--emerald)"];
}
function paintEdge(svg, edge) {
  const from = graph.nodes.find((item) => item.id === edge.from), to = graph.nodes.find((item) => item.id === edge.to);
  if (!from || !to) return;
  const d = edgePath(from, to), tone = edgeStroke(edge), mark = edge.cross_lane ? " edge-cross" : "";
  const attrs = {d: d, "data-from": edge.from, "data-to": edge.to, "data-cross": edge.cross_lane ? "1" : "0"};
  const path = svgEl("path", Object.assign({class: "edge-path" + mark, stroke: tone[0], "marker-end": "url(#arrowhead)"}, attrs));
  if (edge.dashed) path.setAttribute("stroke-dasharray", "5 4"); if (edge.label) path.setAttribute("data-label", edge.label);
  svg.appendChild(path); svg.appendChild(svgEl("path", Object.assign({class: "edge-flow" + mark, stroke: tone[1]}, attrs)));
}
function paintNode(svg, item) {
  const group = svgEl("g", {class: "node-group", "data-id": item.id, transform: "translate(" + item.x + " " + item.y + ")"});
  const tone = /open|aligned|clear|accepted|active|ready/i.test(item.status) ? "var(--emerald)" : (/pause|block|hold|unaligned/i.test(item.status) ? "var(--rose)" : "var(--amber)");
  group.appendChild(svgEl("rect", {class: "node-box", width: item.w, height: item.h, rx: 10}));
  group.appendChild(svgEl("circle", {cx: item.w - 14, cy: 14, r: 4, fill: tone}));
  [["node-title", 18, clip(item.title, 32)], ["node-sub", 34, clip(item.sub, 36)]].forEach(([cls, y, text]) => { const label = svgEl("text", {class: cls, x: 10, y: y}); label.textContent = text; group.appendChild(label); });
  group.appendChild(svgEl("rect", {x: 10, y: 42, width: 84, height: 16, rx: 8, fill: "var(--panel-2)", stroke: "var(--line)"}));
  const pill = svgEl("text", {class: "phase-pill", x: 16, y: 54}); pill.textContent = clip(item.status, 14); group.appendChild(pill);
  group.addEventListener("click", () => focusNode(item.id)); svg.appendChild(group);
}
function drawSwimlanes(data) {
  const svg = $("swimlane-svg"); if (!svg) return;
  graph = buildGraph(data || {});
  svg.setAttribute("viewBox", "0 0 " + graph.width + " " + graph.height); svg.replaceChildren();
  const defs = svgEl("defs"), marker = svgEl("marker", {id: "arrowhead", markerWidth: 8, markerHeight: 8, refX: 7, refY: 3, orient: "auto"});
  marker.appendChild(svgEl("path", {d: "M0,0 L8,3 L0,6 Z", fill: "var(--muted)"})); defs.appendChild(marker); svg.appendChild(defs);
  for (let col = 0; col <= graph.maxCol; col += 1) {
    const phase = graph.phases[col] || {}, label = svgEl("text", {class: "phase-pill", x: 300 + col * 252, y: 18});
    label.textContent = phase.label || phase.id || ("Wave " + col); svg.appendChild(label);
  }
  graph.lanes.forEach((lane) => {
    svg.appendChild(svgEl("rect", {class: "lane-bg", x: 8, y: lane.y, width: graph.width - 16, height: lane.h, rx: 12}));
    svg.appendChild(svgEl("rect", {class: "lane-accent", x: 8, y: lane.y, width: 5, height: lane.h}));
    const title = svgEl("text", {class: "lane-title", x: 18, y: lane.y + 20}); title.textContent = lane.title; svg.appendChild(title);
  });
  graph.edges.forEach((edge) => paintEdge(svg, edge)); graph.nodes.forEach((item) => paintNode(svg, item)); applyZoom();
  if (selectedNodeId && graph.nodes.some((item) => item.id === selectedNodeId)) focusNode(selectedNodeId); else { paintPassport(null); syncEdges(null); }
}
function applyZoom() {
  const svg = $("swimlane-svg"); if (!svg || !graph.width) return;
  svg.setAttribute("width", String(Math.round(graph.width * zoom))); svg.setAttribute("height", String(Math.round(graph.height * zoom)));
}
function chips(values) { const list = values.filter(Boolean); return list.length ? list.map((item) => "<span class='chip'>" + esc(item) + "</span>").join("") : "<span class='chip'>none</span>"; }
function paintPassport(item) {
  const panel = $("passport-panel"); if (!panel) return;
  if (!item) { panel.innerHTML = "<div class='passport-card'><h3>Semantic Passport</h3><p class='muted'>Select a node to inspect swimlane, status, dependencies, and metadata.</p></div>"; return; }
  const down = graph.edges.filter((edge) => edge.from === item.id).map((edge) => edge.to);
  const up = item.depends && item.depends.length ? item.depends : graph.edges.filter((edge) => edge.to === item.id).map((edge) => edge.from);
  const rows = Object.entries(item.meta || {}).map(([key, val]) => "<div><dt>" + esc(key) + "</dt><dd>" + shown(val) + "</dd></div>").join("");
  const tone = /open|aligned|clear|accepted|active|ready/i.test(item.status) ? "badge-ok" : "badge-warn";
  const source = (item.meta && item.meta.topology_source) || graph.source || "";
  panel.innerHTML = "<div class='passport-card'><h3>" + esc(item.title) + "</h3><p>Swimlane</p><p>" + esc(item.laneTitle) + "</p><p>Status <span class='badge " + tone + "'>" + esc(item.status) + "</span></p><p>topology_source</p><p>" + esc(source) + "</p><p>Sublabel</p><p>" + esc(item.sub || "") + "</p><p>Upstream depends_on</p><div class='chip-list'>" + chips(up.map(String)) + "</div><p>Downstream</p><div class='chip-list'>" + chips(down) + "</div><dl class='kv-list'>" + rows + "</dl></div>";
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
    meter.className = "weight-meter"; fill.className = "weight-fill"; fill.style.width = Math.min(100, ((Number(pool.usage_weight) || 0) / maxWeight) * 100) + "%";
    meter.appendChild(fill); cell(row, weight).appendChild(meter);
    const badge = document.createElement("span"); badge.className = "badge " + (pool.gate_status === "open" ? "badge-ok" : "badge-warn"); badge.textContent = pool.gate_status || ""; cell(row, badge);
    const limit = document.createElement("td"); limit.textContent = String(pool.concurrency_limit ?? ""); row.appendChild(limit); body.appendChild(row);
  });
}
function fillControls(view) {
  const effective = view.effective || {}, source = view.provenance || {};
  if ($("idle")) $("idle").value = effective.watchdog_idle_timeout_sec ?? ""; if ($("wall")) $("wall").value = effective.watchdog_wall_timeout_sec ?? "";
  if ($("mode")) $("mode").value = effective.mode || "observe"; if ($("idle-source")) $("idle-source").textContent = source.watchdog_idle_timeout_sec || "";
  if ($("wall-source")) $("wall-source").textContent = source.watchdog_wall_timeout_sec || ""; if ($("mode-source")) $("mode-source").textContent = source.mode || "";
  if ($("swimlanes-json")) $("swimlanes-json").value = JSON.stringify(effective.swimlanes || [], null, 2);
  if ($("stages-json")) $("stages-json").value = JSON.stringify(effective.workflow_stages || [], null, 2);
  if ($("swimlanes-source")) $("swimlanes-source").textContent = source.swimlanes || "default";
}
function fillSwitcher(data) {
  const node = $("bound-root");
  if (node) node.textContent = (data.bound_project && data.bound_project.target_root) || (data.config_view && data.config_view.project_root) || "";
  const switcher = $("project-switcher"), current = String(data.project_id || ""); if (!switcher) return;
  switcher.replaceChildren();
  (data.registered_projects || []).forEach((row) => { const opt = document.createElement("option"); opt.value = row.project_id; opt.textContent = row.project_id; opt.selected = row.project_id === current; switcher.appendChild(opt); });
}
function syncArchifyLinks() {
  const href = withProj("/archify/workflow"), frame = $("archify-frame"); if (frame) frame.dataset.src = href;
  document.querySelectorAll('a[href*="/archify/workflow"]').forEach((link) => { link.href = href; });
}
function render(data) {
  snapshot = data;
  if (data.project_id && $("project-title")) $("project-title").textContent = String(data.project_id);
  fillSwitcher(data); syncArchifyLinks();
  if ($("digest")) $("digest").textContent = (data.config_view || {}).effective_digest || "";
  const tel = data.dev_execution_telemetry || {}, devNode = $("dev-exec-status");
  if (devNode) devNode.textContent = Number(tel.active_count) > 0 ? ("Dev Tasks: " + tel.active_count + " running (Watchdog armed)") : (tel.execution_state === "watchdog_intervened" ? ("Dev Tasks: Idle (" + tel.recent_timeout_kills + " watchdog timeout kills)") : "Dev Tasks: Idle (0 running)");
  const pools = data.pools || [], watch = ((data.multi_agent_collaboration || {}).watchdog_summary) || {};
  const topo = data.swimlane_topology || {lanes: [], nodes: []};
  setText("kpi-pools", pools.filter((pool) => pool.gate_status === "open" || pool.allowed).length + "/" + pools.length);
  setText("kpi-slices", (topo.nodes || []).length + " stages / " + (topo.lanes || []).length + " lanes");
  setText("kpi-watchdog", (watch.completed_count || 0) + "/" + (watch.total_invocations || 0));
  setText("kpi-quorum", (topo.cross_lane_edge_count || 0) + " cross-lane");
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
  if (lanes !== undefined) body.swimlanes = lanes;
  if (stages !== undefined) body.workflow_stages = stages;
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
function reloadArchify() {
  const frame = $("archify-frame"); if (!frame || frame.dataset.loaded !== "1") return;
  const base = withProj("/archify/workflow"); frame.dataset.src = base; frame.src = base + (base.includes("?") ? "&" : "?") + "rev=" + Date.now();
}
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
    TAB_PANES.forEach((id) => { const pane = $(id); if (pane) pane.classList.toggle("hidden", id !== button.dataset.tab); });
    if (button.dataset.tab === "view-archify") showArchify();
  }));
}
function setConnection(text, kind) { const node = $("connection"); if (!node) return; node.textContent = text; node.className = "badge " + kind; }
function bindUi() {
  const root = document.documentElement, toggle = $("theme-toggle");
  if (!root.dataset.theme) root.dataset.theme = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  if (toggle) toggle.addEventListener("click", () => { root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark"; toggle.setAttribute("aria-pressed", root.dataset.theme === "dark" ? "true" : "false"); });
  if ($("zoom-in")) $("zoom-in").addEventListener("click", () => { zoom = Math.min(2.4, zoom + 0.15); applyZoom(); }); if ($("zoom-out")) $("zoom-out").addEventListener("click", () => { zoom = Math.max(0.4, zoom - 0.15); applyZoom(); });
  if ($("zoom-reset")) $("zoom-reset").addEventListener("click", () => { zoom = 1; applyZoom(); });
  if ($("cross-lane-only")) $("cross-lane-only").addEventListener("change", () => { if (selectedNodeId) focusNode(selectedNodeId); else syncEdges(null); });
  bindTabs();
  ["idle", "wall", "mode", "swimlanes-json", "stages-json"].forEach((id) => { if ($(id)) $(id).addEventListener("input", markDirty); });
  if ($("pools")) $("pools").addEventListener("input", markDirty);
  if ($("scope")) $("scope").addEventListener("change", clearPreview);
  if ($("preview")) $("preview").addEventListener("click", onPreview);
  if ($("apply")) $("apply").addEventListener("click", onApply);
  if ($("audit")) $("audit").addEventListener("click", onAudit);
  const switcher = $("project-switcher");
  if (switcher) switcher.addEventListener("change", () => {
    activeProject = switcher.value; history.replaceState(null, "", withProj("/")); dirty = false; preview = null;
    syncArchifyLinks(); connectEvents(); refresh().catch((error) => { if ($("impact")) $("impact").textContent = String(error); }); reloadArchify();
  });
  syncArchifyLinks(); connectEvents();
  refresh().catch((error) => { if ($("impact")) $("impact").textContent = String(error); });
}
function connectEvents() {
  if (eventStream) eventStream.close();
  eventStream = new EventSource(withProj("/api/v1/events"));
  eventStream.onopen = () => setConnection("Monitor: Connected", "badge-ok"); eventStream.onerror = () => setConnection("Reconnecting", "badge-warn");
  eventStream.addEventListener("snapshot", (event) => { try { render(JSON.parse(event.data)); } catch (error) { if ($("impact")) $("impact").textContent = String(error); } });
}
bindUi();
"""
def get_dashboard_client_js() -> str:
    """Return the vanilla swimlane studio client script."""
    parts = (_CLIENT_BOOT, _CLIENT_GRAPH, _CLIENT_DRAW, _CLIENT_UI)
    return "\n".join(part.strip("\n") for part in parts)
