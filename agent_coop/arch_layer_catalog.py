import ast
from pathlib import Path


OUTER_INTERFACE_MODULES = frozenset({
    '__init__', '__main__', 'cli', 'cli_commands', 'cli_docs_commands',
    'cli_pool_gate_commands', 'cli_product_extensions',
    'dashboard_archify_bridge', 'dashboard_server', 'dashboard_service_manager',
    'dashboard_swimlane_client', 'dashboard_swimlane_styles',
    'dashboard_ui_assets', 'mcp_stdio_server', 'web', 'sample',
})

ARCHITECTURE_LAYERS = (
    {
        'layer_id': '1_runtime_discovery_and_adapters',
        'arch_layer': '1. RuntimeAdapter & Cross-User Capability Discovery',
        'rank': 1,
        'design_refs': (
            'docs/design.md#41-角色完全可配置',
            'docs/design.md#53-内核架构六层模块边界',
            'docs/runtime-adapters.md#根据配置清单与能力推荐',
        ),
    },
    {
        'layer_id': '2_scheduler_quorum_and_config',
        'arch_layer': '2. Scheduler & Multi-Source Quorum Routing',
        'rank': 2,
        'design_refs': (
            'docs/design.md#53-内核架构六层模块边界',
            'docs/design.md#73-资源与预算',
            'docs/design.md#85-工作流推荐协同设计与多方评审',
        ),
    },
    {
        'layer_id': '3_store_fencing_and_wal',
        'arch_layer': '3. Store, Epoch Fencing & NTFS WAL Recovery',
        'rank': 3,
        'design_refs': (
            'docs/design.md#53-内核架构六层模块边界',
            'docs/design.md#71-一个项目一个触发权威',
            'docs/design.md#78-暂停继续与断续开发',
        ),
    },
    {
        'layer_id': '4_pipeline_dag_and_execution',
        'arch_layer': '4. Pipeline & Wave-Parallel Business DAG',
        'rank': 4,
        'design_refs': (
            'docs/design.md#53-内核架构六层模块边界',
            'docs/design.md#74-评审和接收',
            'docs/design.md#77-角色握手与交接',
        ),
    },
    {
        'layer_id': '5_watchdog_monitor_and_resources',
        'arch_layer': '5. Monitor & Headless Anti-Hang Watchdog',
        'rank': 5,
        'design_refs': (
            'docs/design.md#53-内核架构六层模块边界',
            'docs/design.md#72-进程会话和证据分开',
        ),
    },
    {
        'layer_id': '6_doc_governance_and_interfaces',
        'arch_layer': '6. SSOT Doc Governance, Lifecycle & Interfaces',
        'rank': 6,
        'design_refs': (
            'AGENTS.md#单一事实来源ssot',
            'docs/design.md#76-状态监控',
            'docs/design.md#761-关键受治文档全生命周期管理合同',
        ),
    },
)

_LAYER_MODULES = (
    frozenset({
        'adapters', 'adapters_read_proofs', 'execution_capture',
        'live_capability_scanner', 'output_schema', 'preflight_probe_builder',
        'runtime', 'runtime_capture', 'runtime_environment_discovery',
        'runtime_profiles', 'terminal_provenance', 'terminal_provenance_seals',
    }),
    frozenset({
        'audit_quorum_replacer', 'authority_guard',
        'capability_discovery_allocator', 'family_quorum_policy',
        'goal_authorization', 'goal_scope', 'layered_config_manager',
        'onboarding_apply', 'onboarding_binding', 'pool_gate_policy',
        'user_selection_policy',
    }),
    frozenset({
        'disjoint_writeset_claims', 'epoch_authority_registry', 'event_codec',
        'fenced_target_transaction', 'fenced_workspace_commit',
        'intent_journal_recovery', 'journal_fencing_primitives', 'paths',
        'recovery_recreate_fencing', 'recovery_wal_journal',
        'shared_claim_scope', 'store',
    }),
    frozenset({
        'business_dag_orchestrator', 'dispatch_block', 'lifecycle_axes',
        'onboarded_project_registry', 'project_external_onboarder',
        'reconciliation', 'reconciliation_checks',
        'reconciliation_records',
        'review_inputs', 'review_intake', 'review_prepared_cold_resume',
        'review_prepared_read', 'review_prepared_recovery', 'runner',
        'runner_proposals', 'runner_registered_exec', 'runner_review_control',
        'stage_contracts', 'stage_policy', 'stage_state',
    }),
    frozenset({
        'headless_isolation_policy', 'headless_subprocess_watchdog',
        'monitor', 'process_observation', 'cleanup', 'archive', 'watchdog_runtime_telemetry',
    }),
    OUTER_INTERFACE_MODULES | frozenset({
        'arch_layer_catalog', 'collaboration_doc_governance',
        'collaboration_status_projector', 'dashboard_snapshot_service',
        'doc_truth_auditor',
        'doc_hygiene_auditor', 'governed_doc_lifecycle', 'verification',
        'checks', 'gates', 'current_view', 'delivery_view', 'history_revision',
        'history_view', 'roadmap_binding', 'roadmap_successor', 'roadmap_view',
        'status_read', 'verified_history', 'formal_pin_exit', 'publication',
    }),
)


def all_architecture_design_refs() -> tuple[str, ...]:
    return tuple(sorted({ref for layer in ARCHITECTURE_LAYERS
                         for ref in layer['design_refs']}))


def classify_module_name(module_stem: str) -> str | None:
    if module_stem in _LAYER_MODULES[5]:
        index = 5
    elif module_stem in _LAYER_MODULES[4] or module_stem.startswith('resource_'):
        index = 4
    elif (module_stem in _LAYER_MODULES[0]
          or module_stem.endswith(('_adapter', '_read_proof', '_read_evidence',
                                   '_read_proof_verify', '_read_ranges'))
          or module_stem.startswith('profile_launch')):
        index = 0
    elif module_stem in _LAYER_MODULES[1] or module_stem.startswith('global_config'):
        index = 1
    elif module_stem in _LAYER_MODULES[2] or module_stem.startswith('store_'):
        index = 2
    elif (module_stem in _LAYER_MODULES[3]
          or module_stem.startswith(('pipeline_', 'project_', 'verification_', 'work_'))):
        index = 3
    else:
        return None
    return ARCHITECTURE_LAYERS[index]['layer_id']


def _imported_siblings(node):
    if isinstance(node, ast.Import):
        return {alias.name.split('.')[1] for alias in node.names
                if alias.name.startswith('agent_coop.')}
    if not isinstance(node, ast.ImportFrom):
        return set()
    module = node.module or ''
    if node.level:
        if node.level != 1:
            return set()
        return {module.split('.')[0]} if module else {
            alias.name.split('.')[0] for alias in node.names
        }
    if module == 'agent_coop':
        return {alias.name.split('.')[0] for alias in node.names}
    if module.startswith('agent_coop.'):
        return {module.split('.')[1]}
    return set()


def _dependency_violations(path):
    if path.stem in OUTER_INTERFACE_MODULES:
        return []
    tree = ast.parse(path.read_bytes(), filename=str(path))
    violations = []
    for node in ast.walk(tree):
        for target in sorted(_imported_siblings(node) & (OUTER_INTERFACE_MODULES - {'__init__'})):
            violations.append({
                'importer': f'agent_coop/{path.stem}.py',
                'imported': f'agent_coop/{target}.py',
                'code': 'core_imports_outer_interface',
            })
    return violations


def audit_architecture_catalog_and_imports(root) -> dict:
    package = Path(root) / 'agent_coop'
    paths = sorted(package.glob('*.py')) if package.is_dir() else []
    if not paths:
        return {'aligned': False, 'total_modules': 0, 'unmapped_modules': [],
                'dependency_violations': [{'code': 'missing_package_dir'}],
                'layers': []}
    modules = {layer['layer_id']: [] for layer in ARCHITECTURE_LAYERS}
    unmapped = []
    violations = []
    for path in paths:
        name = f'agent_coop/{path.stem}.py'
        layer_id = classify_module_name(path.stem)
        if layer_id is None:
            unmapped.append(name)
        else:
            modules[layer_id].append(name)
        violations.extend(_dependency_violations(path))
    layers = [
        {'layer_id': layer['layer_id'], 'arch_layer': layer['arch_layer'],
         'module_count': len(modules[layer['layer_id']]),
         'modules': modules[layer['layer_id']],
         'design_refs': list(layer['design_refs'])}
        for layer in ARCHITECTURE_LAYERS
    ]
    return {'aligned': not unmapped and not violations, 'total_modules': len(paths),
            'unmapped_modules': sorted(unmapped),
            'dependency_violations': violations, 'layers': layers}
