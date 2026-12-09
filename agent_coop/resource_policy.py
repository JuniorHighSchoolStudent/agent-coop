"""本地资源策略/可信控制入口；不宣称全宿主排他或原生审核接入。"""
import hashlib
import json
import re
import datetime
import marshal
from pathlib import Path

from .paths import canonical_absolute
from .store import canonical_digest

FIELDS = frozenset(('schema policy_id revision common_git_dir allowed_parent archive_root '
                    'accepted_head protected_paths protected_refs max_worktrees max_registered '
                    'max_archive_bytes controller_id author_id source_refs review_roles '
                    'authority_ref controller_binding archive_requirements').split())
SUCCESSOR_FIELDS = frozenset(('allowed_parents nested_primary_paths max_observed_worktrees '
                              'max_observed_heads max_active').split())
_RENEWAL_KEYS = frozenset(('schema covers_policy_digest covered_source_digest successor_source_digest '
                           'successor_review_due_at qualification_ref').split())
_QUALIFICATION_KEYS = frozenset(('schema covers_policy_digest archive_authority_ref successor_review_due_at '
                                 'cold_original_refs root_adoption_ref objects').split())
_OBJECT_KEYS = frozenset(('resource_id object_digest manifest_ref').split())


def read_ref(ref):
    if not isinstance(ref, dict) or set(ref) != {'path', 'sha256'}:
        raise ValueError('resource evidence reference invalid')
    if (not isinstance(ref['path'], str) or not Path(ref['path']).is_absolute()
            or not isinstance(ref['sha256'], str) or not re.fullmatch('[0-9a-f]{64}', ref['sha256'])):
        raise ValueError('resource evidence absolute path/SHA256 required')
    path = canonical_absolute(ref['path'])
    data = Path(path).read_bytes()
    if hashlib.sha256(data).hexdigest() != ref['sha256']:
        raise ValueError('resource evidence digest drift')
    return data


def policy(state):
    config = state.get('config', {})
    if 'resource_reclaim_policy' not in config:
        return None
    value = config['resource_reclaim_policy']
    if not isinstance(value, dict) or set(value) != FIELDS:
        raise ValueError('resource policy fields invalid')
    if value['schema'] != 'resource-reclaim-policy/1' or type(value['revision']) is not int:
        raise ValueError('resource policy version invalid')
    for field in ('revision', 'max_worktrees', 'max_registered', 'max_archive_bytes'):
        if type(value[field]) is not int or value[field] < 1:
            raise ValueError('resource policy positive limits required')
    for field in ('common_git_dir', 'allowed_parent', 'archive_root'):
        if not isinstance(value[field], str) or not Path(value[field]).is_absolute():
            raise ValueError('resource policy absolute paths required')
        canonical_absolute(value[field])
    for field in ('policy_id', 'controller_id', 'author_id', 'accepted_head'):
        if not isinstance(value[field], str) or not value[field] or '\n' in value[field]:
            raise ValueError('resource policy identity invalid')
    for field in ('protected_paths', 'protected_refs'):
        if (not isinstance(value[field], list) or any(not isinstance(item, str) or not item
                for item in value[field]) or len(set(value[field])) != len(value[field])):
            raise ValueError('resource policy protection list invalid')
    for item in value['protected_paths']:
        if not Path(item).is_absolute():
            raise ValueError('resource protection absolute path required')
        canonical_absolute(item)
    if not isinstance(value['review_roles'], dict) or set(value['review_roles']) != {'pre', 'post'}:
        raise ValueError('resource review role mapping required')
    for phase in ('pre', 'post'):
        roles = value['review_roles'].get(phase)
        if (not isinstance(roles, list) or len(roles) != 2
                or any(not isinstance(role, str) or not role for role in roles)
                or len(set(roles)) != len(roles)):
            raise ValueError('resource independent review roles required')
    if not isinstance(value['source_refs'], list) or not value['source_refs']:
        raise ValueError('resource source pins required')
    for ref in value['source_refs']:
        read_ref(ref)
    _contract(value)
    saved = json.loads(json.dumps(config, sort_keys=True, separators=(',', ':'), ensure_ascii=False))
    if canonical_digest(saved) != state['config_digest']:
        raise ValueError('resource policy/config digest drift')
    return value


def _contract(p):
    from .stage_policy import _ref
    if not read_ref(p['authority_ref']):
        raise ValueError('resource original authority empty')
    if not isinstance(p['controller_binding'], dict) or set(p['controller_binding']) != {'path', 'sha256', 'code_sha256'}:
        raise ValueError('resource controller binding fields invalid')
    _ref(p['controller_binding'], handler=True)
    read_ref({key: p['controller_binding'][key] for key in ('path', 'sha256')})
    requirements = p['archive_requirements']
    fixed = {'storage_scope': 'local_only', 'original_retention_days': 0,
             'additional_copies_required': 0, 'hold': 'clear',
             'retain_condition': 'preserve_archive_and_retained_refs'}
    if (not isinstance(requirements, dict) or set(requirements) != set(fixed) | {'review_due_at'}
            or any(type(requirements[key]) is not type(value) or requirements[key] != value
                   for key, value in fixed.items())
            or not isinstance(requirements['review_due_at'], str)):
        raise ValueError('resource archive requirements unsupported/unknown')
    due = datetime.datetime.fromisoformat(requirements['review_due_at'].replace('Z', '+00:00'))
    if due.tzinfo is None:
        raise ValueError('resource archive review date timezone required')


def context(state, resource_id, action, payload):
    p = for_action(state, resource_id, action, payload)
    row = state.get('data', {}).get('resource_reclaims', {}).get('rows', {}).get(resource_id)
    return {'resource_id': resource_id, 'action': action, 'payload': payload,
            'row': row,
            'source_digest': canonical_digest(p['source_refs']),
            'policy_digest': canonical_digest(p)}


def authorize(state, callback, action, subject, *, selected=None):
    p = policy(state) if selected is None else selected
    if not callable(callback):
        raise ValueError('trusted resource controller required')
    binding = p['controller_binding']
    if controller_binding(callback) != binding:
        raise ValueError('resource trusted controller code/file binding drift')
    proof = callback(action, subject)
    if (not isinstance(proof, dict) or proof.get('controller_id') != p['controller_id']
            or proof.get('subject_digest') != canonical_digest(subject)
            or not isinstance(proof.get('actor_id'), str) or not proof['actor_id']):
        raise ValueError('resource controller binding unproven')
    return proof


def _aware(value, message):
    if not isinstance(value, str):
        raise ValueError(message)
    parsed = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError(message)
    return parsed


def _sha(value, message):
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value):
        raise ValueError(message)


def validate_renewal(value, source_digest):
    _validated_qualification(value, source_digest)
    return value


def _validated_qualification(value, source_digest):
    if (not isinstance(value, dict) or set(value) != _RENEWAL_KEYS
            or value['schema'] != 'resource-archive-review-renewal/1'):
        raise ValueError('resource archive review renewal fields invalid')
    for key in ('covers_policy_digest', 'covered_source_digest', 'successor_source_digest'):
        _sha(value[key], 'resource archive review renewal digest invalid')
    if value['successor_source_digest'] != source_digest:
        raise ValueError('resource archive review renewal source mismatch')
    _aware(value['successor_review_due_at'], 'resource archive review renewal expiry invalid')
    return _qualification(json.loads(read_ref(value['qualification_ref'])), value)


def _qualification(document, renewal):
    if (not isinstance(document, dict) or set(document) != _QUALIFICATION_KEYS
            or document['schema'] != 'resource-archive-review-qualification/1'
            or document['covers_policy_digest'] != renewal['covers_policy_digest']
            or document['successor_review_due_at'] != renewal['successor_review_due_at']):
        raise ValueError('resource archive review qualification mismatch')
    read_ref(document['archive_authority_ref'])
    read_ref(document['root_adoption_ref'])
    cold = document['cold_original_refs']
    if not isinstance(cold, list) or not cold:
        raise ValueError('resource archive review qualification cold refs invalid')
    seen = []
    for ref in cold:
        read_ref(ref)
        if ref['sha256'] in seen:
            raise ValueError('resource archive review qualification cold refs invalid')
        seen.append(ref['sha256'])
    _qualification_objects(document['objects'])
    return document


def _qualification_objects(objects):
    if not isinstance(objects, list) or not objects:
        raise ValueError('resource archive review qualification objects invalid')
    seen = []
    for item in objects:
        if (not isinstance(item, dict) or set(item) != _OBJECT_KEYS
                or not isinstance(item['resource_id'], str) or not item['resource_id']
                or item['resource_id'] in seen):
            raise ValueError('resource archive review qualification objects invalid')
        _sha(item['object_digest'], 'resource archive review qualification objects invalid')
        read_ref(item['manifest_ref'])
        seen.append(item['resource_id'])


def validate_successor(state, value):
    _validate_successor(state, value)
    return value


def _validate_successor(state, value):
    if not isinstance(value, dict):
        raise ValueError('resource successor policy fields invalid')
    extra = {'retirement'} if value.get('schema') in ('resource-reclaim-policy/3', 'resource-reclaim-policy/4') else set()
    if 'runtime_budget' in value:
        if value.get('schema') not in ('resource-reclaim-policy/3', 'resource-reclaim-policy/4'):
            raise ValueError('resource runtime budget requires explicit retirement policy')
        extra.add('runtime_budget')
    if 'archive_review_renewal' in value:
        extra.add('archive_review_renewal')
    if 'managed_exit' in value:
        if value.get('schema') != 'resource-reclaim-policy/4':
            raise ValueError('resource managed exit requires complete content identity')
        extra.add('managed_exit')
    if 'branch_exit' in value:
        if value.get('schema') != 'resource-reclaim-policy/4':
            raise ValueError('resource branch exit requires complete content identity')
        extra.add('branch_exit')
    if 'owned_empty_dirs' in value:
        if value.get('schema') != 'resource-reclaim-policy/4':
            raise ValueError('resource owned empty dir requires complete content identity')
        extra.add('owned_empty_dirs')
    if 'work_resources' in value:
        if value.get('schema') != 'resource-reclaim-policy/4':
            raise ValueError('resource work resources requires complete content identity')
        extra.add('work_resources')
    if (set(value) != FIELDS | SUCCESSOR_FIELDS | extra
            or value['schema'] not in ('resource-reclaim-policy/2', 'resource-reclaim-policy/3', 'resource-reclaim-policy/4')):
        raise ValueError('resource successor policy fields invalid')
    base = policy(state)
    for key in ('common_git_dir', 'archive_root', 'controller_id', 'author_id', 'review_roles'):
        if value[key] != base[key]:
            raise ValueError('resource successor cannot change project/authority identity')
    for key in ('max_observed_worktrees', 'max_observed_heads', 'max_active'):
        if type(value[key]) is not int or value[key] < 1:
            raise ValueError('resource successor limits invalid')
    for key in ('allowed_parents', 'nested_primary_paths'):
        if not isinstance(value[key], list) or any(not isinstance(p, str) or not Path(p).is_absolute()
                                                  for p in value[key]):
            raise ValueError('resource successor exact roots required')
        for path in value[key]:
            canonical_absolute(path)
    original = {key: value[key] for key in FIELDS}
    original['schema'] = 'resource-reclaim-policy/1'
    config = {'resource_reclaim_policy': original}
    policy({'config': config, 'config_digest': canonical_digest(config)})
    if 'retirement' in extra:
        from .resource_retirement import validate
        validate(value)
    if 'runtime_budget' in extra:
        from .resource_runtime_budget import validate as validate_budget
        validate_budget(state, value['runtime_budget'])
    if 'managed_exit' in extra:
        from .resource_exit import validate_options
        validate_options(value)
    if 'branch_exit' in extra:
        from .resource_branch_policy import validate_branch_exit
        validate_branch_exit(value)
    if 'owned_empty_dirs' in extra:
        from .resource_empty_dir import validate_owned_policy
        validate_owned_policy(value)
    if 'work_resources' in extra:
        _validate_work_resources(value)
    _owned_managed_owner_consistency(value)
    if 'archive_review_renewal' in extra:
        return _validated_qualification(value['archive_review_renewal'], canonical_digest(value['source_refs']))
    return None


def _validate_work_resources(value):
    """顶层 work_resources 闭集：仅受管 work_ref、唯一非空 id 表；不复制 owned 内同名。"""
    work = value.get('work_resources')
    managed = (value.get('managed_exit') or {}).get('work_refs')
    if not isinstance(work, dict) or not isinstance(managed, dict):
        raise ValueError('resource work resources require managed exit work scope')
    for key, ids in work.items():
        if (not isinstance(key, str) or not key or len(key) > 128 or key not in managed
                or not isinstance(ids, list)
                or any(not isinstance(item, str) or not item or len(item) > 128 for item in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError('resource work resources exact managed ids invalid')


def _owned_managed_owner_consistency(value):
    """owned_empty_dirs 与 managed_exit 交集 work_ref 的 owner 必须一致。"""
    owned = value.get('owned_empty_dirs')
    managed = value.get('managed_exit')
    if not isinstance(owned, dict) or not isinstance(managed, dict):
        return
    owned_refs, managed_refs = owned.get('work_refs'), managed.get('work_refs')
    if not isinstance(owned_refs, dict) or not isinstance(managed_refs, dict):
        return
    for work, owner in owned_refs.items():
        if work in managed_refs and managed_refs[work] != owner:
            raise ValueError('resource owned/managed exit work owner inconsistent')


def selected_policy(state, digest):
    entries = state.get('data', {}).get('resource_reclaims', {}).get('policy_revisions', {})
    if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
        raise ValueError('resource explicit policy digest required')
    entry = entries.get(digest)
    if not isinstance(entry, dict) or not entry.get('ever_accepted'):
        raise ValueError('resource policy pin unknown/unaccepted')
    return validate_successor(state, entry['document']['policy'])


def for_item(state, item=None):
    if isinstance(item, str):
        item = state.get('data', {}).get('resource_reclaims', {}).get('rows', {}).get(item)
    if isinstance(item, dict) and 'policy_digest' in item:
        return selected_policy(state, item['policy_digest'])
    return policy(state)


def for_action(state, resource_id, action, payload):
    value = state.get('data', {}).get('resource_reclaims', {})
    if action.startswith('policy_'):
        active = value.get('active_policy_digest')
        return selected_policy(state, active) if active else policy(state)
    if action in ('observe_batch', 'participant_adopt', 'promote', 'classify_batch'):
        digest = payload.get('policy_digest', value.get('active_policy_digest'))
        if digest != value.get('active_policy_digest'):
            raise ValueError('resource new scope must pin active accepted policy')
        return selected_policy(state, digest)
    if action in ('register', 'create', 'register_empty_dir') and value.get('policy_revisions'):
        digest = payload.get('policy_digest')
        if digest != value.get('active_policy_digest'):
            raise ValueError('resource new item explicit active policy pin required')
        return selected_policy(state, digest)
    if action in ('review', 'prepare_remove', 'apply', 'accept'):
        row = value.get('rows', {}).get(resource_id)
        if isinstance(row, dict):
            bundle = optional_renewal(state, row)
            if bundle is not None:
                return bundle['policy']
    return for_item(state, resource_id)


def _active_entry(state):
    value = state.get('data', {}).get('resource_reclaims', {})
    digest = value.get('active_policy_digest')
    entry = (value.get('policy_revisions') or {}).get(digest) if isinstance(digest, str) else None
    if not isinstance(entry, dict) or entry.get('state') != 'accepted' or not entry.get('ever_accepted'):
        return None
    document = entry.get('document', {}).get('policy')
    if not isinstance(document, dict) or 'archive_review_renewal' not in document:
        return None
    qualification = _validate_successor(state, document)
    return document, digest, qualification


def _row_pin(state, row):
    if isinstance(row, dict) and isinstance(row.get('policy_digest'), str):
        return row['policy_digest']
    return canonical_digest(for_item(state, row))


def active_renewal(state, row):
    found = _active_entry(state)
    if found is None:
        raise ValueError('resource archive review renewal required')
    return _renewal_for_row(state, row, found)


def _renewal_for_row(state, row, found):
    successor, digest, qualification = found
    renewal = successor['archive_review_renewal']
    pin = for_item(state, row)
    if (renewal['covers_policy_digest'] != _row_pin(state, row)
            or renewal['covered_source_digest'] != canonical_digest(pin['source_refs'])
            or renewal['successor_source_digest'] != canonical_digest(successor['source_refs'])):
        raise ValueError('resource archive review renewal source mismatch')
    if _aware(renewal['successor_review_due_at'], 'resource archive review renewal expiry invalid') <= datetime.datetime.now(datetime.timezone.utc):
        raise ValueError('resource archive review renewal expired')
    return {'policy': successor, 'policy_digest': digest, 'renewal': renewal,
            'renewal_digest': canonical_digest(renewal),
            'qualification_sha': renewal['qualification_ref']['sha256'],
            'manifest_sha': _covered_manifest(row, pin, qualification)}


def _covered_manifest(row, pin, qualification):
    if qualification.get('archive_authority_ref') != pin['authority_ref']:
        raise ValueError('resource archive review qualification authority mismatch')
    matches = [item for item in qualification.get('objects', [])
               if item.get('resource_id') == row.get('resource_id')]
    if len(matches) != 1:
        raise ValueError('resource archive review qualification object missing')
    item = matches[0]
    manifest_ref = (row.get('archive') or {}).get('manifest')
    if item.get('object_digest') != row.get('object_digest') or manifest_ref != item.get('manifest_ref'):
        raise ValueError('resource archive review qualification manifest mismatch')
    manifest = json.loads(read_ref(manifest_ref))
    bundle = manifest.get('bundle')
    if (manifest.get('resource_id') != row.get('resource_id')
            or manifest.get('object_digest') != row.get('object_digest')
            or manifest.get('requirements') != pin['archive_requirements']
            or manifest.get('authority_ref') != pin['authority_ref']
            or not isinstance(bundle, dict) or set(bundle) != {'path', 'sha256'}):
        raise ValueError('resource archive review qualification manifest mismatch')
    return manifest_ref['sha256']


def optional_renewal(state, row):
    if isinstance(row, dict) and row.get('kind') == 'branch':
        return None
    found = _active_entry(state)
    if found is None:
        return None
    renewal = found[0]['archive_review_renewal']
    if renewal['covers_policy_digest'] != _row_pin(state, row):
        return None
    if not any(item['resource_id'] == row.get('resource_id') for item in found[2]['objects']):
        return None
    return _renewal_for_row(state, row, found)


def renewal_window(state, row):
    pin = for_item(state, row)
    due = _aware(pin['archive_requirements']['review_due_at'], 'resource archive review date timezone required')
    if due > datetime.datetime.now(datetime.timezone.utc):
        return False
    try:
        active_renewal(state, row)
    except ValueError as exc:
        if str(exc) == 'resource archive review renewal required':
            raise ValueError('resource archive/delete review due; explicit policy successor required') from exc
        raise
    return True


def controller_binding(callback):
    """函数、bound method与callable实例共享准确文件/code绑定。"""
    target = callback if getattr(callback, '__code__', None) is not None else getattr(callback, '__call__', None)
    code = getattr(target, '__code__', None)
    if code is None:
        raise ValueError('resource Python controller code required')
    path = canonical_absolute(code.co_filename)
    return {'path': path, 'sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest(),
            # format0不依赖marshal引用/字符串intern标志；实际code值不变即稳定。
            'code_sha256': hashlib.sha256(marshal.dumps(code, 0)).hexdigest()}


def released(row, proof):
    if proof.get('scope_complete') is not True:
        return False
    participants = proof.get('participants')
    if not isinstance(participants, list):
        return False
    ids = [item.get('actor_id') for item in participants if isinstance(item, dict)]
    return (len(ids) == len(participants) and all(isinstance(item, str) and item for item in ids)
            and len(set(ids)) == len(ids)
            and set(ids) == set(row['participants'])
            and all(item.get('released') is True and item.get('cooperative') is True
                    for item in participants))
