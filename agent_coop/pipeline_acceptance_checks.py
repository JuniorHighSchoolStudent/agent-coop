"""Evidence checks used by pipeline acceptance."""
from agent_coop import pipeline_acceptance as owner_module
from agent_coop import terminal_provenance as provenance
from agent_coop.authority_guard import ConfigError
from agent_coop.lifecycle_axes import digest, text
from agent_coop.store import canonical_digest
from agent_coop.pipeline_acceptance_contracts import (
    VERIFICATION_KEYS, VERIFICATION_SCHEMA, review_slots_by_work_ref)


def _ok(checker, value):
    try:
        checker(value)
        return True
    except (ConfigError, TypeError, ValueError):
        return False


def _digest_opt(value):
    return value if _ok(digest, value) and value != '0' * 64 else None


def _row_digest_ok(row):
    if not isinstance(row, dict):
        return False
    body = {key: value for key, value in row.items() if key != 'record_digest'}
    return row.get('record_digest') == canonical_digest(body)


def _read_proven(reads, observations, proofs=None, binding=None):
    from agent_coop import adapters
    try:
        return adapters.required_reads_proven(reads, observations, proofs, binding=binding)
    except (ConfigError, OSError, TypeError, ValueError):
        return False


def _categories_proven(document, categories):
    reads = document.get('required_reads')
    if not isinstance(reads, list) or not reads:
        return False
    observations = document.get('observed_tool_results')
    proofs = document.get('derived_read_proofs')
    for category in categories:
        group = [item for item in reads
                 if isinstance(item, dict) and item.get('category') == category]
        if not group or not _read_proven(group, observations, proofs, document):
            return False
    return True


def _lifecycle_rows(state):
    data = state.get('data') if isinstance(state, dict) else None
    rows = data.get('lifecycle_receipts') if isinstance(data, dict) else None
    return rows if isinstance(rows, list) else []


def _lc_row(state, digest_value, operations):
    if not _ok(digest, digest_value) or digest_value == '0' * 64:
        return None
    for row in _lifecycle_rows(state):
        document = row.get('document') if isinstance(row, dict) else None
        if (isinstance(document, dict) and _row_digest_ok(row)
                and row.get('record_digest') == digest_value
                and document.get('axis') == 'project_execution'
                and (document.get('observation') or {}).get('operation') in operations):
            return document, document.get('observation')
    return None


def _terminal_reason(state, document, policy):
    head = document.get('head_identity')
    if not head or not isinstance(head, (dict, list, str)):
        return 'head_unsupported'
    subject = document.get('subject_sha256')
    if not _ok(digest, subject) or subject == '0' * 64:
        return 'subject_unbound'
    input_digest = document.get('input_digest')
    if (not _ok(digest, input_digest) or input_digest == '0' * 64
            or document.get('observed_input_digest') != input_digest):
        return 'input_unproven'
    if (document.get('coverage_status') not in ('supported', 'unsupported', 'unknown')
            or document.get('required_read_proven') is not True):
        return 'required_read_unproven'
    if not _categories_proven(document, owner_module.AUTHOR_CATEGORIES):
        return 'required_read_category_unproven'
    if (document.get('scope') or document.get('authority_scope')) != 'pipeline_execution':
        return 'process_receipt_unproven'
    if owner_module._formal_stop(state, document) is None:
        return 'process_receipt_unproven'
    return None


def _opinion_reason(opinion, subject, kind, policy, review_digest,
                    author_actor, author_session, seen_actor, seen_session,
                    input_digest=None, head_identity=None):
    if opinion.get('subject_sha256') != subject:
        return 'waiting', 'opinion_subject_mismatch'
    if (_digest_opt(opinion.get('input_digest')) is not None
            and opinion.get('input_digest') != input_digest):
        return 'rejected', 'opinion_input_mismatch'
    if (opinion.get('head_identity') is not None
            and opinion.get('head_identity') != head_identity):
        return 'rejected', 'opinion_head_mismatch'
    pin = policy['review_policy']
    if (opinion.get('review_policy_digest') != review_digest
            or opinion.get('review_policy_id') != pin['policy_id']
            or opinion.get('review_policy_revision') != pin['revision']):
        return 'unknown', 'opinion_policy_mismatch'
    if opinion.get('opinion_kind') != kind:
        return 'rejected', 'opinion_kind_mismatch'
    actor, session = opinion.get('actor_id'), opinion.get('session_id')
    if not _ok(text, actor) or not _ok(text, session):
        return 'unknown', 'opinion_identity_unproven'
    if actor == author_actor or session == author_session:
        return 'rejected', 'author_cannot_review'
    if actor in seen_actor or session in seen_session:
        return 'rejected', 'seat_identity_reused'
    outcome = opinion.get('outcome')
    if outcome == 'CHANGES_REQUESTED':
        return 'rejected', 'changes_requested'
    if outcome != 'PASS':
        return 'unknown', 'opinion_outcome_unbound'
    if kind == 'supervision' and opinion.get('supervision_kind') in ('blocking', 'escalation'):
        return 'rejected', 'supervision_blocking'
    if (opinion.get('coverage_status') not in ('supported', 'unsupported', 'unknown')
            or opinion.get('required_read_proven') is not True
            or not _read_proven(opinion.get('required_reads'),
                                opinion.get('observed_tool_results'),
                                opinion.get('derived_read_proofs'), opinion)):
        return 'unknown', 'opinion_read_unproven'
    return None, None


def _verification_v2_reason(result, check, terminal, subject, input_digest):
    if set(result) != provenance.VERIFICATION_V2_KEYS:
        return 'verification_shape_invalid'
    if (result['check_id'] != check['check_id']
            or result['command_digest'] != check['command_digest']
            or result['producer_binding'] != check['producer_binding']):
        return 'verification_policy_mismatch'
    if (result['delivery_record_digest'] != terminal.get('record_digest')
            or result['subject_sha256'] != subject
            or result['input_digest'] != input_digest):
        return 'verification_binding_mismatch'
    if not isinstance(result['source_refs'], list) or not result['source_refs']:
        return 'verification_source_missing'
    if not isinstance(result['artifact_refs'], list):
        return 'verification_shape_invalid'
    if not isinstance(result['capture_result_refs'], list) or not result['capture_result_refs']:
        return 'verification_artifact_missing'
    if (not _ok(digest, result['process_receipt_digest'])
            or not _ok(digest, result['authorization_record_digest'])):
        return 'verification_process_missing'
    code = result['exit_code']
    if type(code) is not int or code != 0:
        return 'verification_exit_failed'
    return None


def _verification_reason(result, check, terminal, subject, input_digest):
    if isinstance(result, dict) and result.get('schema') == provenance.VERIFICATION_V2_SCHEMA:
        return _verification_v2_reason(result, check, terminal, subject, input_digest)
    if (not isinstance(result, dict) or set(result) != VERIFICATION_KEYS
            or result.get('schema') != VERIFICATION_SCHEMA):
        return 'verification_shape_invalid'
    if (result['check_id'] != check['check_id']
            or result['command_digest'] != check['command_digest']
            or result['producer_binding'] != check['producer_binding']):
        return 'verification_policy_mismatch'
    if (result['delivery_record_digest'] != terminal.get('record_digest')
            or result['subject_sha256'] != subject
            or result['input_digest'] != input_digest):
        return 'verification_binding_mismatch'
    if not isinstance(result['source_refs'], list) or not result['source_refs']:
        return 'verification_source_missing'
    if not isinstance(result['artifact_refs'], list) or not result['artifact_refs']:
        return 'verification_artifact_missing'
    if not _ok(digest, result['process_receipt_digest']):
        return 'verification_process_missing'
    code = result['exit_code']
    if type(code) is not int or code != 0:
        return 'verification_exit_failed'
    return None


def _managed_terminal(state, opinion):
    rows = (state.get('data') or {}).get('typed_terminals')
    if not isinstance(rows, list):
        return None, 'terminal_state_invalid'
    identity = {field: opinion.get(field) for field in owner_module._IDENTITY_FIELDS}
    if not all(_ok(text, value) for value in identity.values()):
        return None, 'opinion_identity_unproven'
    found = []
    for row in rows:
        if not _row_digest_ok(row):
            return None, 'terminal_digest_invalid'
        document = row.get('document')
        if isinstance(document, dict) and all(
                document.get(field) == identity[field] for field in owner_module._IDENTITY_FIELDS):
            found.append((row, document))
    if len(found) != 1:
        return None, ('opinion_terminal_missing' if not found else 'opinion_terminal_ambiguous')
    return found[0], None


def _review_mirrors(opinion, terminal, document):
    if terminal.get('schema') == 'typed-terminal-store-record/1':
        return all(opinion.get(field) == document.get(field) for field in owner_module._MIRROR_FIELDS)
    if terminal.get('schema') != 'typed-terminal-store-record/2':
        return False
    final = opinion.get('reviewer_final_sha256')
    stdout = opinion.get('stdout_sha256')
    return (provenance.is_digest(final) and provenance.is_digest(stdout)
            and final == document.get('observed_final_sha256')
            and final == document.get('seal_final_sha256')
            and stdout == document.get('stdout_sha256'))


def _review_binding(state, opinion, author_row, author_candidates):
    terminal, code = _managed_terminal(state, opinion)
    if code is not None:
        return 'unknown', code
    row, document = terminal
    if row.get('record_digest') == author_row.get('record_digest'):
        return 'rejected', 'opinion_terminal_is_author'
    if document.get('work_ref') != opinion.get('work_ref'):
        return 'rejected', 'opinion_terminal_work_mismatch'
    if document.get('authority_scope') != 'pipeline_execution':
        return 'unknown', 'opinion_terminal_scope'
    author_document = author_row.get('document') or {}
    for field in ('subject_sha256', 'input_digest', 'head_identity'):
        if (opinion.get(field) != author_document.get(field)
                or document.get(field) != author_document.get(field)):
            return 'rejected', 'opinion_terminal_binding_mismatch'
    if not _review_mirrors(opinion, row, document):
        return 'rejected', 'opinion_terminal_mirror_mismatch'
    for field in ('actor_id', 'session_id', 'attempt_id'):
        if opinion.get(field) != document.get(field):
            return 'rejected', 'opinion_terminal_mirror_mismatch'
    if not _categories_proven(document, owner_module.REVIEW_CATEGORIES):
        return 'unknown', 'opinion_terminal_category_unproven'
    if author_candidates is None:
        return 'unknown', 'author_candidate_missing'
    snapshot = owner_module._formal_stop(state, opinion)
    if snapshot is None:
        return 'unknown', 'opinion_stop_unproven'
    try:
        if not provenance.same_refs(snapshot['source_refs'], author_candidates):
            return 'rejected', 'opinion_candidate_mismatch'
    except ValueError:
        return 'rejected', 'opinion_candidate_conflict'
    return None, None


def _opinions(state, policy, subject, document, terminal):
    opinions = state['data'].get('typed_opinions')
    if not isinstance(opinions, list):
        return owner_module._evaluation('unknown', ['opinion_state_invalid']), None
    slots = review_slots_by_work_ref(policy)
    review_digest = canonical_digest(policy['review_policy'])
    author_candidates = None
    author_snapshot = owner_module._formal_stop(state, document)
    if author_snapshot is not None:
        try:
            author_candidates = provenance.candidate_refs(author_snapshot)
        except (ValueError, ConfigError):
            author_candidates = None
    seen_actor, seen_session = set(), set()
    digests = []
    for work_ref in policy['review_work_refs']:
        matches = [row for row in opinions
                   if _row_digest_ok(row) and row.get('work_ref') == work_ref]
        if any(not _row_digest_ok(row) for row in opinions):
            return owner_module._evaluation('unknown', ['opinion_digest_invalid']), None
        if not matches:
            return owner_module._evaluation('waiting', [f'opinion_missing:{work_ref}']), None
        if len(matches) != 1:
            return owner_module._evaluation('unknown', [f'opinion_ambiguous:{work_ref}']), None
        opinion = matches[0]
        status, code = _review_binding(state, opinion, terminal, author_candidates)
        if code is None:
            status, code = _opinion_reason(
                opinion, subject, slots[work_ref]['kind'], policy, review_digest,
                document.get('actor_id'), document.get('session_id'), seen_actor, seen_session,
                input_digest=document.get('input_digest'), head_identity=document.get('head_identity'))
        if code is not None:
            return owner_module._evaluation(status, [code]), None
        seen_actor.add(opinion['actor_id'])
        seen_session.add(opinion['session_id'])
        digests.append(opinion['record_digest'])
    return None, digests


def _verifications(policy, evidence, terminal, subject, input_digest):
    if evidence is None:
        return owner_module._evaluation('unknown', ['verification_unproven'])
    if isinstance(evidence, dict):
        items = list(evidence.values())
    elif isinstance(evidence, (list, tuple)):
        items = list(evidence)
    else:
        return owner_module._evaluation('unknown', ['verification_evidence_invalid'])
    for check in policy['verification_checks']:
        matches = [item for item in items
                   if isinstance(item, dict) and item.get('check_id') == check['check_id']]
        if len(matches) != 1:
            return owner_module._evaluation('unknown', [f"verification_missing:{check['check_id']}"])
        reason = _verification_reason(matches[0], check, terminal, subject, input_digest)
        if reason is not None:
            return owner_module._evaluation('unknown', [reason])
    return None
