"""Command handlers for capability discovery and project operations."""

import argparse
import hashlib
import inspect
import json
import time
from pathlib import Path

from .capability_discovery_allocator import AllocationHoldError, allocate_diverse_topology
from .cli_docs_commands import execute_docs_subcommand, register_docs_subcommand
from .cli_pool_gate_commands import (
    add_pool_gate_cli_args, execute_pool_gate_subcommand, has_cli_pool_gate_input,
    load_effective_selection_policy, register_pool_gate_subcommand,
)
from .cli_product_extensions import (
    EXTENSION_COMMANDS, execute_extension_subcommand, register_extension_subcommands,
)
from .collaboration_status_projector import (
    project_collaboration_and_roadmap_status, render_markdown_status_projection,
)
from .headless_subprocess_watchdog import (
    make_watched_probe_driver, run_watched_headless_subprocess,
)
from .live_capability_scanner import AdaptivePoolConcurrencyTracker
from .pool_gate_policy import PoolGateBlockedError, require_pool_dispatch_allowed
from .runtime_environment_discovery import (
    discover_user_environment, inspect_environment_readiness,
)
from .user_selection_policy import (
    SelectionPolicyError, apply_user_selection_policy,
    normalize_pool_usage_weights, normalize_prior_pool_usage,
)

PRODUCT_COMMANDS = ('discover', 'allocate', 'pool-gate', 'project-status', 'watched-exec', 'docs', *EXTENSION_COMMANDS)


def _read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))

def _json_default(value):
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError(f'Object of type {type(value).__name__} is not JSON serializable')

def _json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2, default=_json_default)

def _emit_json(value, output=None):
    text = _json_text(value)
    if output is not None:
        output.write_text(text + '\n', encoding='utf-8')
    else:
        print(text)

def _roles(value):
    return tuple(part.strip() for part in value.split(',') if part.strip())

def _register_selection(command, exec_roles):
    command.add_argument('--exec-roles', default=exec_roles)
    command.add_argument('--audit-roles', default='REVIEW-SPEC,REVIEW-QUALITY,SUP')
    command.add_argument('--now-ts', type=int, default=None)
    command.add_argument('--pool-limits', type=Path)
    command.add_argument('--pool-weights', type=Path)
    command.add_argument('--selection-policy', type=Path)
    command.add_argument('--output', type=Path)
    add_pool_gate_cli_args(command)


def _register_discover(commands):
    command = commands.add_parser('discover')
    _register_selection(command, 'EXEC-E1')
    command.add_argument('--spec', type=Path, required=True)
    command.add_argument('--ttl-seconds', type=int, default=3600)
    command.add_argument('--policy-digest', default='policy-v1')

def _register_allocate(commands):
    command = commands.add_parser('allocate')
    _register_selection(command, 'EXEC-E1,EXEC-E2')
    command.add_argument('--candidates', type=Path, required=True)
    command.add_argument('--max-credit-multiplier', type=float, default=0.85)
    command.add_argument('--prior-pool-usage', type=Path)
    command.add_argument('--prior-tainted', default='')

def _register_status(commands):
    command = commands.add_parser('project-status')
    command.add_argument('--input', type=Path, required=True)
    command.add_argument('--format', choices=('json', 'markdown', 'both'), default='json')
    command.add_argument('--output-json', type=Path)
    command.add_argument('--output-md', type=Path)

def _register_watched(commands):
    command = commands.add_parser('watched-exec')
    command.add_argument('--idle-timeout', type=float, default=60.0)
    command.add_argument('--wall-timeout', type=float, default=300.0)
    command.add_argument('--cwd', type=Path)
    command.add_argument('--no-scratch-cwd', action='store_true')
    command.add_argument('--protected-path', action='append', type=Path, default=[])
    command.add_argument('--completion-artifact', type=Path)
    command.add_argument('--backend-pool', default=None)
    add_pool_gate_cli_args(command, include_selection_policy=True)
    command.add_argument('cmd', nargs=argparse.REMAINDER)


def register_product_subcommands(commands):
    _register_discover(commands)
    _register_allocate(commands)
    register_pool_gate_subcommand(commands)
    _register_status(commands)
    _register_watched(commands)
    register_docs_subcommand(commands)
    register_extension_subcommands(commands)


def _probe_driver(specification):
    if 'probe_outcomes' in specification:
        outcomes = specification['probe_outcomes']

        def lookup(spec, executable):
            return outcomes[spec['adapter_id']]

        return lookup
    commands = specification['probe_commands']

    def argv_builder(spec, executable):
        return commands[spec['adapter_id']]

    def response_parser(spec, executable, outcome):
        return json.loads(outcome['stdout_bytes'].decode('utf-8'))

    return make_watched_probe_driver(argv_builder, response_parser)


def _selection(args, profiles, effective_policy=None):
    if effective_policy is not None:
        return apply_user_selection_policy(
            profiles, effective_policy, audit_roles=_roles(args.audit_roles),
        )
    return None


def _weight_options(args, selection):
    weights = dict(selection['pool_usage_weights']) if selection is not None else {}
    if getattr(args, 'pool_weights', None) is not None:
        weights.update(normalize_pool_usage_weights(_read_json(args.pool_weights)))
    prior = (normalize_prior_pool_usage(_read_json(args.prior_pool_usage))
             if getattr(args, 'prior_pool_usage', None) is not None else {})
    options = {}
    if weights:
        options['pool_usage_weights'] = weights
    if prior:
        options['prior_pool_usage'] = prior
    return options


def _selection_options(selection):
    if selection is None:
        return {}
    return {key: selection[key] for key in (
        'audit_role_min_rank', 'prefer_higher_capability', 'pool_gate_policy',
    )}


def _discover_snapshot(args, effective_policy, now):
    specification = _read_json(args.spec)
    options = {}
    if (effective_policy is not None
            and 'pool_gate_policy' in inspect.signature(discover_user_environment).parameters):
        options['pool_gate_policy'] = effective_policy
    return discover_user_environment(
        specification['adapter_specs'], probe_driver=_probe_driver(specification),
        lineage_policy=specification['lineage_policy'],
        tier_policy=specification['tier_policy'], now_ts=now,
        ttl_seconds=args.ttl_seconds, policy_digest=args.policy_digest, **options,
    )


def _policy_error(args, error):
    _emit_json({'status': 'invalid_selection_policy', 'code': error.code,
                'message': str(error)}, getattr(args, 'output', None))
    return 1


def _discover(args):
    try:
        effective_policy = load_effective_selection_policy(args)
        now = int(time.time()) if args.now_ts is None else args.now_ts
        snapshot = _discover_snapshot(args, effective_policy, now)
        configured = _read_json(args.pool_limits) if args.pool_limits else None
        tracker = AdaptivePoolConcurrencyTracker(configured)
        pools = {p['backend_pool_id'] for p in snapshot['dispatchable_profiles']}
        limits = tracker.effective_limits(pools, now_ts=now)
        selection = _selection(args, snapshot['dispatchable_profiles'], effective_policy)
        selected_snapshot = (dict(snapshot, dispatchable_profiles=selection['selected_profiles'])
                             if selection is not None else snapshot)
        options = _selection_options(selection)
        options.update(_weight_options(args, selection))
        readiness = inspect_environment_readiness(
            selected_snapshot, exec_roles=_roles(args.exec_roles),
            audit_roles=_roles(args.audit_roles), now_ts=now,
            pool_concurrency_limits=limits, **options,
        )
    except SelectionPolicyError as error:
        return _policy_error(args, error)
    result = {'snapshot': snapshot, 'pool_limits': limits, 'readiness': readiness}
    if selection is not None:
        result['selection'] = selection
    _emit_json(result, args.output)
    return 0 if readiness.get('ready', False) else 1


def _allocate(args):
    try:
        effective_policy = load_effective_selection_policy(args)
        data = _read_json(args.candidates)
        candidates = data['candidates'] if isinstance(data, dict) else data
        limits = _read_json(args.pool_limits) if args.pool_limits else None
        now_ts = int(time.time()) if args.now_ts is None else args.now_ts
        selection = _selection(args, candidates, effective_policy)
        if selection is not None:
            candidates = selection['selected_profiles']
        options = _selection_options(selection)
        options.update(_weight_options(args, selection))
        result = allocate_diverse_topology(
            candidates, exec_roles=_roles(args.exec_roles), audit_roles=_roles(args.audit_roles),
            now_ts=now_ts, max_credit_multiplier=args.max_credit_multiplier,
            pool_concurrency_limits=limits, prior_tainted_families=frozenset(_roles(args.prior_tainted)),
            **options,
        )
    except SelectionPolicyError as error:
        return _policy_error(args, error)
    except AllocationHoldError as error:
        _emit_json({'status': 'hold', 'code': error.code, 'message': str(error)}, args.output)
        return 1
    output = {'status': 'allocated', 'allocation': result}
    if selection is not None:
        output.update(selection_policy_digest=selection['selection_policy_digest'],
                      deselected_profiles=selection['deselected_profiles'])
    _emit_json(output, args.output)
    return 0


def _project_status(args):
    projection = project_collaboration_and_roadmap_status(**_read_json(args.input))
    markdown = render_markdown_status_projection(projection)
    text = _json_text(projection)
    if args.output_json is not None:
        args.output_json.write_text(text + '\n', encoding='utf-8')
    if args.output_md is not None:
        args.output_md.write_text(markdown, encoding='utf-8')
    if args.format in ('json', 'both'):
        print(text)
    if args.format in ('markdown', 'both'):
        print(markdown, end='')
    return 0


def _watched_exec(args):
    try:
        if getattr(args, 'backend_pool', None) is not None or has_cli_pool_gate_input(args):
            effective_policy = load_effective_selection_policy(args)
            if effective_policy is not None:
                require_pool_dispatch_allowed(args.backend_pool, effective_policy)
    except SelectionPolicyError as error:
        return _policy_error(args, error)
    except PoolGateBlockedError as err:
        _emit_json({'status': 'blocked_by_pool_gate', 'code': err.code,
                    'backend_pool_id': err.backend_pool_id, 'reason': err.reason, 'returncode': 2})
        return 2
    command = list(args.cmd)
    if command and command[0] == '--':
        command.pop(0)
    if not command:
        raise ValueError('watched-exec requires a command')
    result = run_watched_headless_subprocess(
        command, idle_timeout_sec=args.idle_timeout, wall_timeout_sec=args.wall_timeout,
        cwd=args.cwd, use_isolated_scratch_cwd=args.cwd is None and not args.no_scratch_cwd,
        protected_paths=args.protected_path, completion_artifact_path=args.completion_artifact,
    )
    stdout, stderr = result.pop('stdout_bytes'), result.pop('stderr_bytes')
    result.update(stdout=stdout.decode('utf-8', errors='replace'),
                  stderr=stderr.decode('utf-8', errors='replace'),
                  stdout_sha256=hashlib.sha256(stdout).hexdigest())
    _emit_json(result)
    return 0 if result['status'] == 'completed' and result['returncode'] == 0 else 1


def execute_product_subcommand(args) -> int:
    if args.command in EXTENSION_COMMANDS:
        return execute_extension_subcommand(args)
    handlers = {'discover': _discover, 'allocate': _allocate,
                'pool-gate': execute_pool_gate_subcommand, 'project-status': _project_status,
                'watched-exec': _watched_exec, 'docs': execute_docs_subcommand}
    return handlers[args.command](args)
