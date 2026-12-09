"""R 生命周期状态核：policy 快照、proof 形状、受信 verification 与 G 双门读数。

边界：只从已提交 R 行读 policy 与 observation；不改旧轴语义，缺证据或坏行一律
失败关闭。public 入口（受权/后继门/readback）在
``pipeline_acceptance_lifecycle``，并由该模块重导出本文全部符号。
"""
from agent_coop.authority_guard import ConfigError
from agent_coop.pipeline_acceptance import select_current_adoption
from agent_coop.pipeline_acceptance_contracts import AXIS
from agent_coop.store import canonical_digest

PROOF_KEYS = frozenset({
    'subject_digest', 'controller_id', 'actor_id', 'scope_complete',
    'issuer_authority_ref', 'origin_authority_ref', 'source_use_ref',
    'grant_ref'})
_BLOCKING = ('invalid', 'revoked')
_HOLD = 'pipeline_verification_producer_unavailable'


def _rows(state):
    data = state.get('data') if isinstance(state, dict) else None
    rows = data.get('lifecycle_receipts') if isinstance(data, dict) else None
    return rows if isinstance(rows, list) else []


def _policies(state):
    """从已提交 R 行取每 policy 一份快照；坏 observation 记 corrupt。"""
    policies, seen, corrupt = [], set(), False
    for row in _rows(state):
        document = row.get('document') if isinstance(row, dict) else None
        if not isinstance(document, dict) or document.get('axis') != AXIS:
            continue
        observation = document.get('observation')
        policy = observation.get('policy') if isinstance(observation, dict) else None
        if not isinstance(policy, dict) or not isinstance(policy.get('policy_digest'), str):
            corrupt = True
            continue
        key = policy['policy_digest']
        if key in seen:
            continue
        seen.add(key)
        policies.append(policy)
    return policies, corrupt


def _head_policy(state):
    """取最新 AXIS 行的 policy 作为当前候选；最近行无合法 policy 返回 None。"""
    rows = [row for row in _rows(state)
            if isinstance(row, dict) and isinstance(row.get('document'), dict)
            and row['document'].get('axis') == AXIS]
    if not rows:
        return None
    last = max(rows, key=lambda row: row.get('store_revision', -1))
    observation = last['document'].get('observation')
    policy = observation.get('policy') if isinstance(observation, dict) else None
    return policy if isinstance(policy, dict) else None


def _managed_policy(state, step):
    """返回曾管理该 B step 的最新 policy；坏 R 行失败关闭，不回落 legacy。"""
    target = 'step:' + step
    policies, corrupt = _policies(state)
    managed = [p for p in policies if p.get('successor_work_ref') == target]
    if not managed:
        if corrupt:
            raise ValueError('pipeline_acceptance_policy_corrupt; begin withheld')
        return None
    return managed[-1]


def _subject(state, store, document, request_digest, goal_digest):
    from agent_coop.paths import canonical_absolute
    observation = document['observation']
    policy, authority = observation['policy'], observation['authority']
    return {
        'axis': AXIS, 'root': canonical_absolute(store.root),
        'project_id': policy['project_id'], 'binding_digest': policy['binding_digest'],
        'policy_digest': policy['policy_digest'],
        'operation': observation['operation'], 'revision': state['revision'],
        'config_digest': state['config_digest'], 'request_digest': request_digest,
        'origin_authority_ref': authority['origin_authority_ref'],
        'authority_ref': observation['authority_ref'],
        'source_use_ref': observation['source_use_ref'],
        'grant_ref': observation['grant_ref'],
        'authority_record_digest': observation['previous_record_digest'],
        'goal_record_digest': goal_digest}


def _verify_proof(proof, subject, authority):
    if not isinstance(proof, dict) or set(proof) != PROOF_KEYS:
        raise ValueError('pipeline_acceptance_proof_shape_invalid')
    if proof['subject_digest'] != canonical_digest(subject):
        raise ValueError('pipeline_acceptance_proof_subject_mismatch')
    if proof['controller_id'] != authority['controller_id']:
        raise ValueError('pipeline_acceptance_proof_controller_mismatch')
    if proof['actor_id'] != authority['receiver_id']:
        raise ValueError('pipeline_acceptance_proof_actor_mismatch')
    if proof['scope_complete'] is not True:
        raise ValueError('pipeline_acceptance_proof_incomplete')


def _guard_operation(state, policy, operation):
    """前置：adopt 仅无 active；accept 需 active 且同候选唯一；revoke 需 active。"""
    selection = select_current_adoption(state, policy)
    status = selection['status']
    if status == 'invalid':
        raise ValueError('pipeline_acceptance_chain_invalid')
    if operation == 'adopt' and status == 'active':
        raise ValueError('pipeline_acceptance_adoption_already_active')
    if operation in ('accept', 'revoke') and status != 'active':
        raise ValueError('pipeline_acceptance_adoption_not_active')
    if operation == 'accept' and selection['acceptance'] is not None:
        raise ValueError('pipeline_acceptance_duplicate_accept')


def _adopt_goal_digest(state, observation):
    from agent_coop import goal_scope
    context = observation.get('goal_context')
    if not isinstance(context, dict):
        raise ValueError('pipeline_acceptance_goal_context_missing')
    row = goal_scope.latest_row(state, context['goal_id'])
    return None if row is None else row['record_digest']


def _require_action(store, state, context):
    from agent_coop import goal_authorization
    result = goal_authorization.require_action(store, state, context)
    if result.get('decision') != 'scope_eligible':
        raise ValueError('pipeline_acceptance_goal_not_eligible')
    return result['goal_record_digest']


def _accept_goal_digest(store, state, observation):
    """同一 loaded state 内先 accept 再 advance，两 G 门都必须有效且一致。"""
    context = observation.get('goal_context')
    if not isinstance(context, dict):
        raise ValueError('pipeline_acceptance_goal_context_missing')
    accepted = _require_action(store, state, dict(context))
    advance = dict(context)
    advance['action'] = 'advance'
    advanced = _require_action(store, state, advance)
    if accepted != advanced:
        raise ValueError('pipeline_acceptance_goal_drift')
    return advanced


def _trusted_verification(state, store, observation, expect):
    """经 verification_capture 受信 loader 重算证据，再由纯 evaluate 核 eligible/accepted。"""
    from agent_coop import pipeline_acceptance, pipeline_runtime
    from agent_coop import verification_capture
    refs = observation.get('verification_refs')
    if not isinstance(refs, list) or not refs:
        raise ValueError('pipeline_acceptance_verification_missing')
    policy = observation['policy']
    terminal = pipeline_runtime._author_terminal(state, policy)
    evidence = verification_capture.read_verification_evidence(
        store, refs, policy, terminal)
    result = pipeline_acceptance.evaluate(
        state, policy, verification_evidence=evidence)
    if result.get('status') != expect:
        raise ValueError('pipeline_acceptance_' + expect + '_not_proven')
    return result


def _advance_current(store, state, observation, policy):
    context = observation.get('goal_context')
    if not isinstance(context, dict):
        raise ValueError('pipeline_acceptance_advance_context_missing')
    advance = dict(context)
    advance['action'] = 'advance'
    advance['work_ref'] = policy['author_work_ref']
    return _require_action(store, state, advance)


def _reverify_source(store, state, selection, goal_digest):
    """重验所选已接受行：subject 取 accepted document，非 acceptance envelope。"""
    from agent_coop.pipeline_acceptance_authority import PipelineAcceptanceGate
    acceptance = selection['acceptance']
    document = acceptance['document']
    observation = document['observation']
    gate = PipelineAcceptanceGate(
        observation['authority_ref'], observation['source_use_ref'])
    subject = _subject(state, store, document, acceptance['request_digest'],
                       goal_digest)
    proof = gate(AXIS, subject)
    _verify_proof(proof, subject, observation['authority'])


def _opinion_digests(state, policy):
    opinions = (state.get('data') or {}).get('typed_opinions')
    if not isinstance(opinions, list):
        raise ValueError('pipeline_acceptance_opinion_state_invalid')
    ordered = []
    for work_ref in policy['review_work_refs']:
        matches = [row for row in opinions
                   if isinstance(row, dict) and row.get('work_ref') == work_ref]
        if len(matches) != 1:
            raise ValueError('pipeline_acceptance_opinion_unbound:' + work_ref)
        ordered.append(matches[0]['record_digest'])
    return ordered


def _accept_request(policy, adoption, terminal, observation, opinions,
                    verification_refs):
    context = observation.get('goal_context')
    if not isinstance(context, dict):
        raise ValueError('pipeline_acceptance_goal_context_missing')
    accept_context = dict(context)
    accept_context['action'] = 'accept'
    accept_context['work_ref'] = policy['author_work_ref']
    key = 'pipeline-acceptance:accept:' + policy['policy_digest']
    return {
        'schema': 'pipeline-acceptance-request/1', 'idempotency_key': key,
        'receipt_id': key, 'work_ref': policy['author_work_ref'], 'axis': AXIS,
        'source': observation['authority']['receiver_id'],
        'parent_work_ref': None, 'evidence_refs': [],
        'observation': {
            'operation': 'accept', 'policy_ref': observation['policy_ref'],
            'policy': policy, 'authority_ref': observation['authority_ref'],
            'authority': observation['authority'],
            'source_use_ref': observation['source_use_ref'],
            'previous_record_digest': adoption['record_digest'],
            'grant_ref': observation['grant_ref'],
            'delivery_record_digest': terminal['record_digest'],
            'opinion_record_digests': opinions,
            'verification_refs': verification_refs,
            'goal_context': accept_context}}


def current_summary(state):
    """纯 current/recovery 摘要；current 只报最新合法版本，旧合法段留 history。

    当前候选取最新 AXIS 行的 policy，并由完整链选（select 走全 AXIS 行）复核；
    旧段/坏旧行/fork/未知/非法 version 仍在整链校验中失败关闭，不做 last-wins，
    也不跳过坏历史。
    """
    policies, corrupt = _policies(state)
    if not policies and not corrupt:
        return None
    head = _head_policy(state)
    pipelines = []
    status = 'invalid'
    if head is not None:
        try:
            status = select_current_adoption(state, head)['status']
        except (ValueError, KeyError, TypeError, ConfigError):
            status = 'invalid'
        pipelines.append({
            'policy_id': head.get('policy_id'),
            'policy_digest': head.get('policy_digest'),
            'successor_work_ref': head.get('successor_work_ref'),
            'status': status})
    # 不可信 head（select invalid）不得当作当前安全范围；连同坏 policy 一律 unknown。
    trustworthy = head is not None and status != 'invalid'
    return {'revision': state.get('revision'),
            'status': 'ok' if (not corrupt and trustworthy) else 'unknown',
            'pipelines': pipelines}
