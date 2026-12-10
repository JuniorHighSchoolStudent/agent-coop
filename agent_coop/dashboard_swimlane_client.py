"""Browser client for the interactive swimlane dashboard."""

_CLIENT_BOOT = r"""
function $(id) { return document.getElementById(id); }
const tokenNode = document.querySelector('meta[name="coop-session-token"]');
const token = tokenNode ? tokenNode.content : "";
let snapshot = null, preview = null, dirty = false, selectedNodeId = null, zoom = 1;
let graph = {nodes: [], edges: [], lanes: [], width: 0, height: 0, maxCol: 0};
const TAB_PANES = ["view-swimlane", "view-archify", "view-config"];
function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;"}[ch]));
}
function clip(value, size) { const text = String(value ?? ""); return text.length > size ? text.slice(0, size - 1) + "..." : text; }
function svgEl(name, attrs) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", name);
  Object.entries(attrs || {}).forEach(([key, val]) => node.setAttribute(key, String(val)));
  return node;
}
function sliceId(item) { return String(item.item_id || item.roadmap_item_id || item.id || "slice"); }
function depList(item) { return Array.isArray(item.depends_on) ? item.depends_on.map(String) : []; }
function sliceRank(items) {
  const by = {}, memo = {}, seen = {};
  items.forEach((item) => { by[sliceId(item)] = item; });
  const rank = (id) => {
    if (id in memo) return memo[id];
    if (seen[id]) return 0;
    seen[id] = 1;
    const deps = by[id] ? depList(by[id]) : [];
    const value = deps.length ? 1 + Math.max(...deps.map((dep) => (by[dep] ? rank(dep) : 0))) : 0;
    seen[id] = 0; memo[id] = value; return value;
  };
  items.forEach((item) => rank(sliceId(item)));
  return memo;
}
function addNode(nodes, spec) { nodes.push(Object.assign({w: 236, h: 64, row: 0, meta: {}, depends: []}, spec)); }
function linkEdge(edges, from, to, dashed) { edges.push({from: from, to: to, dashed: !!dashed}); }
"""

_CLIENT_GRAPH = r"""
function buildGraph(data) {
  const lanes = ["Layered Config & Pool Gates", "Wave-Parallel Roadmap & Dependency DAG", "Disjoint Workers, WAL & Watchdog", "Cross-Family Quorum & Governed Docs", "Blockers & Rework Loop"].map((title) => ({title: title, h: 128}));
  const nodes = [], edges = [], view = data.config_view || {}, eff = view.effective || {};
  const digest = String(view.effective_digest || data.snapshot_revision_digest || ""), mode = eff.mode || "observe";
  addNode(nodes, {id: "cfg-core", lane: 0, col: 0, title: "cfg-core", sub: mode + " " + digest.slice(0, 12), status: mode, meta: {mode: mode, digest: digest.slice(0, 16)}});
  const pools = Array.isArray(data.pools) ? data.pools.slice(0, 6) : [];
  if (!pools.length) {
    addNode(nodes, {id: "pool-default", lane: 0, col: 1, title: "Neutral Default Policy (1.0x)", sub: "1.0x", status: "open", meta: {usage_weight: "1.0x", gate_status: "open"}});
    linkEdge(edges, "cfg-core", "pool-default"); linkEdge(edges, "pool-default", "exec-dispatch");
  }
  pools.forEach((pool, index) => {
    const open = pool.gate_status === "open" || (pool.gate_status == null && pool.allowed === true);
    const id = "pool-" + index, weight = String(pool.usage_weight) + "x";
    addNode(nodes, {id: id, lane: 0, col: index + 1, title: pool.backend_pool_id, sub: weight, status: open ? "open" : "paused", meta: {usage_weight: weight, gate_status: pool.gate_status || (open ? "open" : "paused")}});
    if (open) { linkEdge(edges, "cfg-core", id); linkEdge(edges, id, "exec-dispatch"); }
  });
  let slices = Array.isArray(data.roadmap_projection) ? data.roadmap_projection.slice() : [];
  if (!slices.length) slices = [{item_id: "onboard-stage", title: "Project Onboarded Stage", status: "active", depends_on: [], next_step: "ready"}];
  const ranks = sliceRank(slices), rowOf = {}, ids = new Set();
  let maxRows = 1;
  slices.forEach((item) => {
    const id = sliceId(item), col = ranks[id] || 0, row = rowOf[col] || 0, next = item.next_step || item.next_action || "";
    rowOf[col] = row + 1; if (row + 1 > maxRows) maxRows = row + 1; ids.add(id);
    addNode(nodes, {id: id, lane: 1, col: col, row: row, title: item.title || id, sub: next, status: item.status || "pending", depends: depList(item), meta: {status: item.status || "pending", depends_on: depList(item).join(", "), next_step: next}});
  });
  lanes[1].h = maxRows * 74 + 54;
  const pointed = new Set();
  slices.forEach((item) => depList(item).forEach((dep) => pointed.add(dep)));
  slices.forEach((item) => {
    const id = sliceId(item);
    depList(item).forEach((dep) => { if (ids.has(dep)) linkEdge(edges, dep, id); });
    if (!pointed.has(id) || /active|ready|terminal|accepted/i.test(String(item.status || ""))) linkEdge(edges, id, "exec-dispatch");
  });
  const watch = ((data.multi_agent_collaboration || {}).watchdog_summary) || {};
  const ratio = (watch.completed_count || 0) + "/" + (watch.total_invocations || 0);
  const docs = data.doc_audit || {};
  const docSub = "aligned:" + (docs.aligned === true ? "yes" : "no") + " / available:" + (docs.available ? "yes" : "no");
  [["exec-dispatch", 2, 0, "Wave Disjoint Write-Set", "dispatch", "run", {role: "dispatch"}], ["exec-watchdog", 2, 1, "Watchdog Stop-Proven", ratio, "watch", {completed: ratio}], ["exec-wal", 2, 2, "NTFS WAL & Candidate Freeze", "freeze", "wal", {role: "wal"}], ["quorum-review", 3, 0, "Cross-Family Review", "review", "review", {seat: "review"}], ["quorum-sup", 3, 1, "Independent Supervision", "supervision", "sup", {seat: "supervision"}], ["docs-gate", 3, 2, "Governed Docs Audit", docSub, docs.aligned === true ? "aligned" : (docs.available ? "available" : "pending"), {aligned: docs.aligned, available: docs.available}]].forEach(([id, lane, col, title, sub, status, meta]) => addNode(nodes, {id: id, lane: lane, col: col, title: title, sub: sub, status: status, meta: meta}));
  ["exec-dispatch", "exec-watchdog", "exec-wal", "quorum-review", "quorum-sup", "docs-gate"].reduce((prev, id) => { if (prev) linkEdge(edges, prev, id); return id; }, "");
  const blockers = Array.isArray(data.open_blockers) ? data.open_blockers : [];
  (blockers.length ? blockers : [{blocker_id: "clean-hold", title: "0 Active Blockers", status: "clear"}]).forEach((item, index) => {
    const id = String((item && (item.blocker_id || item.id)) || ("blocker-" + index));
    const title = id === "clean-hold" ? "0 Active Blockers" : ((item && (item.title || item.blocker_id)) || id);
    addNode(nodes, {id: id, lane: 4, col: index, title: title, sub: (item && (item.exit_condition || item.owner)) || "", status: (item && item.status) || (id === "clean-hold" ? "clear" : "hold"), meta: {owner: (item && item.owner) || "", exit: (item && item.exit_condition) || ""}});
    linkEdge(edges, "quorum-review", id, true); linkEdge(edges, id, "exec-watchdog", true);
  });
  return layoutGraph(lanes, nodes, edges);
}
function layoutGraph(lanes, nodes, edges) {
  const gutter = 300, colW = 252; let maxCol = 0, y = 30;
  nodes.forEach((item) => { maxCol = Math.max(maxCol, item.col || 0); });
  lanes.forEach((lane, index) => { lane.y = y; lane.index = index; y += lane.h + 8; });
  nodes.forEach((item) => { const lane = lanes[item.lane]; item.x = gutter + item.col * colW; item.y = lane.y + 28 + (item.row || 0) * 74; item.laneTitle = lane.title; });
  return {lanes: lanes, nodes: nodes, edges: edges, maxCol: maxCol, width: gutter + (maxCol + 1) * colW + 24, height: y + 12};
}
function edgePath(from, to) {
  const vertical = Math.abs(from.x - to.x) < 8 && to.y >= from.y;
  const x1 = vertical ? from.x + from.w / 2 : from.x + from.w, y1 = vertical ? from.y + from.h : from.y + from.h / 2;
  const x2 = vertical ? to.x + to.w / 2 : to.x, y2 = vertical ? to.y : to.y + to.h / 2;
  const bend = Math.max(28, Math.abs((vertical ? y2 - y1 : x2 - x1)) * 0.42);
  const c1x = vertical ? x1 : x1 + bend, c1y = vertical ? y1 + bend : y1, c2x = vertical ? x2 : x2 - bend, c2y = vertical ? y2 - bend : y2;
  return "M " + x1 + " " + y1 + " C " + c1x + " " + c1y + ", " + c2x + " " + c2y + ", " + x2 + " " + y2;
}
"""

_CLIENT_DRAW = r"""
function paintEdge(svg, edge) {
  const from = graph.nodes.find((item) => item.id === edge.from), to = graph.nodes.find((item) => item.id === edge.to);
  if (!from || !to) return;
  const d = edgePath(from, to), stroke = edge.dashed ? "var(--rose)" : "var(--accent)";
  const path = svgEl("path", {class: "edge-path", d: d, "data-from": edge.from, "data-to": edge.to, stroke: stroke, "marker-end": "url(#arrowhead)"});
  if (edge.dashed) path.setAttribute("stroke-dasharray", "5 4");
  svg.appendChild(path);
  svg.appendChild(svgEl("path", {class: "edge-flow", d: d, stroke: edge.dashed ? "var(--amber)" : "var(--accent)", "data-from": edge.from, "data-to": edge.to}));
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
  for (let col = 0; col <= graph.maxCol; col += 1) { const label = svgEl("text", {class: "phase-pill", x: 300 + col * 252, y: 18}); label.textContent = "Phase " + col; svg.appendChild(label); }
  graph.lanes.forEach((lane) => {
    svg.appendChild(svgEl("rect", {class: "lane-bg", x: 8, y: lane.y, width: graph.width - 16, height: lane.h, rx: 12}));
    svg.appendChild(svgEl("rect", {class: "lane-accent", x: 8, y: lane.y, width: 5, height: lane.h}));
    const title = svgEl("text", {class: "lane-title", x: 18, y: lane.y + 20}); title.textContent = lane.title; svg.appendChild(title);
  });
  graph.edges.forEach((edge) => paintEdge(svg, edge)); graph.nodes.forEach((item) => paintNode(svg, item)); applyZoom();
  if (selectedNodeId && graph.nodes.some((item) => item.id === selectedNodeId)) focusNode(selectedNodeId); else paintPassport(null);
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
  const rows = Object.entries(item.meta || {}).map(([key, val]) => "<div><dt>" + esc(key) + "</dt><dd>" + esc(val) + "</dd></div>").join("");
  const tone = /open|aligned|clear|accepted|active|ready/i.test(item.status) ? "badge-ok" : "badge-warn";
  panel.innerHTML = "<div class='passport-card'><h3>" + esc(item.title) + "</h3><p>Swimlane</p><p>" + esc(item.laneTitle) + "</p><p>Status <span class='badge " + tone + "'>" + esc(item.status) + "</span></p><p>Upstream depends_on</p><div class='chip-list'>" + chips(up.map(String)) + "</div><p>Downstream</p><div class='chip-list'>" + chips(down) + "</div><dl class='kv-list'>" + rows + "</dl></div>";
}
function focusNode(id) {
  selectedNodeId = id; const near = new Set([id]);
  graph.edges.forEach((edge) => { if (edge.from === id || edge.to === id) { near.add(edge.from); near.add(edge.to); } });
  document.querySelectorAll("#swimlane-svg .node-group").forEach((group) => { const on = near.has(group.getAttribute("data-id")); group.classList.toggle("dimmed", !on); group.classList.toggle("selected", group.getAttribute("data-id") === id); });
  document.querySelectorAll("#swimlane-svg .edge-path, #swimlane-svg .edge-flow").forEach((path) => { const on = path.getAttribute("data-from") === id || path.getAttribute("data-to") === id; path.classList.toggle("dimmed", !on); path.classList.toggle("highlighted", on); });
  paintPassport(graph.nodes.find((item) => item.id === id) || null);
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
  if ($("idle")) $("idle").value = effective.watchdog_idle_timeout_sec ?? "";
  if ($("wall")) $("wall").value = effective.watchdog_wall_timeout_sec ?? "";
  if ($("mode")) $("mode").value = effective.mode || "observe";
  if ($("idle-source")) $("idle-source").textContent = source.watchdog_idle_timeout_sec || "";
  if ($("wall-source")) $("wall-source").textContent = source.watchdog_wall_timeout_sec || "";
  if ($("mode-source")) $("mode-source").textContent = source.mode || "";
}
function render(data) {
  snapshot = data;
  if (data.project_id && $("project-title")) $("project-title").textContent = String(data.project_id);
  if ($("digest")) $("digest").textContent = (data.config_view || {}).effective_digest || "";
  const pools = data.pools || [], watch = ((data.multi_agent_collaboration || {}).watchdog_summary) || {}, docs = data.doc_audit || {};
  const names = (data.candidates || []).map((item) => item.origin_family || item.model_family || item.family).filter(Boolean);
  setText("kpi-pools", pools.filter((pool) => pool.gate_status === "open" || pool.allowed).length + "/" + pools.length);
  setText("kpi-slices", String((data.roadmap_projection || []).length));
  setText("kpi-watchdog", (watch.completed_count || 0) + "/" + (watch.total_invocations || 0));
  setText("kpi-quorum", docs.aligned === true ? "aligned" : (docs.available ? "available" : String(new Set(names).size)));
  if (!dirty) { drawPools(pools); fillControls(data.config_view || {}); }
  drawSwimlanes(data);
}
function patch() {
  const gates = {}, weights = {};
  for (const row of $("pools").rows) { const inputs = row.querySelectorAll("input"); gates[row.dataset.pool] = inputs[0].checked; weights[row.dataset.pool] = Number(inputs[1].value); }
  return {pool_gates: gates, pool_usage_weights: weights, mode: $("mode").value, watchdog_idle_timeout_sec: Number($("idle").value), watchdog_wall_timeout_sec: Number($("wall").value)};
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
async function refresh() { const response = await fetch("/api/v1/snapshot", {cache: "no-store"}); if (!response.ok) throw Error("Snapshot unavailable"); render(await response.json()); }
function markDirty() { dirty = true; preview = null; if ($("apply")) $("apply").disabled = true; }
function clearPreview() { preview = null; if ($("apply")) $("apply").disabled = true; }
async function onPreview() {
  try {
    const request = {patch: patch(), target_scope: $("scope").value}, result = await post("/api/v1/config/preview", request);
    preview = {request: request, sha: result.base_sha256}; $("apply").disabled = false; $("impact").innerHTML = impactCards(result);
  } catch (error) { $("impact").textContent = String(error); }
}
function reloadArchify() {
  const frame = $("archify-frame"); if (!frame || frame.dataset.loaded !== "1") return;
  frame.src = (frame.dataset.src || "/archify/workflow").split("?")[0] + "?rev=" + Date.now();
}
async function onApply() {
  if (!preview) return;
  try {
    await post("/api/v1/config/apply", Object.assign({}, preview.request, {expected_sha256: preview.sha}));
    preview = null; dirty = false; $("apply").disabled = true; await refresh(); $("impact").innerHTML = "<p class='badge badge-ok'>Applied</p>"; reloadArchify();
  } catch (error) { $("impact").textContent = String(error); }
}
async function onAudit() { try { $("audit-result").innerHTML = auditCards(await post("/api/v1/docs/audit", {})); } catch (error) { $("audit-result").textContent = String(error); } }
function showArchify() { const frame = $("archify-frame"); if (!frame || frame.dataset.loaded === "1") return; frame.src = frame.dataset.src || "/archify/workflow"; frame.dataset.loaded = "1"; }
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
  if ($("zoom-in")) $("zoom-in").addEventListener("click", () => { zoom = Math.min(2.4, zoom + 0.15); applyZoom(); });
  if ($("zoom-out")) $("zoom-out").addEventListener("click", () => { zoom = Math.max(0.4, zoom - 0.15); applyZoom(); });
  if ($("zoom-reset")) $("zoom-reset").addEventListener("click", () => { zoom = 1; applyZoom(); });
  bindTabs();
  const events = new EventSource("/api/v1/events");
  ["idle", "wall", "mode"].forEach((id) => { if ($(id)) $(id).addEventListener("input", markDirty); });
  if ($("pools")) $("pools").addEventListener("input", markDirty);
  if ($("scope")) $("scope").addEventListener("change", clearPreview);
  if ($("preview")) $("preview").addEventListener("click", onPreview);
  if ($("apply")) $("apply").addEventListener("click", onApply);
  if ($("audit")) $("audit").addEventListener("click", onAudit);
  events.onopen = () => setConnection("Connected", "badge-ok");
  events.onerror = () => setConnection("Reconnecting", "badge-warn");
  events.addEventListener("snapshot", (event) => { try { render(JSON.parse(event.data)); } catch (error) { if ($("impact")) $("impact").textContent = String(error); } });
  refresh().catch((error) => { if ($("impact")) $("impact").textContent = String(error); });
}
bindUi();
"""

def get_dashboard_client_js() -> str:
    """Return the vanilla swimlane studio client script."""
    parts = (_CLIENT_BOOT, _CLIENT_GRAPH, _CLIENT_DRAW, _CLIENT_UI)
    return "\n".join(part.strip("\n") for part in parts)
