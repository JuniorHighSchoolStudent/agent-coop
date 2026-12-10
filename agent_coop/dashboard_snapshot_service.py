"""Dashboard snapshot and configuration facade."""
from __future__ import annotations

import hashlib
import importlib
import json
from pathlib import Path

from .pool_gate_policy import evaluate_pool_gate
from .project_swimlane_topology import build_project_swimlane_topology
from .watchdog_runtime_telemetry import read_dev_execution_telemetry

DASHBOARD_SNAPSHOT_SCHEMA = "agent-coop-dashboard-snapshot/1"


def _manager():
    return importlib.import_module('.layered_config_manager', __package__)


def _read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def _candidates(path):
    if path is None or not Path(path).is_file():
        return None
    data = _read_json(path)
    if isinstance(data, dict):
        data = data.get('candidates', [])
    if not isinstance(data, list):
        raise ValueError('candidates_invalid')
    return data


def _projection(root, explicit):
    if explicit is not None:
        path = Path(explicit)
    else:
        paths = list((root / 'coordination' / 'requests').glob(
            '*/product-collab-design-arch-roadmap-projection-*.json'))
        path = max(paths, key=lambda item: (item.stat().st_mtime_ns, str(item))) if paths else None
    if path is not None and path.is_file():
        data = _read_json(path)
        if not isinstance(data, dict):
            raise ValueError('projection_invalid')
        return {key: data.get(key, {}) if key == 'multi_agent_collaboration' else data.get(key, [])
                for key in ('architecture_layers', 'roadmap_projection', 'open_blockers',
                            'multi_agent_collaboration')}
    return _fallback_projection(root)


def _fallback_projection(root):
    result = {'architecture_layers': [], 'roadmap_projection': [],
              'open_blockers': [], 'multi_agent_collaboration': {}}
    roadmap = root / 'docs' / 'roadmap.md'
    if roadmap.is_file():
        from .collaboration_doc_governance import DocGovernanceError
        from .doc_truth_auditor import extract_roadmap_items_from_markdown
        try:
            result['roadmap_projection'] = extract_roadmap_items_from_markdown(
                roadmap.read_text(encoding='utf-8-sig'))
        except (ValueError, DocGovernanceError) as error:
            result['roadmap_error'] = str(error)
        return result
    for path in (root / 'coordination' / 'project-snapshot.json',
                 root / '.git' / 'agent-coop' / 'project-snapshot.json'):
        if path.is_file():
            result['project_snapshot'] = _read_json(path)
            break
    return result


def _pools(effective):
    gates = effective.get('pool_gates', {})
    weights = effective.get('pool_usage_weights', {})
    limits = effective.get('pool_concurrency_limits', {})
    result = []
    for pool in sorted(set(gates) | set(weights) | set(limits)):
        gate = evaluate_pool_gate(pool, effective)
        result.append({'backend_pool_id': pool, 'allowed': gate['allowed'],
                       'gate_status': gate['gate_status'], 'reason': gate['reason'],
                       'configured_enabled': gate['configured_enabled'],
                       'usage_weight': weights.get(pool, 1.0),
                       'concurrency_limit': limits.get(pool, 4)})
    return result


def _digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def build_dashboard_snapshot(project_root: Path, *, global_config_path: Path | None = None,
                             project_config_path: Path | None = None,
                             candidates_path: Path | None = None,
                             status_projection_path: Path | None = None,
                             run_doc_audit: bool = False) -> dict:
    root = Path(project_root)
    view = _manager().load_effective_config(
        root, global_config_path=global_config_path, project_config_path=project_config_path)
    snapshot = {'schema': DASHBOARD_SNAPSHOT_SCHEMA, 'config_view': view,
                'project_id': view['effective'].get('project_id') or root.name,
                'pools': _pools(view['effective']), 'candidates': _candidates(candidates_path)}
    snapshot.update(_projection(root, status_projection_path))
    if run_doc_audit and (root / 'docs' / 'roadmap.md').is_file():
        from .verification import run_repository_doc_audit
        snapshot['doc_audit'] = run_repository_doc_audit(root)
    else:
        snapshot['doc_audit'] = {
            'available': (root / 'coordination' / 'doc-governance-policy.json').is_file()}
    snapshot['swimlane_topology'] = build_project_swimlane_topology(root, snapshot)
    snapshot['monitor_service'] = {
        'role': 'independent_monitoring_service', 'decoupled_from_dev_tasks': True}
    snapshot['dev_execution_telemetry'] = read_dev_execution_telemetry()
    snapshot['snapshot_revision_digest'] = _digest(snapshot)
    return snapshot


def preview_dashboard_config(project_root, patch, *, target_scope='project',
                             global_config_path=None, project_config_path=None,
                             candidates_path=None):
    return _manager().preview_config_patch(
        project_root, patch, target_scope=target_scope, global_config_path=global_config_path,
        project_config_path=project_config_path, candidates=_candidates(candidates_path))


def apply_dashboard_config(project_root, patch, *, target_scope='project', expected_sha256=None,
                           global_config_path=None, project_config_path=None):
    return _manager().apply_config_patch(
        project_root, patch, target_scope=target_scope, expected_sha256=expected_sha256,
        global_config_path=global_config_path, project_config_path=project_config_path)
