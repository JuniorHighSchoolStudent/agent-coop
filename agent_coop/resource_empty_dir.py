"""自有空叶目录的受权注册（B1）。

范围：`resource-reclaim-policy/4` 可选严格 opt-in `owned_empty_dirs` 的策略校验，
以及 `register_empty_dir` 动作的真实注册（精确空叶、allowlist 根、非递归空闭集、
独立审核/释放额度与明确策略 pin）。不产生任何 rmdir，不删日志/档案/原件。
维护：本模块是 owned_empty_dir 根/身份/额度/窗口校验与注册行的唯一 owner；
生命周期物退由后继单职责分支承接（暂未实现）。
状态：候选实现；仅经受权 Store.apply_resource_intent 入口调用，等待独立审核。
来源：冻结计划 5840 B1、Root 实施准入、评审定点补充 43f97、真实 RED `b-register-first-red`。
"""
import datetime
import json
import stat

from pathlib import Path

from .paths import canonical_absolute
from .resource_policy import authorize, for_action, read_ref
from .store import canonical_digest

POLICY_SCHEMA = 'resource-owned-empty-dir-policy/1'
REGISTRATION_SCHEMA = 'owned-empty-dir-registration/1'
ROW_SCHEMA = 'resource-owned-empty-dir/1'
KIND = 'owned_empty_dir'
_RETAIN = 'preserve_archive_and_retained_refs'
_POLICY_KEYS = frozenset((
    'schema', 'roots', 'owners', 'work_refs', 'max_dirs', 'max_bytes', 'window',
    'require_release', 'retention', 'archive', 'hold', 'review_roles', 'authority_ref'))
_PAYLOAD_KEYS = frozenset((
    'schema', 'path', 'owner', 'work_ref', 'participants', 'policy_digest', 'allowed_root'))


def validate_owned_policy(policy_value):
    """校验 /4 策略的 owned_empty_dirs 闭集；缺省/空/占位即拒。"""
    owned = policy_value['owned_empty_dirs']
    if (not isinstance(owned, dict) or set(owned) != _POLICY_KEYS
            or owned.get('schema') != POLICY_SCHEMA):
        raise ValueError('resource owned empty dir policy fields invalid')
    _roots(owned['roots'], owned['owners'])
    _work_refs(owned['work_refs'])
    if type(owned['max_dirs']) is not int or owned['max_dirs'] < 1:
        raise ValueError('resource owned empty dir dir capacity invalid')
    if (type(owned['max_bytes']) is not int or owned['max_bytes'] < 1
            or owned['max_bytes'] > policy_value['max_archive_bytes']):
        raise ValueError('resource owned empty dir byte capacity invalid')
    _window(owned['window'])
    if owned['require_release'] is not True:
        raise ValueError('resource owned empty dir explicit release required')
    _retention(owned['retention'])
    _archive(owned['archive'])
    _hold(owned['hold'])
    _review(owned['review_roles'])
    read_ref(owned['authority_ref'])


def _roots(roots, owners):
    if not isinstance(roots, list) or not roots:
        raise ValueError('resource owned empty dir roots required')
    seen = []
    for root in roots:
        if not isinstance(root, str) or not root or root == '*':
            raise ValueError('resource owned empty dir exact root required')
        path = canonical_absolute(root)
        if path in seen:
            raise ValueError('resource owned empty dir duplicate root')
        seen.append(path)
    if (not isinstance(owners, dict) or set(owners) != set(roots)
            or any(not isinstance(value, str) or not value or len(value) > 128
                   for value in owners.values())):
        raise ValueError('resource owned empty dir root owners invalid')


def _work_refs(work_refs):
    if (not isinstance(work_refs, dict) or not work_refs
            or any(not isinstance(key, str) or not key or len(key) > 128
                   or not isinstance(value, str) or not value or len(value) > 128
                   for key, value in work_refs.items())):
        raise ValueError('resource owned empty dir work refs invalid')


def _window(value):
    if not isinstance(value, dict) or set(value) != {'not_before', 'not_after'}:
        raise ValueError('resource owned empty dir window invalid')
    if _aware(value['not_before']) >= _aware(value['not_after']):
        raise ValueError('resource owned empty dir window invalid')


def _aware(value):
    if not isinstance(value, str):
        raise ValueError('resource owned empty dir window invalid')
    parsed = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('resource owned empty dir window invalid')
    return parsed


def _retention(value):
    if (not isinstance(value, dict)
            or set(value) != {'schema', 'original_retention_days', 'retain_condition'}
            or value['schema'] != 'resource-owned-empty-dir-retention/1'
            or type(value['original_retention_days']) is not int
            or value['original_retention_days'] != 0
            or value['retain_condition'] != _RETAIN):
        raise ValueError('resource owned empty dir retention invalid')


def _archive(value):
    if (not isinstance(value, dict) or set(value) != {'schema', 'storage_scope'}
            or value['schema'] != 'resource-owned-empty-dir-archive/1'
            or value['storage_scope'] != 'local_only'):
        raise ValueError('resource owned empty dir archive invalid')


def _hold(value):
    if (not isinstance(value, dict) or set(value) != {'schema', 'hold'}
            or value['schema'] != 'resource-owned-empty-dir-hold/1'
            or value['hold'] != 'clear'):
        raise ValueError('resource owned empty dir hold invalid')


def _review(value):
    if not isinstance(value, dict) or set(value) != {'pre', 'post'}:
        raise ValueError('resource owned empty dir review roles invalid')
    for phase in ('pre', 'post'):
        roles = value[phase]
        if (not isinstance(roles, list) or len(roles) != 2
                or any(not isinstance(role, str) or not role for role in roles)
                or len(set(roles)) != 2):
            raise ValueError('resource owned empty dir independent review roles required')


def register(state, request, proof):
    """真实注册一个精确空叶目录；不产生任何 rmdir，缺任一前置即零效果拒绝。"""
    payload = request['payload']
    _payload(payload)
    p = for_action(state, request['resource_id'], 'register_empty_dir', payload)
    owned = p.get('owned_empty_dirs')
    if not isinstance(owned, dict):
        raise ValueError('resource owned empty dir opt-in policy required')
    allowed_root = canonical_absolute(payload['allowed_root'])
    roots = {canonical_absolute(root) for root in owned['roots']}
    if allowed_root not in roots:
        raise ValueError('resource owned empty dir root not allowlisted')
    path = canonical_absolute(payload['path'])
    if path == allowed_root or not Path(path).is_relative_to(allowed_root):
        raise ValueError('resource owned empty dir path must be strict child of root')
    owners = {canonical_absolute(root): owner for root, owner in owned['owners'].items()}
    if owners.get(allowed_root) != payload['owner']:
        raise ValueError('resource owned empty dir root owner mismatch')
    if owned['work_refs'].get(payload['work_ref']) != payload['owner']:
        raise ValueError('resource owned empty dir work owner mismatch')
    _participants(payload)
    _empty(path)
    identity = _identity(path)
    root_identity = _identity(allowed_root)
    parent_chain = _chain(allowed_root, path)
    _duplicate(state, path)
    _capacity(state, p, owned)
    _in_window(owned['window'])
    return {
        'schema': ROW_SCHEMA, 'kind': KIND, 'resource_id': request['resource_id'],
        'identity': identity, 'object_digest': canonical_digest(identity),
        'root_identity': root_identity, 'parent_chain': parent_chain,
        'owner': payload['owner'], 'work_ref': payload['work_ref'],
        'participants': list(payload['participants']), 'epoch': 1,
        'state': 'held', 'accepted': False, 'reviews': {},
        'reason': 'owned empty leaf held; owner release and independent review required',
        'recheck_condition': 'exact empty leaf identity/parents re-checked before rmdir',
        'allowed_root': allowed_root, 'policy_digest': payload['policy_digest'],
    }


def _payload(payload):
    if (not isinstance(payload, dict) or set(payload) != _PAYLOAD_KEYS
            or payload.get('schema') != REGISTRATION_SCHEMA):
        raise ValueError('resource owned empty dir registration fields invalid')
    if not isinstance(payload['path'], str) or not isinstance(payload['allowed_root'], str):
        raise ValueError('resource owned empty dir absolute path required')


def _participants(payload):
    if (not isinstance(payload['owner'], str) or not payload['owner'] or len(payload['owner']) > 128
            or not isinstance(payload['work_ref'], str) or not payload['work_ref']
            or len(payload['work_ref']) > 128):
        raise ValueError('resource owned empty dir owner/work ref invalid')
    parts = payload['participants']
    if (not isinstance(parts, list) or not parts
            or any(not isinstance(item, str) or not item for item in parts)
            or len(set(parts)) != len(parts)):
        raise ValueError('resource owned empty dir participants invalid')
    if payload['owner'] not in parts:
        raise ValueError('resource owned empty dir owner must participate in release')


def _empty(path):
    try:
        info = Path(path).lstat()
    except OSError as exc:
        raise ValueError('resource owned empty dir target missing') from exc
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError('resource owned empty dir target not a directory')
    if any(Path(path).iterdir()):
        raise ValueError('resource owned empty dir target not empty')


def _identity(path):
    info = Path(path).lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError('resource owned empty dir target not a directory')
    identity = {'path': canonical_absolute(path), 'device': info.st_dev, 'inode': info.st_ino}
    if identity['inode'] == 0:
        raise ValueError('resource owned empty dir inode unknown')
    return identity


def _chain(root, path):
    """从 allowlisted root（含）到叶父目录（含）的完整父链身份；严格同代。"""
    root_path = canonical_absolute(root)
    chain = []
    current = Path(path).parent
    while True:
        info = _identity(current)
        chain.append(info)
        if info['path'] == root_path:
            break
        parent = current.parent
        if parent == current:
            raise ValueError('resource owned empty dir parent chain broken')
        current = parent
    chain.reverse()
    return chain


def _duplicate(state, path):
    rows = state.get('data', {}).get('resource_reclaims', {}).get('rows', {})
    for row in rows.values():
        existing = (row.get('identity') or {}).get('path')
        if isinstance(existing, str) and canonical_absolute(existing) == path:
            raise ValueError('resource owned empty dir already registered')


def _capacity(state, p, owned):
    from .resource_observation import capacity
    capacity(state, p)
    rows = state['data']['resource_reclaims']['rows'].values()
    dirs = sum(row.get('kind') == KIND and row.get('state') != 'reclaimed' for row in rows)
    if dirs >= owned['max_dirs']:
        raise ValueError('resource owned empty dir dir capacity exceeded')
    # 叶已核为精确空闭集（零字节），故 bytes=0 恒 <= 已校验的 max_bytes。


def _in_window(value):
    now = datetime.datetime.now(datetime.timezone.utc)
    if not (_aware(value['not_before']) <= now < _aware(value['not_after'])):
        raise ValueError('resource owned empty dir outside authorized window')


def pending(row):
    return (row.get('kind') == 'owned_empty_dir' and bool(row.get('work_terminal'))
            and not row.get('accepted'))


def failed_cleanup_eligible(state, row):
    from .resource_evolution import guard_optional
    from .resource_process import qualified_physical_release

    process = row.get('process')
    if (not pending(row) or row.get('hold_reason') is not None
            or not isinstance(process, dict) or process.get('occupancy') != 'released_failed'):
        return False
    try:
        guard_optional(state, row['policy_digest'])
    except ValueError:
        return False
    return qualified_physical_release(row)


def next_action(state, row):
    from .dispatch_block import writer_verdict
    from .resource_exit import _review_or
    if state['paused']:
        return None, 'project_paused', []
    if writer_verdict(state) != 'unbound':
        return None, 'unknown_writer', []
    if row.get('hold_reason') is not None:
        return None, 'owner_hold', []
    if row['reason'].startswith('unclosed independent CHANGES'):
        return None, 'opinion_blocking', []
    status = row['state']
    if status == 'reclaimed':
        return _review_or(state, row, 'post', 'accept', 'owner')
    if status == 'ready':
        return _review_or(state, row, 'pre', 'archive', 'archive')
    if status == 'archived':
        action = 'apply' if 'cleanup_id' in row else 'prepare_remove'
        return _review_or(state, row, 'pre', action,
                          'native' if action == 'apply' else 'archive_adoption')
    if status == 'removing':
        return 'reconcile', 'original_native_result', []
    if status == 'held':
        from .resource_process import qualified_physical_release

        if qualified_physical_release(row):
            return 'release', 'participant_release', []
        return None, 'process_release_pending', []
    return None, 'resource_identity_pending', []


def proposal(state, row, controller, p, action, phase, roles):
    owned = p.get('owned_empty_dirs') or {}
    subject = {key: row[key] for key in ('resource_id', 'work_ref', 'object_digest', 'policy_digest', 'epoch')}
    subject.update(revision=state['revision'], phase=phase, action=action,
                   source_digest=canonical_digest(p['source_refs']),
                   authority_ref=owned.get('authority_ref'), missing_roles=roles)
    if action == 'release':
        subject['physical_release'] = canonical_digest(row.get('process'))
    proof = authorize(state, controller, 'resource_exit_next', subject, selected=p)
    if proof.get('dispatch_ref') is not None:
        raise ValueError('resource owned empty dir forbids stage dispatch')
    proposal = proof.get('proposal')
    if proposal is None:
        return None, None
    if (not isinstance(proposal, dict) or set(proposal) != {'action', 'payload'}
            or proposal['action'] != action or not isinstance(proposal['payload'], dict)):
        raise ValueError('resource owned empty dir proposal differs from next action')
    payload = proposal['payload']
    if action == 'review':
        receipt = json.loads(read_ref(payload.get('evidence')))
        if receipt.get('phase') != phase or receipt.get('role') not in subject['missing_roles']:
            raise ValueError('resource owned empty dir review differs from required slot')
    identity = {key: value for key, value in subject.items() if key != 'revision'}
    request = {'schema': 'resource-intent/1', 'action': action, 'resource_id': row['resource_id'],
               'idempotency_key': 'owned-empty-dir:' + canonical_digest({'subject': identity, 'payload': payload}),
               'payload': payload}
    return request, None
