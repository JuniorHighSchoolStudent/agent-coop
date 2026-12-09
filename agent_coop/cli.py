"""Explicit lifecycle entry point; Store remains authoritative for state."""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .cli_commands import (
    PRODUCT_COMMANDS,
    execute_product_subcommand,
    register_product_subcommands,
)


def parser():
    root = argparse.ArgumentParser(description='Agent Coop \u9694\u79bb\u534f\u4f5c\u6837\u4f8b')
    commands = root.add_subparsers(dest='command', required=True)
    for name in ('init', 'run', 'status', 'pause', 'resume', 'serve', 'resources'):
        command = commands.add_parser(name)
        command.add_argument('root', type=Path)
        if name == 'init':
            command.add_argument('--profiles', type=Path, required=True)
        elif name == 'run':
            command.add_argument('--max-steps', type=int)
        elif name == 'serve':
            command.add_argument('--port', type=int, default=8765)
        elif name == 'resources':
            command.add_argument('--offset', type=int, default=0)
            command.add_argument('--observations', nargs='?', const='current', choices=('current', 'all'))
        elif name == 'status':
            command.add_argument(
                '--view', default='current',
                choices=('current', 'history', 'recovery', 'roadmap'))
    commands.add_parser('verify')
    register_product_subcommands(commands)
    return root


def _validate_args(args):
    if args.command == 'run' and args.max_steps is not None and args.max_steps < 0:
        raise ValueError('--max-steps must be non-negative')
    if args.command == 'serve' and not 0 <= args.port <= 65535:
        raise ValueError('--port must be between 0 and 65535')


def _open_store(args):
    from .store import Store
    from .paths import checked, canonical_absolute
    if args.command == 'status':
        canonical_absolute(args.root)
        canonical_absolute(args.root / '.runtime' / 'state.sqlite')
    else:
        checked(args.root, '.runtime/state.sqlite')
    return Store(args.root)


def _execute_store(args, store):
    if args.command == 'resources':
        if args.observations is None:
            from .resource_reclaim import inventory_page
            result = inventory_page(store, args.offset)
        else:
            from .resource_observation import page
            result = page(store.read(), args.offset, view=args.observations)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == 'run':
        from .runner import Runner
        from .sample import handlers
        Runner(args.root, handlers(args.root)).run(max_steps=args.max_steps)
    elif args.command == 'pause':
        store.pause()
    elif args.command == 'resume':
        state = store.read()
        if state['phase'] in ('blocked', 'reconciliation_required'):
            print(f'agent-coop: cannot resume from phase {state["phase"]}',
                  file=sys.stderr)
            return 1
        store.resume()
    elif args.command == 'serve':
        from .web import serve
        serve(args.root, args.port)
    state = store.read()
    from .status_read import payload
    body = payload(args.root, view=getattr(args, 'view', 'current'), state=state)
    print(json.dumps(body, ensure_ascii=False, indent=2))
    return 1 if state['phase'] in ('blocked', 'reconciliation_required', 'closing') else 0


def execute(args):
    if args.command in PRODUCT_COMMANDS:
        return execute_product_subcommand(args)
    if args.command == 'verify':
        from .verification import verify
        return verify()
    _validate_args(args)
    if args.command == 'init':
        from .sample import initialize
        profiles = json.loads(args.profiles.read_text(encoding='utf-8-sig'))
        state = initialize(args.root, profiles)
        print(json.dumps(state, ensure_ascii=False, indent=2))
        return 0
    return _execute_store(args, _open_store(args))


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result = execute(args)
        return result if isinstance(result, int) else 0
    except (ValueError, OSError, RuntimeError, KeyError, sqlite3.Error) as error:
        print(f'agent-coop: {error}', file=sys.stderr)
        return 2
