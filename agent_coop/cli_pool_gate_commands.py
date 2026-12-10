"""Command line configuration and inspection of pool gates."""

import json
from pathlib import Path

from .pool_gate_policy import (
    POOL_GATE_POLICY_SCHEMA, PoolGatePolicyError, apply_pool_gate_overrides,
    disabled_pools_from_policy, evaluate_pool_gate, normalize_pool_gate_policy,
)
from .user_selection_policy import SelectionPolicyError, validate_selection_policy


def add_pool_gate_cli_args(parser, *, include_selection_policy: bool = False) -> None:
    if include_selection_policy:
        parser.add_argument('--selection-policy', type=Path)
    parser.add_argument('--enable-pool', action='append', default=[])
    parser.add_argument('--disable-pool', action='append', default=[])
    enforce_group = parser.add_mutually_exclusive_group()
    enforce_group.add_argument(
        '--enforce-pool-gates', dest='enforce_pool_gates_override',
        action='store_const', const=True, default=None,
    )
    enforce_group.add_argument(
        '--no-enforce-pool-gates', dest='enforce_pool_gates_override',
        action='store_const', const=False,
    )
    _add_default_pool_args(parser)


def _add_default_pool_args(parser):
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        '--default-pool-enabled', dest='default_pool_enabled_override',
        action='store_const', const=True, default=None,
    )
    group.add_argument(
        '--default-pool-disabled', dest='default_pool_enabled_override',
        action='store_const', const=False,
    )


def has_cli_pool_gate_input(args) -> bool:
    return bool(
        getattr(args, 'selection_policy', None) is not None
        or getattr(args, 'enable_pool', None)
        or getattr(args, 'disable_pool', None)
        or getattr(args, 'enforce_pool_gates_override', None) is not None
        or getattr(args, 'default_pool_enabled_override', None) is not None
    )


def load_effective_selection_policy(args) -> dict | None:
    if not has_cli_pool_gate_input(args):
        return None
    try:
        base = (json.loads(args.selection_policy.read_text(encoding='utf-8-sig'))
                if getattr(args, 'selection_policy', None) is not None else {})
        return apply_pool_gate_overrides(
            base, enable_pools=getattr(args, 'enable_pool', ()),
            disable_pools=getattr(args, 'disable_pool', ()),
            enforce_pool_gates=getattr(args, 'enforce_pool_gates_override', None),
            default_pool_enabled=getattr(args, 'default_pool_enabled_override', None),
        )
    except PoolGatePolicyError as err:
        raise SelectionPolicyError(err.code, str(err)) from None
    except (OSError, ValueError) as err:
        raise SelectionPolicyError('invalid_selection_policy', str(err)) from None


def register_pool_gate_subcommand(commands) -> None:
    command = commands.add_parser('pool-gate')
    add_pool_gate_cli_args(command, include_selection_policy=True)
    command.add_argument('--pool', default=None)
    command.add_argument('--known-pools', default='')
    command.add_argument('--write-policy', type=Path, default=None)
    command.add_argument('--output', type=Path, default=None)


def _emit(payload, output):
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if output is None:
        print(text)
    else:
        output.write_text(text + '\n', encoding='utf-8')


def _pool_payload(args, norm):
    if args.pool is not None:
        verdict = evaluate_pool_gate(args.pool, norm)
        return dict(verdict, status=(
            'open' if verdict['allowed'] else 'blocked_by_pool_gate'
        )), 0 if verdict['allowed'] else 2
    pools = sorted(set(norm['pool_gates']) | {
        pool.strip() for pool in args.known_pools.split(',') if pool.strip()
    })
    return {
        'status': 'ok', 'enforce_pool_gates': norm['enforce_pool_gates'],
        'default_pool_enabled': norm['default_pool_enabled'],
        'gate_policy_digest': norm['gate_policy_digest'],
        'disabled_pools': sorted(disabled_pools_from_policy(norm, pools)),
        'pools': [evaluate_pool_gate(pool, norm) for pool in pools],
    }, 0


def execute_pool_gate_subcommand(args) -> int:
    try:
        effective = load_effective_selection_policy(args)
        if effective is None:
            effective = {}
        norm = normalize_pool_gate_policy(effective)
        if effective.get('schema') == 'user-model-selection-policy/1':
            validate_selection_policy(effective)
        if args.write_policy is not None:
            effective.setdefault('schema', POOL_GATE_POLICY_SCHEMA)
            args.write_policy.write_text(
                json.dumps(effective, ensure_ascii=False, indent=2) + '\n',
                encoding='utf-8',
            )
        payload, code = _pool_payload(args, norm)
    except (SelectionPolicyError, PoolGatePolicyError) as err:
        _emit({'status': 'invalid_selection_policy', 'code': err.code,
               'message': str(err)}, args.output)
        return 1
    if args.write_policy is not None:
        payload['written_policy'] = str(args.write_policy)
    _emit(payload, args.output)
    return code
