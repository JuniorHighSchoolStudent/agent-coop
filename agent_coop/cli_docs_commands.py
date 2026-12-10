"""Documentation governance command handlers."""
import hashlib
import inspect
import json
from datetime import datetime, timezone
from pathlib import Path

from .cli_pool_gate_commands import add_pool_gate_cli_args, load_effective_selection_policy
from .collaboration_doc_governance import DocGovernanceError
from .collaboration_status_projector import (
    project_collaboration_and_roadmap_status, render_markdown_status_projection,
)
from .governed_doc_lifecycle import apply_doc_amendment, propose_doc_amendment
from .user_selection_policy import SelectionPolicyError
from .verification import KNOWN_CLI_SUBCOMMANDS, _roadmap, run_repository_doc_audit


def _read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def _json_default(value):
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError(f'Object of type {type(value).__name__} is not JSON serializable')


def _json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2, default=_json_default)


def _emit(value, output=None):
    text = _json_text(value)
    if output is None:
        print(text)
    else:
        output.write_text(text + '\n', encoding='utf-8')


def _register_audit(sub):
    parser = sub.add_parser('audit')
    parser.add_argument('--root', type=Path, default=Path('.'))
    parser.add_argument('--bindings', type=Path)
    parser.add_argument('--hygiene-policy', type=Path, default=None)
    parser.add_argument('--output', type=Path)


def _register_propose(sub):
    parser = sub.add_parser('propose')
    parser.add_argument('--root', type=Path, default=Path('.'))
    parser.add_argument('--spec', type=Path, required=True)
    parser.add_argument('--output', type=Path)


def _register_apply(sub):
    parser = sub.add_parser('apply')
    parser.add_argument('--root', type=Path, default=Path('.'))
    for name in ('journal-dir', 'proposal', 'reviews', 'supervisions'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--min-review-tier-rank', type=int, default=2)
    parser.add_argument('--min-supervision-tier-rank', type=int, default=2)
    parser.add_argument('--active-pins', type=Path)
    parser.add_argument('--output', type=Path)
    add_pool_gate_cli_args(parser, include_selection_policy=True)


def _register_sync(sub):
    parser = sub.add_parser('sync-status')
    parser.add_argument('--root', type=Path, default=Path('.'))
    parser.add_argument('--template', type=Path, required=True)
    parser.add_argument('--format', choices=('json', 'markdown', 'both'), default='both')
    parser.add_argument('--output-json', type=Path)
    parser.add_argument('--output-md', type=Path)


def register_docs_subcommand(commands):
    parser = commands.add_parser('docs')
    sub = parser.add_subparsers(dest='docs_action', required=True)
    _register_audit(sub)
    _register_propose(sub)
    _register_apply(sub)
    _register_sync(sub)


def _audit(args):
    result = run_repository_doc_audit(
        args.root, bindings_path=args.bindings, hygiene_policy_path=args.hygiene_policy,
    )
    _emit(result, args.output)
    return 0 if result['aligned'] else 1


def _propose(args):
    result = propose_doc_amendment(root=args.root, **_read_json(args.spec))
    _emit(result, args.output)
    return 0


def _apply(args):
    try:
        effective_policy = load_effective_selection_policy(args)
    except SelectionPolicyError as err:
        _emit({'status': 'rejected', 'code': err.code, 'message': str(err)}, args.output)
        return 1
    result = apply_doc_amendment(
        root=args.root, journal_dir=args.journal_dir, proposal=_read_json(args.proposal),
        review_receipts=_read_json(args.reviews),
        supervision_receipts=_read_json(args.supervisions),
        active_pins=_read_json(args.active_pins) if args.active_pins else (),
        min_review_tier_rank=args.min_review_tier_rank,
        min_supervision_tier_rank=args.min_supervision_tier_rank,
        require_explicit_tier=True,
        **({'pool_gate_policy': effective_policy} if effective_policy is not None
           and 'pool_gate_policy' in inspect.signature(apply_doc_amendment).parameters else {}),
    )
    _emit(result, args.output)
    return 0


def _disk_sha(root, rel):
    path = root / rel
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _sync_projection(args):
    template = _read_json(args.template)
    slots = template.pop('doc_slots')
    template['doc_refs'] = {
        slot: {'path': value['path'], 'owner_role': value['owner_role'],
               'sha256': _disk_sha(args.root, value['path'])}
        for slot, value in slots.items()
    }
    template['roadmap_items'] = _roadmap(args.root)
    template.setdefault('recorded_at', datetime.now(timezone.utc).isoformat())
    return project_collaboration_and_roadmap_status(
        **template, disk_sha_fn=lambda rel: _disk_sha(args.root, rel),
    )


def _sync(args):
    projection = _sync_projection(args)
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


def execute_docs_subcommand(args) -> int:
    handlers = {'audit': _audit, 'propose': _propose, 'apply': _apply, 'sync-status': _sync}
    try:
        return handlers[args.docs_action](args)
    except DocGovernanceError as err:
        output = getattr(args, 'output', None)
        _emit({'status': 'rejected', 'code': err.code, 'message': str(err)}, output)
        return 1
