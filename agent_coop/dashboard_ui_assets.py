"""Interactive swimlane dashboard HTML shell."""
from html import escape

from .dashboard_swimlane_client import get_dashboard_client_js
from .dashboard_swimlane_styles import get_dashboard_css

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
<header class="topbar">
  <div>
    <h1 id="project-title">__PROJECT__</h1>
    <p class="muted"><select id="project-switcher" aria-label="Bound project"></select> <span id="bound-root" class="badge"></span> <span id="connection" class="badge">Reconnecting</span> <span id="dev-exec-status" class="badge">Dev Tasks: Idle</span> <span id="digest"></span></p>
  </div>
  <div>
    <button id="theme-toggle" type="button" aria-pressed="false">Toggle theme</button>
    <button id="audit" type="button">Run Docs Audit</button>
  </div>
</header>
<section class="kpi-grid" aria-label="Collaboration indicators">
  <article class="kpi-card" id="kpi-pools"><span>Open pools</span><strong>0</strong></article>
  <article class="kpi-card" id="kpi-slices"><span>Workflow stages</span><strong>0</strong></article>
  <article class="kpi-card" id="kpi-watchdog"><span>Watchdog exits</span><strong>0</strong></article>
  <article class="kpi-card" id="kpi-quorum"><span>Cross-lane transitions</span><strong>0</strong></article>
</section>
<nav class="tabs" aria-label="Dashboard views">
  <button class="tab-btn active" type="button" data-tab="view-swimlane" aria-selected="true">Interactive Swimlane Dependency Graph</button>
  <button class="tab-btn" type="button" data-tab="view-archify">Archify Native Swimlane Viewer</button>
  <button class="tab-btn" type="button" data-tab="view-config">Pool Gates, Layered Config &amp; Docs Health</button>
</nav>
<main>
__SWIMLANE__
__ARCHIFY__
__CONFIG__
</main>
<script>
__SCRIPT__
</script>
</body>
</html>
"""

_SWIMLANE = """\
<section id="view-swimlane" class="tab-pane" aria-label="Interactive Swimlane Dependency Graph">
  <div class="canvas-toolbar">
    <button id="zoom-out" type="button">Zoom out</button>
    <button id="zoom-reset" type="button">Reset zoom</button>
    <button id="zoom-in" type="button">Zoom in</button>
    <span id="topology-source" class="badge">project-driven</span>
    <label class="badge"><input id="cross-lane-only" type="checkbox"> Cross-swimlane transitions only</label>
    <a href="/archify/workflow">Open Archify workflow</a>
  </div>
  <div class="swimlane-layout">
    <div class="canvas-card"><div class="svg-viewport">
      <svg id="swimlane-svg" role="img" aria-label="Multi-swimlane dependency and state transition diagram"></svg>
    </div></div>
    <aside id="passport-panel" aria-label="Semantic passport"></aside>
  </div>
</section>
"""

_ARCHIFY = """\
<section id="view-archify" class="tab-pane hidden" aria-label="Archify Native Swimlane Viewer">
  <div class="canvas-toolbar">
    <a href="/archify/workflow" target="_blank" rel="noopener">Open Fullscreen Archify Viewer</a>
    <a href="/api/v1/archify/spec" target="_blank" rel="noopener">View Archify Workflow v2 JSON</a>
  </div>
  <iframe id="archify-frame" title="Archify Workflow Viewer" loading="lazy" src="about:blank" data-src="/archify/workflow"></iframe>
</section>
"""

_CONFIG = """\
<section id="view-config" class="tab-pane hidden">
  <div class="studio-grid">
    <section>
      <h2>Pool Gates &amp; Usage Weights Radar</h2>
      <div class="table-wrap"><table>
        <thead><tr><th>Pool</th><th>Enabled</th><th>Weight</th><th>Status</th><th>Limit</th></tr></thead>
        <tbody id="pools"></tbody>
      </table></div>
    </section>
    <section>
      <h2>Layered Configuration &amp; Impact Preview</h2>
      <div class="controls">
        <label>Target scope <select id="scope"><option>project</option><option>global</option></select></label>
        <label>Idle timeout <input id="idle" type="number" min="1" step="any"> <span id="idle-source"></span></label>
        <label>Wall timeout <input id="wall" type="number" min="1" step="any"> <span id="wall-source"></span></label>
        <label>Mode <select id="mode"><option>observe</option><option>active</option></select> <span id="mode-source"></span></label>
      </div>
      <button id="preview" type="button">Preview Diff &amp; Routing Impact</button>
      <button id="apply" type="button" disabled>Apply Atomically (CAS)</button>
      <div id="impact"></div>
    </section>
    <section>
      <h2>Business Swimlanes &amp; Workflow Stages</h2>
      <span id="swimlanes-source" class="badge"></span>
      <textarea id="swimlanes-json" rows="4" spellcheck="false" aria-label="Business swimlanes"></textarea>
      <textarea id="stages-json" rows="5" spellcheck="false" aria-label="Workflow stages"></textarea>
    </section>
    <section>
      <h2>Governed Docs Health</h2>
      <div id="audit-result"></div>
    </section>
  </div>
</section>
"""


def render_dashboard_html(session_token: str, project_id: str = 'agent-coop') -> str:
    """Return the interactive multi-swimlane dashboard document."""
    page = _PAGE.replace('__SWIMLANE__', _SWIMLANE.strip('\n'))
    page = page.replace('__ARCHIFY__', _ARCHIFY.strip('\n'))
    page = page.replace('__CONFIG__', _CONFIG.strip('\n'))
    page = page.replace('__STYLE__', get_dashboard_css())
    page = page.replace('__SCRIPT__', get_dashboard_client_js())
    token = escape(session_token, quote=True)
    title = escape(project_id, quote=True)
    return page.replace('__TOKEN__', token).replace('__PROJECT__', title)
