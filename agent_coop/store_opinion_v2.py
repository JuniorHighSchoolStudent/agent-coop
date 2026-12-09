"""v2 意见的 terminal/receipt/permit 绑定、R policy 读取与字段装配。"""
import copy
import hashlib
from pathlib import Path

from agent_coop import adapters, store_opinion, terminal_provenance as prov
from agent_coop.runtime import SEAL_NAME, SEAL_SCHEMA
from agent_coop.store import canonical_digest
from agent_coop.store_terminal import COLLECTION as TERMINAL_COLLECTION

def terminal_documents(store):
    data = store.read().get('data')
    if not isinstance(data, dict):
        return None
    rows = data.get(TERMINAL_COLLECTION, [])
    if not isinstance(rows, list):
        return None
    documents = []
    for row in rows:
        document = row.get('document') if isinstance(row, dict) else None
        if not isinstance(document, dict):
            return None
        documents.append(document)
    return documents

def read_seal(store, relative):
    path = store_opinion._leaf(store, relative, SEAL_NAME)
    if path is None:
        return None, 'provenance_invalid'
    seal, code = prov.load_seal(path)
    if code is not None:
        return None, code
    if seal is None or seal.get('schema') not in (
            SEAL_SCHEMA, prov.SEAL_V2_SCHEMA):
        return None, 'seal_invalid'
    for key in ('attempt_id', 'session_id', 'actor_id', 'work_ref'):
        if not store_opinion._text(seal.get(key)):
            return None, 'seal_invalid'
    for key in ('stdout_sha256', 'seal_final_sha256'):
        if not store_opinion._digest(seal.get(key)):
            return None, 'seal_invalid'
    if 'subject_sha256' not in seal or not isinstance(seal.get('profile'), dict):
        return None, 'seal_invalid'
    return seal, None

def seat_document(store, seal):
    documents = terminal_documents(store)
    if documents is None:
        return None, 'terminal_binding_mismatch'
    receipts = {f"terminal:invoke:{seal['session_id']}:{seal['attempt_id']}"}
    receipt_digest = seal.get('execution_receipt_digest')
    if store_opinion._digest(receipt_digest):
        receipts.add(f"terminal:{receipt_digest}:{seal['attempt_id']}")
    matches = [doc for doc in documents if doc.get('receipt_id') in receipts]
    if not matches:
        return None, 'terminal_unbound'
    if len(matches) != 1:
        return None, 'terminal_binding_mismatch'
    document = matches[0]
    if store_opinion._digest(receipt_digest):
        bound = document.get('execution_receipt_digest') == receipt_digest
    else:
        bound = (document.get('process_receipt_id')
                 == f"invoke:{seal['session_id']}")
    if (not bound or document.get('attempt_id') != seal.get('attempt_id')
            or document.get('work_ref') != seal.get('work_ref')):
        return None, 'terminal_unbound'
    for key in ('actor_id', 'session_id', 'subject_sha256',
                'stdout_sha256', 'seal_final_sha256'):
        if document.get(key) != seal.get(key):
            return None, 'terminal_binding_mismatch'
    if document.get('observed_final_sha256') != document.get('seal_final_sha256'):
        return None, 'terminal_binding_mismatch'
    if (document.get('coverage_status') not in store_opinion._COVERAGE
            or not isinstance(document.get('required_read_proven'), bool)):
        return None, 'terminal_binding_mismatch'
    return document, None

def parse_stdout(data, seal, document):
    if hashlib.sha256(data).hexdigest() != document['stdout_sha256']:
        return None, 'stdout_digest_mismatch'
    parsed, observed, code = adapters.parse_final(
        seal['profile'], data, seal['session_id'], seal['seal_final_sha256'])
    if code is not None:
        return None, code
    if observed != document['observed_final_sha256']:
        return None, 'final_mismatch'
    return parsed, None

def read_stdout(store, relative, launch, seal, document):
    """v1 读日志目录 stdout.log；v2 读 capture 引用，均复核摘要后解析。"""
    if launch is None:
        path = store_opinion._leaf(store, relative, 'stdout.log')
        if path is None:
            return None, 'provenance_invalid'
        try:
            data = path.read_bytes()
        except OSError:
            return None, 'capture_missing'
    else:
        from agent_coop import resource_policy
        capture = launch['capture']
        try:
            data = resource_policy.read_ref(capture['stdout_ref'])
        except (OSError, ValueError, TypeError):
            return None, 'capture_missing'
        if hashlib.sha256(data).hexdigest() != capture['stdout_sha256']:
            return None, 'stdout_digest_mismatch'
    return parse_stdout(data, seal, document)

def bound_launch(store, request):
    """Reuse C4 provenance, then bind the caller path to that exact manifest."""
    from agent_coop import store_terminal
    launch, code = store_terminal._v2_launch(store, request)
    if code is not None:
        return None, code
    try:
        log_dir = adapters.canonical_path(launch['manifest']['log_dir'])
        stdout = launch['capture']['stdout_ref']
        if (adapters.canonical_path(request['log_dir']) != log_dir
                or adapters.canonical_path(stdout['path'])
                != adapters.canonical_path(Path(log_dir) / 'stdout.log')):
            return None, 'provenance_invalid'
    except (OSError, ValueError, TypeError, KeyError):
        return None, 'provenance_invalid'
    return launch, None

def policy_shape(pin):
    if (not isinstance(pin, dict) or set(pin) != store_opinion.POLICY_KEYS
            or pin.get('schema') != 'stage-review-policy-pin/1'):
        return None, 'review_policy_unbound'
    revision = pin.get('revision')
    if (not store_opinion._text(pin.get('policy_id'))
            or isinstance(revision, bool) or type(revision) is not int
            or revision <= 0):
        return None, 'review_policy_unbound'
    slots = pin.get('slots')
    if not isinstance(slots, list) or len(slots) < 4:
        return None, 'review_policy_unbound'
    kinds = []
    for slot in slots:
        if (not isinstance(slot, dict) or set(slot) != store_opinion.SLOT_KEYS
                or not all(store_opinion._text(slot.get(key))
                           for key in ('slot_id', 'kind', 'profile_role'))
                or slot.get('kind') not in store_opinion.KINDS):
            return None, 'review_policy_unbound'
        kinds.append(slot['kind'])
    if (kinds.count('author') != 1 or kinds.count('supervision') != 1
            or kinds.count('content') < 2):
        return None, 'review_policy_unbound'
    return {'id': pin['policy_id'], 'revision': revision,
            'digest': canonical_digest(pin), 'slots': slots}, None

def outcome(parsed, kind):
    result = parsed.get('result')
    if not isinstance(result, dict):
        return None, None, 'outcome_unbound'
    if set(result) & store_opinion.CLOSE_KEYS:
        return None, None, 'close_authority_unbound'
    value = result.get('outcome')
    if not isinstance(value, str) or value not in store_opinion.OUTCOMES:
        return None, None, 'outcome_unbound'
    supervision = result.get('supervision_kind')
    if kind == 'content':
        if 'supervision_kind' in result:
            return None, None, 'seat_kind_mismatch'
    elif not isinstance(supervision, str) or (
            supervision not in store_opinion.SUPERVISION_KINDS):
        return None, None, 'supervision_kind_unbound'
    return value, supervision, None

def policy_v2(store, document):
    """v2：从 review 的 receipt→permit→registration 读准确 R policy 并核来源。"""
    from agent_coop import project_execution
    from agent_coop import project_execution_read as reader
    from agent_coop.pipeline_acceptance_contracts import review_slots_by_work_ref
    digest = document.get('execution_receipt_digest')
    if not store_opinion._digest(digest):
        return None, 'review_policy_unbound'
    try:
        receipt = project_execution.read_execution_receipt(store, digest)
        observation = receipt['document']['observation']
        permit = observation['permit_record_digest']
        rpolicy = project_execution.read_pipeline_policy(store, permit)
        permit_doc = project_execution.read_permit(store, permit)
        role = (permit_doc.get('work_spec') or {}).get('role_instance_id')
        seat = review_slots_by_work_ref(rpolicy).get(document.get('work_ref'))
        origin = project_execution.review_origin(store, permit)
        author = origin['terminal']['document']
        author_obs = origin['execution_receipt']['document']['observation']
        author_policy = project_execution.read_pipeline_policy(
            store, author_obs['permit_record_digest'])
        source = prov.validate_snapshot(author_obs['execution_snapshot'])
        own = prov.validate_snapshot(observation.get('execution_snapshot'))
        common = prov.candidate_refs(source)
        claim = reader.claim(store.read(), observation.get('claim_id'))
    except Exception:
        return None, 'review_policy_unbound'
    pin = rpolicy.get('review_policy') if isinstance(rpolicy, dict) else None
    policy, code = policy_shape(pin)
    if code is not None:
        return None, code
    if (seat is None or seat.get('kind') == 'author'
            or seat.get('profile_role') != role):
        return None, 'seat_role_unbound'
    policy['seat'], policy['author_ref'] = seat, rpolicy.get('author_work_ref')
    author_digest = origin['terminal'].get('record_digest')
    if (not store_opinion._digest(author_digest)
            or not store_opinion._text(rpolicy.get('project_id'))
            or not store_opinion._text(rpolicy.get('policy_id'))
            or not isinstance(rpolicy.get('review_policy'), dict)):
        return None, 'review_policy_unbound'
    policy['episode_key'] = (
        author_digest, (rpolicy.get('project_id'), rpolicy.get('policy_id')),
        canonical_digest(rpolicy.get('review_policy')))
    if (not isinstance(author_policy.get('review_policy'), dict)
            or canonical_digest(author_policy['review_policy']) != policy['digest']):
        return None, 'review_policy_mismatch'
    if not prov.same_refs(own['source_refs'], common):
        return None, 'review_source_mismatch'
    if (document.get('subject_sha256') != author.get('subject_sha256')
            or document.get('head_identity') != author.get('head_identity')
            or document.get('input_digest') != author.get('input_digest')):
        return None, 'review_origin_mismatch'
    if (document.get('actor_id') == author.get('actor_id')
            or document.get('session_id') == author.get('session_id')):
        return None, 'review_actor_dependent'
    if (observation.get('attempt_id') != document.get('attempt_id')
            or claim.get('epoch') != observation.get('epoch')
            or claim.get('work_ref') != document.get('work_ref')):
        return None, 'ownreceipt_unbound'
    return policy, None

def _row_episode_key(store, state, row):
    """唯一受管 terminal 镜像→原许可/作者来源；未知旧证据不得退出冲突域。"""
    from agent_coop import pipeline_acceptance
    try:
        terminal, code = pipeline_acceptance._managed_terminal(state, row)
        if code is not None:
            return None, code
        record, document = terminal
        if (document.get('authority_scope') != 'pipeline_execution'
                or not pipeline_acceptance._review_mirrors(row, record, document)
                or any(row.get(key) != document.get(key) for key in
                       ('subject_sha256', 'input_digest', 'head_identity'))):
            return None, 'opinion_terminal_binding_mismatch'
        policy, code = store_opinion._policy_v2(store, document)
        if code is not None:
            return None, code
        if (row.get('review_policy_id') != policy['id']
                or row.get('review_policy_revision') != policy['revision']
                or row.get('review_policy_digest') != policy['digest']
                or row.get('opinion_kind') != policy['seat']['kind']):
            return None, 'review_policy_mismatch'
    except Exception:
        return None, 'review_policy_unbound'
    return policy['episode_key'], None

def seat_conflict(store, rows, identity, current_episode_key, state=None):
    for row in rows:
        if not isinstance(row, dict):
            return 'seat_identity_rejected'
        prior = row.get('opinion_kind')
        if prior != 'content' and not (
                prior == 'supervision' and identity['kind'] == 'content'):
            continue
        if (current_episode_key is not None
                and row.get('schema') == store_opinion.ENVELOPE_SCHEMA_V2):
            prior_key, code = _row_episode_key(store, state, row)
            if code is not None:
                return code
            if prior_key != current_episode_key:
                continue
        if (row.get('actor_id') == identity['actor_id']
                or row.get('session_id') == identity['session_id']):
            return 'seat_identity_rejected'
    return None

def fields(seal, document, parsed, policy, subject, outcome, kind, supervision):
    result = {
        'work_ref': seal['work_ref'], 'opinion_kind': kind,
        'outcome': outcome, 'subject_sha256': subject,
        'reviewer_final_sha256': document['observed_final_sha256'],
        'actor_id': seal['actor_id'], 'session_id': seal['session_id'],
        'attempt_id': seal['attempt_id'],
        'actual_model': parsed.get('actual_model'),
        'coverage_status': document['coverage_status'],
        'required_read_proven': document['required_read_proven'],
        'stdout_sha256': document['stdout_sha256'],
        'required_reads': copy.deepcopy(document.get('required_reads')),
        'observed_tool_results': copy.deepcopy(
            document.get('observed_tool_results')),
        'review_policy_id': policy['id'],
        'review_policy_revision': policy['revision'],
        'review_policy_digest': policy['digest']}
    if 'profile' in document:
        result['profile'] = copy.deepcopy(document['profile'])
    proofs = document.get('derived_read_proofs')
    if 'derived_read_proofs' in document:
        result['derived_read_proofs'] = copy.deepcopy(proofs)
        if proofs and 'read_evidence_package_ref' in document:
            result['read_evidence_package_ref'] = copy.deepcopy(
                document['read_evidence_package_ref'])
    if kind == 'supervision':
        result.update(supervision_kind=supervision, lifecycle='open')
    receipt_digest = document.get('execution_receipt_digest')
    if store_opinion._digest(receipt_digest):
        result.update(execution_receipt_digest=receipt_digest,
                      input_digest=document.get('input_digest'),
                      head_identity=copy.deepcopy(document.get('head_identity')))
    return result
