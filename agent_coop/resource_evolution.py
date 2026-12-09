"""同registry的资源策略版本/独立意见/接收；不改原config或locator。"""
import copy
import datetime
import json

from .resource_policy import policy, read_ref, validate_successor
from .store import canonical_digest

ACTIONS = frozenset(('policy_append', 'policy_review', 'policy_accept'))


def registry(state):
    return state['data']['resource_reclaims']


def counts(state):
    value = registry(state)
    return {'rows_total': len(value['rows']),
            'active_full': sum(not row['accepted'] for row in value['rows'].values()),
            'observations_total': len(value.get('observations', {}))}


def predecessor(state):
    return registry(state).get('active_policy_digest', canonical_digest(policy(state)))


def review_subject(state, candidate_digest):
    entry = registry(state).get('policy_revisions', {}).get(candidate_digest)
    if entry is None:
        raise ValueError('resource policy candidate missing')
    doc = entry['document']
    return {'kind': 'resource-policy-revision', 'candidate_digest': candidate_digest,
            'previous_policy_digest': doc['supersedes_digest'],
            'source_digest': canonical_digest(doc['policy']['source_refs']),
            'controller_binding': doc['policy']['controller_binding'],
            'scope_ref': doc['scope_ref'], 'inventory_digest': doc['inventory_digest'],
            'expected_counts': doc['expected_counts']}


def perform(store, state, request, callback, proof):
    from .resource_control import commit
    def extension(current, value):
        action = request['action']
        if action == 'policy_append':
            return _append(current, value, request['payload'])
        if action == 'policy_review':
            return _review(current, value, request['payload'])
        return _accept(current, value, request['payload'], proof)
    return commit(store, request, extension=extension)


def _append(state, value, payload):
    from .resource_observation import native_snapshot, scope_items, declared_scope
    keys = {'document_ref', 'previous_policy_digest', 'expected_counts', 'scope_ref'}
    if set(payload) != keys or payload['previous_policy_digest'] != predecessor(state):
        raise ValueError('resource policy predecessor CAS mismatch')
    doc = json.loads(read_ref(payload['document_ref']))
    fields = {'schema', 'revision', 'supersedes_digest', 'policy', 'scope_ref',
              'inventory_digest', 'expected_counts'}
    if not isinstance(doc, dict) or set(doc) != fields or doc['schema'] != 'resource-policy-evolution/1':
        raise ValueError('resource policy candidate fields invalid')
    p = validate_successor(state, doc['policy'])
    if (type(doc['revision']) is not int or doc['revision'] != p['revision']
            or doc['supersedes_digest'] != predecessor(state)
            or canonical_digest(doc['expected_counts']) != canonical_digest(counts(state))
            or canonical_digest(payload['expected_counts']) != canonical_digest(counts(state))
            or doc['scope_ref'] != payload['scope_ref']):
        raise ValueError('resource policy candidate counts/version mismatch')
    previous = value.get('policy_revisions', {}).get(predecessor(state))
    old_revision = previous['document']['revision'] if previous else policy(state)['revision']
    if doc['revision'] != old_revision + 1:
        raise ValueError('resource policy revision must succeed exact predecessor')
    if doc['inventory_digest'] != canonical_digest(native_snapshot(policy(state))):
        raise ValueError('resource policy inventory drift')
    scope = scope_items(doc['scope_ref'])
    cumulative = declared_scope(value)
    for rid, item in scope.items():
        if rid in cumulative and cumulative[rid] != item:
            raise ValueError('resource scope identity cannot alias accepted generation')
        cumulative[rid] = item
    for kind, limit in (('worktree', 'max_observed_worktrees'), ('branch', 'max_observed_heads')):
        if sum(item['kind'] == kind for item in cumulative.values()) > p[limit]:
            raise ValueError('resource policy declared scope exceeds finite limits')
    digest = canonical_digest(doc)
    entries = value.setdefault('policy_revisions', {})
    if digest in entries:
        raise ValueError('resource policy candidate already exists')
    entries[digest] = {'document': doc, 'document_ref': payload['document_ref'],
                       'reviews': {}, 'state': 'pending', 'ever_accepted': False}
    return {'decision': 'appended', 'candidate_digest': digest}


def _opinion(state, candidate, ref, *, historical=False):
    document = json.loads(read_ref(ref))
    required = {'schema', 'role', 'reviewer_id', 'author_id', 'verdict', 'subject',
                'original', 'valid_until'}
    if (not isinstance(document, dict) or not required <= set(document)
            or set(document) - required - {'supersedes', 'resolution_ref'}
            or document['schema'] != 'resource-policy-review-adapter/1'):
        raise ValueError('resource policy review fields invalid')
    base = policy(state)
    if (document['role'] not in base['review_roles']['pre']
            or not isinstance(document['reviewer_id'], str) or not document['reviewer_id']
            or document['author_id'] != base['author_id'] or document['reviewer_id'] == base['author_id']
            or document['verdict'] not in ('PASS', 'CHANGES')):
        raise ValueError('resource policy independent review identity/verdict invalid')
    if canonical_digest(document['subject']) != canonical_digest(review_subject(state, candidate)):
        raise ValueError('resource policy review stale subject')
    if not isinstance(document['valid_until'], str):
        raise ValueError('resource policy review expiry invalid')
    due = datetime.datetime.fromisoformat(document['valid_until'].replace('Z', '+00:00'))
    if due.tzinfo is None or (not historical and due <= datetime.datetime.now(datetime.timezone.utc)):
        raise ValueError('resource policy review expired')
    if not read_ref(document['original']):
        raise ValueError('resource policy review original missing')
    return document


def _review(state, value, payload):
    if set(payload) != {'candidate_digest', 'evidence_ref', 'dispatch_ref'}:
        raise ValueError('resource policy review request invalid')
    candidate = payload['candidate_digest']
    entry = value.get('policy_revisions', {}).get(candidate)
    if entry is None:
        raise ValueError('resource policy candidate missing')
    doc = _opinion(state, candidate, payload['evidence_ref'])
    dispatch = json.loads(read_ref(payload['dispatch_ref']))
    expected = {'schema': 'resource-policy-review-dispatch/1', 'candidate_digest': candidate,
                'evidence_ref': payload['evidence_ref'], 'role': doc['role'],
                'reviewer_id': doc['reviewer_id'], 'original_ref': doc['original']}
    if dispatch != expected:
        raise ValueError('resource policy dispatched original mismatch')
    _replace(state, candidate, entry, doc, payload['evidence_ref'])
    if doc['verdict'] == 'CHANGES':
        entry['state'] = 'blocked'
    return {'decision': 'opinion_recorded', 'verdict': doc['verdict']}


def _replace(state, candidate, entry, doc, ref):
    old_ref = entry['reviews'].get(doc['role'])
    if old_ref and old_ref != ref:
        old = _opinion(state, candidate, old_ref, historical=True)
        if old['verdict'] == 'CHANGES':
            if doc.get('supersedes') != old_ref or doc['reviewer_id'] != old['reviewer_id']:
                raise ValueError('resource policy unresolved opinion cannot overwrite')
            if doc['verdict'] == 'PASS':
                resolution = json.loads(read_ref(doc.get('resolution_ref')))
                if (not isinstance(resolution, dict) or set(resolution) !=
                        {'schema', 'supersedes', 'subject', 'reviewer_id', 'reason'}
                        or resolution['schema'] != 'resource-policy-review-resolution/1'
                        or resolution['supersedes'] != old_ref or resolution['subject'] != doc['subject']
                        or resolution['reviewer_id'] != old['reviewer_id']
                        or not isinstance(resolution['reason'], str) or not resolution['reason']
                        or len(resolution['reason']) > 512):
                    raise ValueError('resource policy original owner resolution required')
    entry['reviews'][doc['role']] = ref


def _accept(state, value, payload, proof):
    from .resource_observation import native_snapshot
    if set(payload) != {'candidate_digest', 'previous_policy_digest'}:
        raise ValueError('resource policy accept request invalid')
    candidate = payload['candidate_digest']
    entry = value.get('policy_revisions', {}).get(candidate)
    if entry is None or proof['actor_id'] == policy(state)['author_id']:
        raise ValueError('resource policy nonauthor reception required')
    doc = entry['document']
    if canonical_digest(json.loads(read_ref(entry['document_ref']))) != candidate:
        raise ValueError('resource policy original candidate changed')
    if (payload['previous_policy_digest'] != doc['supersedes_digest']
            or (not entry['ever_accepted'] and predecessor(state) != doc['supersedes_digest'])):
        raise ValueError('resource policy accept predecessor CAS mismatch')
    validate_successor(state, doc['policy'])
    for digest, previous in value['policy_revisions'].items():
        if (not entry['ever_accepted'] and digest != candidate
                and previous.get('ever_accepted') and previous['state'] != 'accepted'):
            raise ValueError('resource predecessor unresolved CHANGES; original owner resolution required')
    if not entry['ever_accepted'] and (counts(state) != doc['expected_counts']
            or canonical_digest(native_snapshot(policy(state))) != doc['inventory_digest']):
        raise ValueError('resource policy acceptance counts/inventory drift')
    actors = set()
    for role in policy(state)['review_roles']['pre']:
        ref = entry['reviews'].get(role)
        if not ref:
            raise ValueError('resource policy independent opinions missing')
        opinion = _opinion(state, candidate, ref)
        if opinion['verdict'] != 'PASS' or opinion['reviewer_id'] in actors:
            raise ValueError('resource policy unresolved CHANGES/nonindependent roles')
        actors.add(opinion['reviewer_id'])
    was_accepted = entry['ever_accepted']
    entry.update(state='accepted', ever_accepted=True, accepted_by=proof['actor_id'])
    if not was_accepted or predecessor(state) == candidate:
        value['active_policy_digest'] = candidate
    return {'decision': 'accepted', 'candidate_digest': candidate}


def blocked_policies(value):
    return [digest for digest, entry in value.get('policy_revisions', {}).items()
            if entry.get('ever_accepted') and entry['state'] != 'accepted']


def guard_optional(state, digest=None):
    value = registry(state)
    if blocked_policies(value):
        raise ValueError('resource policy unresolved CHANGES; optional growth/exit blocked')
    digest = value.get('active_policy_digest') if digest is None else digest
    if digest:
        entry = value.get('policy_revisions', {}).get(digest)
        if not entry or entry['state'] != 'accepted':
            raise ValueError('resource policy unresolved CHANGES; optional growth/exit blocked')


def safe_progress(before, after):
    """只识别同候选的准确反对/原owner关闭，不豁免append/观察增长。"""
    old = before.get('data', {}).get('resource_reclaims', {})
    new = after.get('data', {}).get('resource_reclaims', {})
    if not old.get('policy_revisions'):
        return False
    if not _review_context_unchanged(before, after, old, new):
        return False
    entries, recent = old['policy_revisions'], new.get('policy_revisions', {})
    if set(entries) != set(recent):
        return False
    changed = [key for key in entries if entries[key] != recent[key]]
    if len(changed) != 1:
        return False
    candidate = changed[0]
    previous, current = entries[candidate], recent[candidate]
    roles = set(previous['reviews']) | set(current['reviews'])
    different = [role for role in roles if previous['reviews'].get(role) != current['reviews'].get(role)]
    if not different:
        expected = copy.deepcopy(previous)
        if not previous.get('ever_accepted') or previous['state'] != 'blocked':
            return False
        expected.update(state='accepted', accepted_by=current.get('accepted_by'))
        return (expected == current and current['state'] == 'accepted'
                and isinstance(current.get('accepted_by'), str)
                and current['accepted_by'] != policy(before)['author_id'])
    if len(different) != 1:
        return False
    ref = current['reviews'].get(different[0])
    if not ref:
        return False
    doc = _opinion(before, candidate, ref)
    prior_ref = previous['reviews'].get(different[0])
    closing = prior_ref and _opinion(before, candidate, prior_ref, historical=True)['verdict'] == 'CHANGES'
    if doc['verdict'] != 'CHANGES' and not (closing and doc.get('resolution_ref')):
        return False
    expected = copy.deepcopy(previous)
    _replace(before, candidate, expected, doc, ref)
    if doc['verdict'] == 'CHANGES':
        expected['state'] = 'blocked'
    return expected == current


def _review_context_unchanged(before, after, old, new):
    from .resource_reclaim import _inventory
    for key in set(old) | set(new):
        if key not in ('policy_revisions', 'requests', 'inventory') and old.get(key) != new.get(key):
            return False
    old_data = {key: value for key, value in before.get('data', {}).items() if key != 'resource_reclaims'}
    new_data = {key: value for key, value in after.get('data', {}).items() if key != 'resource_reclaims'}
    if old_data != new_data:
        return False
    if old.get('inventory') != new.get('inventory'):
        return canonical_digest(new.get('inventory')) == canonical_digest(_inventory(before, old['rows']))
    return True
