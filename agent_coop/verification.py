"""Repository verification shared by local and continuous checks."""
import ast
import json
import os
import re
import subprocess
import unittest
from pathlib import Path
from urllib.parse import unquote

from .arch_layer_catalog import all_architecture_design_refs, audit_architecture_catalog_and_imports
from .collaboration_doc_governance import DocGovernanceError
from .doc_hygiene_auditor import (
    audit_doc_hygiene_and_freshness, discover_default_doc_governance_policy_path,
    validate_doc_governance_policy,
)
from .doc_truth_auditor import (
    audit_cli_doc_coverage, audit_code_doc_bindings, audit_links_anchors_and_assets,
    extract_roadmap_items_from_markdown,
)

KNOWN_CLI_SUBCOMMANDS = (
    'init', 'run', 'status', 'pause', 'resume', 'serve', 'resources', 'verify',
    'discover', 'allocate', 'pool-gate', 'project-status', 'watched-exec', 'docs',
    'config', 'onboard', 'dashboard', 'mcp',
)


def _roadmap(root):
    text = (root / 'docs/roadmap.md').read_text(encoding='utf-8-sig')
    return extract_roadmap_items_from_markdown(text)


def _roadmap_audit(root):
    try:
        return {'ok': True, 'item_count': len(_roadmap(root)), 'error': None}
    except (OSError, DocGovernanceError) as err:
        return {'ok': False, 'item_count': 0, 'error': str(err)}


def _bindings_audit(root, path):
    if path is None:
        return None
    try:
        bindings = json.loads(Path(path).read_text(encoding='utf-8-sig'))
        return audit_code_doc_bindings(root, bindings)
    except (DocGovernanceError, OSError, ValueError) as err:
        return {'aligned': False, 'checked_documents': 0,
                'violations': [{'code': getattr(err, 'code', 'invalid_code_doc_bindings')}]}


def _hygiene_audit(root, policy_path):
    if policy_path is None:
        return None, None
    try:
        raw = json.loads(Path(policy_path).read_text(encoding='utf-8-sig'))
        policy = validate_doc_governance_policy(raw)
        result = audit_doc_hygiene_and_freshness(
            root, policy, known_cli_subcommands=KNOWN_CLI_SUBCOMMANDS,
        )
        return result, policy
    except (DocGovernanceError, OSError, ValueError) as err:
        return ({'ok': False, 'checked_paths': [], 'live_metrics': {},
                 'violations': [{'code': getattr(err, 'code', 'invalid_doc_governance_policy')}]},
                None)


def run_repository_doc_audit(
    root: Path, *, bindings_path: Path | None = None,
    hygiene_policy_path: Path | None = None,
) -> dict:
    root = Path(root)
    policy_path = (hygiene_policy_path if hygiene_policy_path is not None
                   else discover_default_doc_governance_policy_path(root))
    hygiene, policy = _hygiene_audit(root, policy_path)
    if bindings_path is None and policy and policy.get('bindings_path'):
        bindings_path = root / policy['bindings_path']
    arch = audit_architecture_catalog_and_imports(root)
    links = audit_links_anchors_and_assets(root, design_refs=all_architecture_design_refs())
    coverage = audit_cli_doc_coverage(root, KNOWN_CLI_SUBCOMMANDS, doc_rel_path='README.md')
    roadmap = _roadmap_audit(root)
    bindings = _bindings_audit(root, bindings_path)
    aligned = (arch['aligned'] and links['ok'] and coverage['ok'] and roadmap['ok']
               and (bindings is None or bindings['aligned'])
               and (hygiene is None or hygiene['ok']))
    return {'aligned': aligned, 'architecture': arch, 'links_and_assets': links,
            'cli_doc_coverage': coverage, 'roadmap_slice_table': roadmap,
            'code_doc_bindings': bindings, 'doc_hygiene': hygiene}


def source_limits(root):
    failures, targets = [], []
    for directory in ('agent_coop', 'tests'):
        for path in sorted((root / directory).glob('*.py')):
            source = path.read_text(encoding='utf-8-sig')
            lines = len(source.splitlines())
            tree = ast.parse(source, filename=str(path))
            if lines > 500:
                failures.append(f'{path.relative_to(root)}: {lines} lines > 500')
            elif lines > 300:
                targets.append(f'{path.relative_to(root)}: {lines} lines > target 300')
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    size = node.end_lineno - node.lineno + 1
                    if size > 80:
                        failures.append(f'{path.name}:{node.lineno} {node.name}: {size} > 80')
                    elif size > 40:
                        targets.append(f'{path.name}:{node.lineno} {node.name}: {size} > target 40')
    return failures, targets


def documentation(root):
    failures, count = [], 0
    for path in root.rglob('*.md'):
        if any(part.startswith('.') for part in path.relative_to(root).parts):
            continue
        text = path.read_text(encoding='utf-8-sig')
        for raw in re.findall(r'(?<!!)\[[^\]]+\]\(([^)]+)\)', text):
            target = raw.strip('<>').split('#', 1)[0]
            if not target or re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*:', target):
                continue
            target = unquote(target)
            count += 1
            if not (path.parent / target).resolve(strict=False).exists():
                failures.append(f'{path.relative_to(root)}: missing link {target}')
    return failures, count


def doc_governance_checks(root):
    audit = run_repository_doc_audit(root)
    failures = []
    architecture = audit['architecture']
    if not architecture['aligned']:
        failures.append(
            'Architecture audit failed: unmapped modules: '
            f"{architecture['unmapped_modules']}; dependency violations: "
            f"{architecture['dependency_violations']}"
        )
    links = audit['links_and_assets']
    if not links['ok']:
        failures.extend(f'Documentation reference: {item}' for item in links['failures'])
    coverage = audit['cli_doc_coverage']
    if not coverage['ok']:
        failures.append(f"Undocumented CLI subcommands: {coverage['undocumented']}")
    roadmap = audit['roadmap_slice_table']
    if not roadmap['ok']:
        failures.append(f"Roadmap slice table: {roadmap['error']}")
    bindings = audit.get('code_doc_bindings')
    if bindings is not None and not bindings['aligned']:
        failures.extend(f'Code-doc binding: {item}' for item in bindings['violations'])
    hygiene = audit.get('doc_hygiene')
    if hygiene is not None and not hygiene['ok']:
        failures.extend(f'Doc hygiene/freshness: {item}' for item in hygiene['violations'])
    return failures


def verify():
    root = Path(__file__).resolve().parent.parent
    suite = unittest.defaultTestLoader.discover(str(root / 'tests'), top_level_dir=str(root))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    failures, targets = source_limits(root)
    failures.extend(doc_governance_checks(root))
    diff = subprocess.run(
        ['git', 'diff', '--check'], cwd=root, capture_output=True,
        text=True, env=dict(os.environ),
    )
    if diff.returncode:
        failures.append(diff.stdout + diff.stderr)
    for message in targets:
        print(f'REVIEW TARGET: {message}')
    for message in failures:
        print(f'FAIL: {message}')
    passed = result.wasSuccessful() and not failures
    print(f"Verification {'passed' if passed else 'failed'}: {len(failures)} gate failures")
    return 0 if passed else 1
