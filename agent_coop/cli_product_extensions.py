"""Product CLI extensions: layered config, onboarding, dashboard, and MCP."""
import json
from pathlib import Path

from .dashboard_server import serve_dashboard
from .dashboard_service_manager import get_dashboard_service_status, start_dashboard_service, stop_dashboard_service
from .dashboard_snapshot_service import build_dashboard_snapshot
from .layered_config_manager import (
    LayeredConfigError, apply_config_patch, load_effective_config, preview_config_patch,
)
from .mcp_stdio_server import serve_mcp_stdio
from .project_external_onboarder import (
    ExternalOnboardingError, inspect_external_project, onboard_external_project,
)

EXTENSION_COMMANDS = ('config', 'onboard', 'dashboard', 'mcp')
_CONFIG_ERRORS = (LayeredConfigError, ExternalOnboardingError, ValueError)


def _add_project_paths(parser, *, port=False, candidates=False, output=False, positional='target_root'):
    if positional == 'dashboard_args':
        parser.add_argument('dashboard_args', nargs='*', default=())
    else:
        parser.add_argument('target_root', type=Path, nargs='?', default=None)
    parser.add_argument('--project', type=Path, default=None)
    if port:
        parser.add_argument('--port', type=int, default=None)
    parser.add_argument('--global-config', type=Path, default=None)
    parser.add_argument('--project-config', type=Path, default=None)
    if candidates:
        parser.add_argument('--candidates', type=Path, default=None)
    if output:
        parser.add_argument('--output', type=Path, default=None)


def _add_patch_args(parser):
    parser.add_argument('--scope', choices=('project', 'global'), default='project')
    parser.add_argument('--patch-json', '--set-json', dest='patch_json', type=str, default=None)
    parser.add_argument('--patch-file', type=Path, default=None)
    parser.add_argument('--candidates', type=Path, default=None)
    parser.add_argument('--expected-sha256', type=str, default=None)
    parser.add_argument('--no-cas', action='store_true')


def _register_config(commands):
    command = commands.add_parser('config')
    actions = command.add_subparsers(dest='config_action', required=True)
    show = actions.add_parser('show')
    _add_project_paths(show, output=True)
    for name in ('preview', 'set'):
        sub = actions.add_parser(name)
        _add_project_paths(sub, output=True)
        _add_patch_args(sub)


def _register_onboard(commands):
    command = commands.add_parser('onboard')
    command.add_argument('target_root', type=Path, nargs='?', default=None)
    command.add_argument('--project', type=Path, default=None)
    command.add_argument('--port', type=int, default=None)
    command.add_argument('--serve', action='store_true')
    command.add_argument('--foreground', action='store_true')
    command.add_argument('--mode', choices=('observe', 'active'), default='observe')
    command.add_argument('--project-id', type=str, default=None)
    command.add_argument('--state-dir', type=Path, default=None)
    command.add_argument('--inspect-only', action='store_true')
    command.add_argument('--force', action='store_true')
    command.add_argument('--strict-new', action='store_true')
    command.add_argument('--no-open', action='store_true')
    command.add_argument('--output', type=Path, default=None)


def _register_dashboard(commands):
    command = commands.add_parser('dashboard')
    _add_project_paths(command, port=True, candidates=True, output=True, positional='dashboard_args')
    command.add_argument('--dump-snapshot', action='store_true')
    command.add_argument('--doc-audit', action='store_true')
    command.add_argument('--no-open', action='store_true')
    command.add_argument('--strict-port', action='store_true')
    command.add_argument('--foreground', action='store_true')


def _register_mcp(commands):
    command = commands.add_parser('mcp')
    _add_project_paths(command)


def register_extension_subcommands(commands):
    _register_config(commands)
    _register_onboard(commands)
    _register_dashboard(commands)
    _register_mcp(commands)


def _json_default(value):
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError(f'Object of type {type(value).__name__} is not JSON serializable')


def _emit(value, output):
    text = json.dumps(value, ensure_ascii=False, indent=2, default=_json_default) + '\n'
    if output is not None:
        Path(output).write_text(text, encoding='utf-8')
    print(text, end='')


def _fail(error, output):
    code = getattr(error, 'code', 'invalid_argument')
    _emit({'ok': False, 'code': code, 'message': str(error)}, output)
    return 2


def _read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def _patch_document(args):
    inline, file_path = args.patch_json, args.patch_file
    if (inline is None) == (file_path is None):
        raise ValueError('config_patch_required')
    payload = json.loads(inline) if inline is not None else _read_json(file_path)
    if not isinstance(payload, dict):
        raise ValueError('config_patch_not_object')
    return payload


def _candidate_rows(path):
    if path is None:
        return None
    data = _read_json(path)
    if isinstance(data, dict):
        data = data.get('candidates', [])
    if not isinstance(data, list):
        raise ValueError('candidates_invalid')
    return data


def _config_paths(args):
    return {'global_config_path': args.global_config, 'project_config_path': args.project_config}


def _project_root(args) -> Path:
    return args.project if args.project is not None else (
        args.target_root if getattr(args, 'target_root', None) is not None else Path('.'))


def _config_payload(args):
    root = _project_root(args)
    paths = _config_paths(args)
    if args.config_action == 'show':
        return load_effective_config(root, **paths)
    patch = _patch_document(args)
    if args.config_action == 'preview':
        return preview_config_patch(
            root, patch, target_scope=args.scope,
            candidates=_candidate_rows(args.candidates), **paths)
    if args.config_action == 'set':
        return apply_config_patch(
            root, patch, target_scope=args.scope, expected_sha256=args.expected_sha256,
            require_cas=not args.no_cas, **paths)
    raise ValueError('unknown_config_action')


def _onboard_payload(args, root):
    if args.inspect_only:
        return inspect_external_project(root)
    return onboard_external_project(
        root, mode=args.mode, project_id=args.project_id, state_dir=args.state_dir,
        force_update=args.force, dashboard_port=args.port, reuse_existing=not args.strict_new)


def _parse_dashboard_invocation(args) -> tuple[str, Path]:
    tokens = list(getattr(args, 'dashboard_args', ()) or ())
    action, pos_root = 'start', None
    for tok in tokens:
        named = tok in ('start', 'status', 'stop')
        if named and action == 'start' and pos_root is None and not (Path(tok).is_dir() and args.dump_snapshot):
            action = tok
        elif named and pos_root is not None:
            action = tok
        elif pos_root is None:
            pos_root = Path(tok)
        else:
            raise ValueError('unexpected_dashboard_argument')
    root = args.project if args.project is not None else (pos_root if pos_root is not None else Path('.'))
    return action, root

def _dashboard_payload(args):
    _action, root = _parse_dashboard_invocation(args)
    return build_dashboard_snapshot(
        root, global_config_path=args.global_config,
        project_config_path=args.project_config, candidates_path=args.candidates,
        run_doc_audit=args.doc_audit)

def _extension_payload(args):
    if args.command == 'config':
        return _config_payload(args)
    raise ValueError('unknown_extension_command')

def _dashboard_runtime(args, root):
    effective = load_effective_config(root, **_config_paths(args))['effective']
    port = args.port if args.port is not None else effective['dashboard_port']
    return port, effective['project_id']

def _serve_dashboard_foreground(args, root):
    port, project_id = _dashboard_runtime(args, root)
    serve_dashboard(
        root, port, open_browser=not args.no_open, project_id=project_id,
        strict_port=args.strict_port, global_config_path=args.global_config,
        project_config_path=args.project_config, candidates_path=args.candidates)
    return 0

def _start_detached_dashboard(args, root):
    port, project_id = _dashboard_runtime(args, root)
    svc = start_dashboard_service(
        root, port, open_browser=not args.no_open, project_id=project_id,
        global_config_path=args.global_config, project_config_path=args.project_config,
        candidates_path=args.candidates)
    _emit(svc, args.output)
    return 0

def _run_dashboard(args):
    if args.dump_snapshot:
        _emit(_dashboard_payload(args), getattr(args, 'output', None))
        return 0
    action, root = _parse_dashboard_invocation(args)
    if action == 'status':
        _emit(get_dashboard_service_status(root, port=args.port), args.output)
        return 0
    if action == 'stop':
        _emit(stop_dashboard_service(port=args.port), args.output)
        return 0
    if args.foreground:
        return _serve_dashboard_foreground(args, root)
    return _start_detached_dashboard(args, root)


def _run_onboard(args):
    root = _project_root(args)
    payload = _onboard_payload(args, root)
    output = getattr(args, 'output', None)
    if not args.serve or args.inspect_only:
        _emit(payload, output)
        return 0
    if args.foreground:
        _emit(payload, output)
        serve_dashboard(
            root, payload['dashboard_binding']['port'], open_browser=not args.no_open,
            project_id=payload['project_id'])
        return 0
    svc = start_dashboard_service(
        root, payload['dashboard_binding']['port'], open_browser=not args.no_open,
        project_id=payload['project_id'])
    payload['dashboard_service'] = svc
    payload['dashboard_binding'] = svc['dashboard_binding']
    _emit(payload, output)
    return 0


def execute_extension_subcommand(args) -> int:
    try:
        if args.command == 'mcp':
            return serve_mcp_stdio(_project_root(args), **_config_paths(args))
        if args.command == 'dashboard':
            return _run_dashboard(args)
        if args.command == 'onboard':
            return _run_onboard(args)
        _emit(_extension_payload(args), getattr(args, 'output', None))
    except _CONFIG_ERRORS as error:
        return _fail(error, getattr(args, 'output', None))
    return 0
