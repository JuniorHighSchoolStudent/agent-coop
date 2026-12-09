"""Pure pipeline acceptance evaluation and successor gating."""
from agent_coop.authority_guard import ConfigError
from agent_coop import terminal_provenance as provenance
from agent_coop.lifecycle_axes import digest, text
from agent_coop.store import canonical_digest
from agent_coop.pipeline_acceptance_contracts import (
    AXIS, VERIFICATION_KEYS, VERIFICATION_SCHEMA,
    review_slots_by_work_ref, validate_observation, validate_policy,
    validate_policy_successor)

EVALUATION_SCHEMA = 'pipeline-acceptance-evaluation/1'
__all__ = ['evaluate', 'require_successor', 'select_current_adoption',
           'validate_observation', 'validate_policy']
AUTHOR_CATEGORIES = ('candidate_source', 'input_bundle')
REVIEW_CATEGORIES = ('candidate_source', 'input_bundle', 'delivery', 'verification')
_IDENTITY_FIELDS = ('work_ref', 'actor_id', 'session_id', 'attempt_id', 'execution_receipt_digest')
_MIRROR_FIELDS = ('stdout_sha256', 'reviewer_final_sha256')
_STOP_OPERATIONS = ('stop', 'reconcile')


def _formal_stop(state, binding):
    from agent_coop import project_execution_read as execution_read
    stop = _lc_row(state, binding.get('execution_receipt_digest'), _STOP_OPERATIONS)
    if stop is None:
        return None
    document, observation = stop
    claim, epoch = observation.get('claim_id'), observation.get('epoch')
    start = _lc_row(state, observation.get('start_record_digest'), ('start',))
    permit = _lc_row(state, observation.get('permit_record_digest'), ('permit',))
    try:
        native = provenance.validate_native_stop(execution_read.native_stop(
            state, observation.get('stop_observation_digest')).get('observation'))
        snapshot = provenance.validate_snapshot(observation.get('execution_snapshot'))
        provenance.validate_capture(observation.get('capture'))
    except (ValueError, ConfigError, AttributeError):
        return None
    if (document.get('work_ref') != binding.get('work_ref')
            or observation.get('attempt_id') != binding.get('attempt_id')
            or not _ok(text, claim) or type(epoch) is not int
            or start is None or permit is None
            or (start[1].get('claim_id'), start[1].get('epoch')) != (claim, epoch)
            or (permit[1].get('claim_id'), permit[1].get('epoch')) != (claim, epoch)
            or native.get('exit_code') != 0
            or snapshot['head_identity'] != binding.get('head_identity')
            or snapshot['input_digest'] != binding.get('input_digest')):
        return None
    return snapshot


from agent_coop.pipeline_acceptance_checks import (
    _ok, _digest_opt, _row_digest_ok, _read_proven, _categories_proven,
    _lifecycle_rows, _lc_row, _terminal_reason, _opinion_reason,
    _verification_v2_reason, _verification_reason, _managed_terminal,
    _review_mirrors, _review_binding, _opinions, _verifications)


def _accept_binds(observation, adoption, accept_document):
    base = adoption['document']['observation']
    return (observation.get('authority_ref') == base.get('authority_ref')
            and observation.get('authority') == base.get('authority')
            and observation.get('source_use_ref') == base.get('source_use_ref')
            and observation.get('grant_ref') == base.get('grant_ref')
            and accept_document.get('source') == adoption['document'].get('source'))


def _new_chain():
    return {'adoption': None, 'acceptance': None, 'last': None,
            'seen': False, 'accepted_seen': False, 'version': None}


def _advance_chain(chain, row, document, observation, row_policy):
    adoption, acceptance = chain['adoption'], chain['acceptance']
    version = chain['version']
    if version is None:
        version = row_policy
    elif row_policy != version:
        if (adoption is not None or acceptance is not None
                or chain['accepted_seen']):
            return 'lc_policy_mismatch'
        try:
            validate_policy_successor(version, row_policy)
        except (ConfigError, TypeError, ValueError):
            return 'lc_policy_mismatch'
        version = row_policy
        adoption = acceptance = None
        chain['seen'] = chain['accepted_seen'] = False
    previous = observation.get('previous_record_digest')
    last = chain['last']
    operation = observation.get('operation')
    if operation == 'adopt':
        if adoption is not None:
            return 'lc_adoption_conflict'
        if previous is None:
            if last is not None:
                return 'lc_chain_broken'
        elif last is None or previous != last['record_digest']:
            return 'lc_chain_broken'
        adoption, acceptance = row, None
        chain['seen'] = True
    elif operation == 'revoke':
        if adoption is None or previous != adoption['record_digest']:
            return 'lc_chain_broken'
        adoption = acceptance = None
    elif operation == 'accept':
        if adoption is None or previous != adoption['record_digest']:
            return 'lc_chain_broken'
        if not _accept_binds(observation, adoption, document):
            return 'lc_binding_mismatch'
        acceptance = row
        chain['accepted_seen'] = True
    else:
        return 'lc_operation_invalid'
    chain.update(adoption=adoption, acceptance=acceptance,
                 last=row, version=version)
    return None


def _adoption_chain(state, policy):
    rows = [row for row in _lifecycle_rows(state)
            if isinstance(row, dict) and isinstance(row.get('document'), dict)
            and row['document'].get('axis') == AXIS]
    rows.sort(key=lambda item: item.get('store_revision', -1))
    chains = {}
    for row in rows:
        if not _row_digest_ok(row):
            return None, 'lc_digest_invalid'
        document = row['document']
        observation = document.get('observation')
        if not isinstance(observation, dict):
            return None, 'lc_shape_invalid'
        row_policy = observation.get('policy')
        if not isinstance(row_policy, dict):
            return None, 'lc_policy_mismatch'
        try:
            row_policy = validate_policy(row_policy)
        except (ConfigError, TypeError, ValueError):
            return None, 'lc_policy_mismatch'
        project_id, policy_id = (row_policy.get('project_id'),
                                 row_policy.get('policy_id'))
        if not (project_id and policy_id
                and _ok(text, project_id) and _ok(text, policy_id)):
            return None, 'lc_policy_mismatch'
        operation = observation.get('operation')
        expected = (row_policy['author_work_ref'] if operation == 'accept'
                    else f'project:{project_id}:pipeline:{policy_id}')
        if document.get('work_ref') != expected:
            return None, 'lc_work_ref_invalid'
        chain = chains.setdefault((project_id, policy_id), _new_chain())
        code = _advance_chain(chain, row, document, observation, row_policy)
        if code is not None:
            return None, code
    chain = chains.get((policy.get('project_id'), policy.get('policy_id')))
    if chain is None:
        return {'seen': False, 'adoption': None, 'acceptance': None}, None
    version, adoption = chain['version'], chain['adoption']
    if version is not None and version != policy:
        try:
            validate_policy_successor(version, policy)
        except (ConfigError, TypeError, ValueError):
            return None, 'lc_policy_mismatch'
        if (adoption is not None or chain['acceptance'] is not None
                or chain['accepted_seen']):
            return None, 'lc_policy_mismatch'
        return {'seen': chain['seen'], 'adoption': None, 'acceptance': None}, None
    return {'seen': chain['seen'], 'adoption': adoption,
            'acceptance': chain['acceptance']}, None


def select_current_adoption(state, policy):
    """Return the current adoption and acceptance chain, failing closed."""
    policy = validate_policy(policy)
    chain, code = _adoption_chain(state, policy)
    if code is not None:
        return {'status': 'invalid', 'code': code,
                'adoption': None, 'acceptance': None}
    if chain['adoption'] is not None:
        return {'status': 'active', 'code': None,
                'adoption': chain['adoption'], 'acceptance': chain['acceptance']}
    return {'status': 'revoked' if chain['seen'] else 'none', 'code': None,
            'adoption': None, 'acceptance': None}


def _evaluation(status, missing, policy=None, accepted=None, goal=None):
    successor = (policy['successor_work_ref']
                 if policy is not None and status in ('eligible', 'accepted')
                 else None)
    return {
        'schema': EVALUATION_SCHEMA, 'status': status,
        'missing': list(missing), 'accepted_record_digest': accepted,
        'successor_work_ref': successor, 'goal_record_digest': goal}


def evaluate(state, policy, *, verification_evidence=None):
    """Derive acceptance from the supplied state and evidence values."""
    try:
        policy = validate_policy(policy)
    except (ConfigError, TypeError, ValueError):
        return _evaluation('unknown', ['policy_invalid'])
    data = state.get('data') if isinstance(state, dict) else None
    if not isinstance(data, dict):
        return _evaluation('unknown', ['state_invalid'])
    terminals = data.get('typed_terminals')
    if not isinstance(terminals, list):
        return _evaluation('unknown', ['terminal_state_invalid'])
    authors = []
    for row in terminals:
        if not _row_digest_ok(row):
            return _evaluation('unknown', ['terminal_digest_invalid'])
        document = row.get('document')
        if (isinstance(document, dict)
                and document.get('work_ref') == policy['author_work_ref']):
            authors.append((row, document))
    if not authors:
        return _evaluation('waiting', ['author_terminal_missing'])
    if len(authors) != 1:
        return _evaluation('unknown', ['author_terminal_ambiguous'])
    terminal, document = authors[0]
    reason = _terminal_reason(state, document, policy)
    if reason is not None:
        return _evaluation('unknown', [reason])
    subject = document['subject_sha256']
    failed, opinion_digests = _opinions(state, policy, subject, document, terminal)
    if failed is not None:
        return failed
    failed = _verifications(policy, verification_evidence, terminal, subject,
                            document['input_digest'])
    if failed is not None:
        return failed
    selection = select_current_adoption(state, policy)
    from agent_coop import goal_scope
    try:
        goal = goal_scope.latest_row(state, policy['goal_id'])
    except (ConfigError, ValueError, TypeError, KeyError) as error:
        return _evaluation('unknown', ['goal_lc_invalid:' + type(error).__name__])
    goal_digest = None if goal is None else goal['record_digest']
    if selection['status'] == 'invalid':
        return _evaluation('unknown', [selection['code']], policy, None, goal_digest)
    if selection['status'] == 'none':
        return _evaluation('waiting', ['adoption_missing'], policy, None, goal_digest)
    if selection['status'] == 'revoked':
        return _evaluation('stale', ['adoption_revoked'], policy, None, goal_digest)
    acceptance = selection['acceptance']
    if acceptance is None:
        return _evaluation('eligible', [], policy, None, goal_digest)
    observation = acceptance['document']['observation']
    if (observation.get('delivery_record_digest') != terminal['record_digest']
            or observation.get('opinion_record_digests') != opinion_digests
            or len(observation.get('verification_refs') or [])
            != len(policy['verification_checks'])):
        return _evaluation('unknown', ['accept_binding_mismatch'], policy, None,
                           goal_digest)
    return _evaluation('accepted', [], policy, acceptance['record_digest'], goal_digest)


def require_successor(state, step, policy, *, verification_evidence=None):
    """Allow the successor only for a valid accepted record."""
    policy = validate_policy(policy)
    if step != policy['successor_work_ref']:
        raise ValueError('successor_work_ref_mismatch')
    result = evaluate(state, policy, verification_evidence=verification_evidence)
    accepted = result.get('accepted_record_digest')
    if (result.get('status') != 'accepted' or not _ok(digest, accepted)
            or accepted == '0' * 64):
        raise ValueError('pipeline_acceptance_not_accepted')
    return {
        'decision': 'successor_eligible', 'status': 'accepted',
        'successor_work_ref': policy['successor_work_ref'],
        'accepted_record_digest': accepted,
        'goal_record_digest': result['goal_record_digest']}
