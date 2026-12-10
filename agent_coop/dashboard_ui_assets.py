"""Self-contained dashboard assets."""
from html import escape

_STYLE_BLOCK = """\
:root {
  color-scheme: light dark; --bg: #f2f5fa; --panel: #fff; --ink: #172033;
  --muted: #54647a; --line: #d5dfeb; --accent: #285cc8;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #101723; --panel: #1b2636; --ink: #edf3fa; --muted: #b3c1d3;
    --line: #3a4b61; --accent: #88b0ff;
  }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--ink); font: 15px/1.5 system-ui; }
header, main { max-width: 1400px; margin: auto; padding: 24px; }
header { padding-bottom: 0; }
h1 { margin: 0; }
h2 { margin-top: 0; font-size: 1.15rem; }
.muted { color: var(--muted); }
.grid {
  display: grid; gap: 18px;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 460px), 1fr));
}
section {
  min-width: 0; padding: 20px; background: var(--panel);
  border: 1px solid var(--line); border-radius: 14px;
}
.table-wrap { overflow: auto; }
table { width: 100%; border-collapse: collapse; }
td, th { text-align: left; padding: 8px; border-bottom: 1px solid var(--line); }
input, select, button {
  font: inherit; color: inherit; background: var(--panel);
  border: 1px solid var(--line); border-radius: 6px; padding: 6px;
}
input[type="number"] { width: 90px; }
button { cursor: pointer; color: var(--accent); font-weight: 600; margin: 8px 6px 0 0; }
pre { overflow: auto; max-height: 300px; white-space: pre-wrap; overflow-wrap: anywhere; }
.badge { padding: 2px 8px; border: 1px solid var(--line); border-radius: 999px; }
.controls { display: grid; gap: 8px; }
.controls label { display: flex; gap: 12px; justify-content: space-between; }
"""

_HTML_BODY = """\
<header>
  <h1 id="project-title">__PROJECT__</h1>
  <p class="muted">
    Live configuration and collaboration status ·
    <span id="connection" class="badge">Reconnecting</span>
    · <span id="digest"></span>
  </p>
</header>
<main class="grid">
  <section>
    <h2>Pool Gates &amp; Usage Weights Radar</h2>
    <div class="table-wrap">
      <table>
        <thead>
          <tr><th>Pool</th><th>Enabled</th><th>Weight</th><th>Status</th><th>Limit</th></tr>
        </thead>
        <tbody id="pools"></tbody>
      </table>
    </div>
  </section>
  <section>
    <h2>Layered Configuration &amp; Impact Preview</h2>
    <div class="controls">
      <label>Target scope <select id="scope"><option>project</option><option>global</option></select></label>
      <label>Idle timeout <input id="idle" type="number" min="1" step="any"><span id="idle-source"></span></label>
      <label>Wall timeout <input id="wall" type="number" min="1" step="any"><span id="wall-source"></span></label>
      <label>Mode <select id="mode"><option>observe</option><option>active</option></select>
        <span id="mode-source"></span></label>
    </div>
    <button id="preview" type="button">Preview Diff &amp; Routing Impact</button>
    <button id="apply" type="button" disabled>Apply Atomically (CAS)</button>
    <pre id="impact"></pre>
  </section>
  <section>
    <h2>Wave-Parallel Roadmap Slices, DAG &amp; Watchdog Fleet</h2>
    <pre id="roadmap"></pre>
  </section>
  <section>
    <h2>Cross-Family Quorum &amp; Governed Docs Health</h2>
    <pre id="health"></pre>
    <button id="audit" type="button">Run Docs Audit</button>
    <pre id="audit-result"></pre>
  </section>
</main>
"""

_SCRIPT_BLOCK = """\
function $(id) {
  return document.getElementById(id);
}
const token = document.querySelector('meta[name="coop-session-token"]').content;
let snapshot = null, preview = null, dirty = false;
function show(id, value) {
  $(id).textContent = JSON.stringify(value, null, 2);
}
function field(row, text) {
  const cell = document.createElement("td");
  cell.textContent = text; row.appendChild(cell); return cell;
}
function drawPools(pools) {
  const body = $("pools");
  body.replaceChildren();
  for (const pool of pools) {
    const row = document.createElement("tr");
    const enabled = document.createElement("input"), weight = document.createElement("input");
    row.dataset.pool = pool.backend_pool_id; field(row, pool.backend_pool_id);
    enabled.type = "checkbox";
    enabled.checked = pool.configured_enabled ?? pool.allowed;
    weight.type = "number"; weight.min = "0"; weight.step = "any"; weight.value = pool.usage_weight;
    field(row, "").appendChild(enabled); field(row, "").appendChild(weight);
    field(row, pool.gate_status); field(row, String(pool.concurrency_limit));
    body.appendChild(row);
  }
}
function fillControls(view) {
  const effective = view.effective, source = view.provenance;
  $("idle").value = effective.watchdog_idle_timeout_sec;
  $("wall").value = effective.watchdog_wall_timeout_sec; $("mode").value = effective.mode;
  $("idle-source").textContent = source.watchdog_idle_timeout_sec;
  $("wall-source").textContent = source.watchdog_wall_timeout_sec;
  $("mode-source").textContent = source.mode;
}
function render(data) {
  const names = (data.candidates || []).map((item) => item.model_family || item.family);
  snapshot = data;
  if (data.project_id) $("project-title").textContent = String(data.project_id);
  $("digest").textContent = data.config_view.effective_digest;
  if (!dirty) { drawPools(data.pools); fillControls(data.config_view); }
  show("roadmap", {slices: data.roadmap_projection, blockers: data.open_blockers,
    watchdogs: data.multi_agent_collaboration});
  show("health", {families: [...new Set(names.filter(Boolean))],
    pools: data.pools, docs: data.doc_audit});
}
function patch() {
  const gates = {}, weights = {};
  for (const row of $("pools").rows) {
    const inputs = row.querySelectorAll("input");
    gates[row.dataset.pool] = inputs[0].checked;
    weights[row.dataset.pool] = Number(inputs[1].value);
  }
  return {pool_gates: gates, pool_usage_weights: weights, mode: $("mode").value,
    watchdog_idle_timeout_sec: Number($("idle").value),
    watchdog_wall_timeout_sec: Number($("wall").value)};
}
async function post(path, body) {
  const response = await fetch(path, {method: "POST", body: JSON.stringify(body),
    headers: {"Content-Type": "application/json", "X-Coop-Session-Token": token}});
  const value = await response.json();
  if (!response.ok) throw Error(value.error || response.status);
  return value;
}
async function refresh() {
  const response = await fetch("/api/v1/snapshot", {cache: "no-store"});
  if (!response.ok) throw Error("Snapshot unavailable");
  render(await response.json());
}
function markDirty() {
  dirty = true; preview = null; $("apply").disabled = true;
}
function clearPreview() {
  preview = null; $("apply").disabled = true;
}
async function onPreview() {
  try {
    const request = {patch: patch(), target_scope: $("scope").value};
    const result = await post("/api/v1/config/preview", request);
    preview = {request, sha: result.base_sha256}; $("apply").disabled = false;
    show("impact", {
      changed_fields: result.changed_fields, allocation_preview: result.allocation_preview,
    });
  } catch (error) { $("impact").textContent = String(error); }
}
async function onApply() {
  if (!preview) return;
  try {
    await post("/api/v1/config/apply", {...preview.request, expected_sha256: preview.sha});
    preview = null; dirty = false; $("apply").disabled = true;
    await refresh();
    $("impact").textContent = "Applied";
  } catch (error) { $("impact").textContent = String(error); }
}
async function onAudit() {
  try { show("audit-result", await post("/api/v1/docs/audit", {})); }
  catch (error) { $("audit-result").textContent = String(error); }
}
function onSnapshot(event) {
  try { render(JSON.parse(event.data)); }
  catch (error) { $("impact").textContent = String(error); }
}
function bindUi() {
  const events = new EventSource("/api/v1/events");
  document.querySelector("main").addEventListener("input", markDirty);
  $("scope").addEventListener("change", clearPreview);
  $("preview").onclick = onPreview; $("apply").onclick = onApply;
  $("audit").onclick = onAudit;
  events.onopen = () => { $("connection").textContent = "Connected"; };
  events.onerror = () => { $("connection").textContent = "Reconnecting"; };
  events.addEventListener("snapshot", onSnapshot);
  refresh().catch((error) => { $("impact").textContent = String(error); });
}
bindUi();
"""

_PAGE = """\
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="coop-session-token" content="__TOKEN__">
<title>Cooperation dashboard</title>
<style>
__STYLE__
</style>
</head>
<body>
__BODY__
<script>
__SCRIPT__
</script>
</body>
</html>
"""


def render_dashboard_html(session_token: str, project_id: str = 'agent-coop') -> str:
    page = _PAGE.replace('__STYLE__', _STYLE_BLOCK.strip('\n'))
    page = page.replace('__BODY__', _HTML_BODY.strip('\n'))
    page = page.replace('__SCRIPT__', _SCRIPT_BLOCK.strip('\n'))
    token = escape(session_token, quote=True)
    title = escape(project_id, quote=True)
    return page.replace('__TOKEN__', token).replace('__PROJECT__', title)
