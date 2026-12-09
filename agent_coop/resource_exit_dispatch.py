"""受管 worktree 退出闭环的受信 Stage 派发；不覆盖 branch 退出路径。

本模块只承载原 resource_exit 迁出的派发主体/运行时/授权/启动职责；
branch 行禁止进入任何 Stage claim 或 dispatch，仍由 resource_exit 原 Runner 入口推进。
"""
import json
import re

from .resource_exit import COPY_MODE
from .resource_policy import authorize, read_ref, selected_policy
from .store import canonical_digest

DISPATCH_SCHEMA = 'resource-exit-dispatch/1'
DISPATCH_FIELDS = frozenset(('schema resource_id work_ref policy_digest object_digest epoch '
                            'stage role actor_id source_digest subject_digest attempt_id session_id '
                            'profile_ref prompt_ref authority_ref required_reads').split())


def _dispatch_subject(state, p, row, ticket):
    from . import resource_review as review
    from .resource_exit import next_action
    action, phase, roles = next_action(state, row)
    stage, role, actor = (ticket[key] for key in ('stage', 'role', 'actor_id'))
    if not all(isinstance(value, str) and value for value in (stage, role, actor)):
        raise ValueError('resource closing dispatch role or actor invalid')
    if actor == p['author_id'] or actor in row['participants']:
        raise ValueError('resource closing dispatch independence unproven')
    if action == 'review' and stage == phase and role in roles:
        return review.subject(state, row, phase)
    approved = p['managed_exit']['cold_actors']
    if (action == 'prepare_remove' and phase == 'archive_adoption' and stage == 'cold'
            and approved.get(role) == actor):
        return review.cold_subject(row, role, actor)
    raise ValueError('resource closing dispatch stage or role not applicable')


def _dispatch_runtime(ticket):
    from . import adapters
    if any(not isinstance(ticket[key], str) or not re.fullmatch('[A-Za-z0-9._-]{1,96}', ticket[key])
           or ticket[key] in ('.', '..') for key in ('attempt_id', 'session_id')):
        raise ValueError('resource closing dispatch attempt/session identity invalid')
    profile = json.loads(read_ref(ticket['profile_ref']))
    pin, error = adapters.profile_pin(profile, 'profile missing')
    if pin is None:
        raise ValueError(f'resource closing dispatch {error}')
    if adapters._validate_permissions(profile)['write_files']:
        raise ValueError('resource closing dispatch must use a read-only profile')
    prompt = read_ref(ticket['prompt_ref']).decode('utf-8')
    if not prompt or not isinstance(ticket['required_reads'], list):
        raise ValueError('resource closing dispatch original input required')
    for ref in ticket['required_reads']:
        read_ref(ref)
    return profile, prompt


def authorize_dispatch(state, ref, controller):
    """从同一已发布主体验证受信派发，不把模型结果当成启动许可。"""
    from .resource_evolution import guard_optional
    from .resource_reclaim import registry
    ticket = json.loads(read_ref(ref))
    if (not isinstance(ticket, dict) or set(ticket) != DISPATCH_FIELDS or ticket['schema'] != DISPATCH_SCHEMA
            or not isinstance(ticket['resource_id'], str)):
        raise ValueError('resource closing dispatch original invalid')
    row = registry(state)['rows'].get(ticket['resource_id'])
    if (state['config'].get('authority_scope') != 'stage_store' or state['phase'] not in ('ready', 'closing')
            or row is None or row.get('exit_mode') == COPY_MODE or 'work_terminal' not in row or row['accepted']
            or any(ticket[key] != row[key] for key in ('work_ref', 'policy_digest', 'object_digest', 'epoch'))):
        raise ValueError('resource closing dispatch subject differs from bound object')
    p = selected_policy(state, row['policy_digest'])
    guard_optional(state, row['policy_digest'])
    subject = _dispatch_subject(state, p, row, ticket)
    if (ticket['source_digest'] != canonical_digest(p['source_refs'])
            or ticket['authority_ref'] != p['managed_exit']['authority_ref']
            or ticket['subject_digest'] != canonical_digest(subject)):
        raise ValueError('resource closing dispatch subject differs from required phase')
    profile, prompt = _dispatch_runtime(ticket)
    if ticket['stage'] == 'cold' and subject['manifest_ref'] not in ticket['required_reads']:
        raise ValueError('resource closing dispatch COLD manifest read not bound')
    exact = {'dispatch': ticket, 'dispatch_ref': ref, 'revision': state['revision']}
    proof = authorize(state, controller, 'resource_exit_dispatch', exact, selected=p)
    if proof['actor_id'] != ticket['actor_id'] or proof.get('dispatch_digest') != canonical_digest(ticket):
        raise ValueError('resource closing dispatch actual stage authority missing')
    return ticket, profile, prompt


def _launch_dispatch(store, state, controller, rid, ref):
    from .runtime import invoke_sealed
    from .store_claim import START_REQUEST, StageCustody
    ticket = json.loads(read_ref(ref))
    if not isinstance(ticket, dict) or ticket.get('resource_id') != rid:
        raise ValueError('resource closing dispatch differs from selected row')
    request = {'schema': START_REQUEST, 'dispatch_ref': ref}
    result = store.issue_start_permit(request, expected_revision=state['revision'], controller_check=controller)
    if result['decision'] == 'idempotent':
        return False
    if result['decision'] != 'appended':
        raise ValueError(f'resource closing stage blocked: {result["code"]}')
    current = store.read()
    claim = next(c for c in current['data']['claims'] if c['record_digest'] == result['item_digest'])
    profile, prompt = _dispatch_runtime(ticket)
    seal = {key: ticket[key] for key in ('attempt_id', 'actor_id', 'work_ref', 'required_reads')}
    seal.update(subject_sha256=ticket['subject_digest'], config_digest=current['config_digest'])
    log = store.runtime_dir / 'resource-exit' / ticket['attempt_id']
    invoke_sealed(profile, prompt, store.root, log, ticket['session_id'], seal, custody=StageCustody(store, claim))
    if not (log / 'terminal-seal.json').is_file():
        raise ValueError('resource closing stage original terminal seal missing')
    return True
