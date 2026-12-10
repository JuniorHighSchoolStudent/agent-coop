"""Presentation styles for the swimlane dashboard studio."""

_THEME_CSS = r"""
:root {
  color-scheme: light dark;
  --bg: #f3f6fc; --panel: #ffffff; --panel-2: #f8fafd; --ink: #0f172a;
  --muted: #52627a; --line: #d6e0ee; --accent: #0284c7;
  --emerald: #10b981; --amber: #f59e0b; --rose: #f43f5e; --violet: #a78bfa;
  --shadow: 0 10px 28px rgba(15, 23, 42, 0.08);
}
[data-theme="light"] {
  color-scheme: light;
  --bg: #f3f6fc; --panel: #ffffff; --panel-2: #f8fafd; --ink: #0f172a;
  --muted: #52627a; --line: #d6e0ee; --accent: #0284c7;
}
[data-theme="dark"] {
  color-scheme: dark;
  --bg: #0b1120; --panel: #111a2e; --panel-2: #17233c; --ink: #e7eef8;
  --muted: #93a4bd; --line: #263654; --accent: #38bdf8;
  --emerald: #10b981; --amber: #f59e0b; --rose: #f43f5e; --violet: #a78bfa;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --bg: #0b1120; --panel: #111a2e; --panel-2: #17233c; --ink: #e7eef8;
    --muted: #93a4bd; --line: #263654; --accent: #38bdf8;
    --emerald: #10b981; --amber: #f59e0b; --rose: #f43f5e; --violet: #a78bfa;
  }
}
"""

_CHROME_CSS = r"""
* { box-sizing: border-box; }
html, body { margin: 0; min-height: 100%; }
body { background: var(--bg); color: var(--ink); font: 14px/1.5 "Segoe UI", system-ui, sans-serif; }
button, input, select { font: inherit; color: inherit; }
button { cursor: pointer; }
a { color: var(--accent); }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.topbar, header.topbar {
  display: flex; align-items: center; justify-content: space-between; gap: 16px;
  padding: 14px 22px; background: var(--panel); border-bottom: 1px solid var(--line);
  position: sticky; top: 0; z-index: 4;
}
.topbar h1, header h1 { margin: 0; font-size: 1.15rem; letter-spacing: -0.02em; }
.muted { color: var(--muted); }
.badge {
  display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px;
  border: 1px solid var(--line); border-radius: 999px; background: var(--panel-2); font-size: 12px;
}
.badge-ok { color: var(--emerald); border-color: var(--emerald); }
.badge-warn { color: var(--amber); border-color: var(--amber); }
.kpi-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; padding: 14px 22px 0; }
.kpi-card {
  background: var(--panel); border: 1px solid var(--line); border-radius: 14px;
  padding: 12px 14px; box-shadow: var(--shadow);
}
.kpi-card span, .kpi-card small { color: var(--muted); font-size: 12px; }
.kpi-card strong { display: block; margin-top: 2px; font-size: 1.3rem; }
.tabs { display: flex; flex-wrap: wrap; gap: 8px; padding: 14px 22px 0; }
.tab-btn { border: 1px solid var(--line); background: var(--panel); border-radius: 999px; padding: 7px 12px; }
.tab-btn.active { color: var(--accent); border-color: var(--accent); background: var(--panel-2); font-weight: 650; }
.tab-pane { padding: 14px 22px 28px; }
.tab-pane.hidden { display: none; }
"""

_CANVAS_CSS = r"""
.swimlane-layout { display: grid; grid-template-columns: minmax(0, 1fr) 320px; gap: 16px; }
.canvas-card { min-width: 0; padding: 12px; background: var(--panel); border: 1px solid var(--line); border-radius: 14px; }
.canvas-toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 10px; }
.canvas-toolbar button, .topbar button {
  border: 1px solid var(--line); background: var(--panel-2); border-radius: 8px; padding: 6px 10px;
}
.svg-viewport { overflow: auto; border-radius: 12px; background: radial-gradient(circle, var(--line) 1px, transparent 1px) 0 0 / 22px 22px, var(--panel-2); min-height: 560px; }
.lane-bg { fill: color-mix(in srgb, var(--panel) 86%, transparent); stroke: var(--line); }
.lane-accent { fill: var(--accent); }
.lane-title { fill: var(--ink); font: 600 11px/1.2 "Segoe UI", system-ui, sans-serif; }
.lane-sep { stroke: var(--line); stroke-dasharray: 3 3; }
.phase-pill { fill: var(--violet); font: 600 10px/1 "Segoe UI", system-ui, sans-serif; }
.node-group { cursor: pointer; transition: opacity .18s ease; }
.node-group.dimmed { opacity: 0.22; }
.node-box { fill: var(--panel); stroke: var(--line); }
.node-running .node-box { stroke: var(--accent); stroke-width: 2; }
.node-group:hover .node-box { stroke: var(--accent); }
.node-group.selected .node-box { stroke: var(--accent); stroke-width: 2.4; }
.node-title { fill: var(--ink); font: 700 12px/1.2 "Segoe UI", system-ui, sans-serif; }
.node-sub, .node-status { fill: var(--muted); font: 10px/1.2 "Segoe UI", system-ui, sans-serif; }
.edge-path { fill: none; stroke-width: 1.75; transition: opacity .18s ease, stroke-width .18s ease; }
.edge-path.dimmed { opacity: 0.14; }
.edge-path.highlighted { stroke-width: 2.8; }
.edge-flow { fill: none; stroke-dasharray: 6 10; animation: flowpulse 1.3s linear infinite; pointer-events: none; }
.edge-flow.dimmed { opacity: 0.12; }
.edge-flow.highlighted { stroke-width: 2.8; }
.edge-cross { stroke-width: 2.6; }
@keyframes flowpulse { to { stroke-dashoffset: -32; } }
.node-dot-running { animation: dotpulse 1.4s ease-in-out infinite; }
@keyframes dotpulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.35; } }
#passport-panel { min-width: 0; max-height: 760px; overflow: auto; }
.passport-card { padding: 14px; background: var(--panel); border: 1px solid var(--line); border-radius: 14px; }
.passport-card h3, .diff-card h3, .seat-card h3 { margin: 0 0 8px; font-size: 1rem; }
.chip-list { display: flex; flex-wrap: wrap; gap: 6px; margin: 6px 0 10px; }
.chip { padding: 2px 8px; border-radius: 999px; background: var(--panel-2); border: 1px solid var(--line); font-size: 12px; }
.kv-list { display: grid; gap: 6px; margin: 8px 0 0; }
.kv-list div { display: grid; grid-template-columns: 108px minmax(0, 1fr); gap: 8px; }
.kv-list dt { color: var(--muted); }
.kv-list dd { margin: 0; overflow-wrap: anywhere; }
.archify-wrap { min-width: 0; display: grid; gap: 10px; }
#archify-frame { width: 100%; height: 740px; border: 1px solid var(--line); border-radius: 12px; background: var(--panel); }
"""

_STUDIO_CSS = r"""
.studio-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 12px; }
.weight-meter { height: 8px; margin-top: 6px; border-radius: 999px; background: var(--line); overflow: hidden; }
.weight-fill { height: 100%; width: 0; border-radius: inherit; background: linear-gradient(90deg, var(--accent), var(--emerald)); }
.diff-grid { display: grid; gap: 10px; }
.diff-card, .seat-card { padding: 12px 14px; background: var(--panel); border: 1px solid var(--line); border-radius: 14px; }
.seat-card p, .diff-card p { margin: 0; color: var(--muted); }
.controls { display: grid; gap: 8px; }
.controls label { display: flex; gap: 12px; justify-content: space-between; align-items: center; }
input, select { background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 6px 8px; }
textarea { width: 100%; font: 12px/1.4 ui-monospace, monospace; background: var(--panel-2); color: var(--ink); border: 1px solid var(--line); border-radius: 8px; padding: 8px; }
input[type="number"] { width: 96px; }
.table-wrap { overflow: auto; }
table { width: 100%; border-collapse: collapse; }
th, td { text-align: left; padding: 8px; border-bottom: 1px solid var(--line); vertical-align: middle; }
#impact, #audit-result { display: grid; gap: 10px; }
@media (max-width: 1024px) {
  .swimlane-layout, .kpi-grid { grid-template-columns: 1fr; }
  #archify-frame { height: 560px; }
}
@media (prefers-reduced-motion: reduce) {
  .edge-flow, .node-dot-running { animation: none; }
}
"""


def get_dashboard_css() -> str:
    """Return light and dark CSS for the swimlane studio."""
    parts = (_THEME_CSS, _CHROME_CSS, _CANVAS_CSS, _STUDIO_CSS)
    return "\n".join(part.strip("\n") for part in parts)
