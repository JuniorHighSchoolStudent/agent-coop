"""R 生命周期薄接：同一原 LC 的 adopt/revoke/accept 受权与 Store.begin 后继门。

范围：只服务原 LC 同 loaded state/CAS；复用 ``pipeline_acceptance`` 纯选链、
``pipeline_acceptance_contracts`` 闭集 DTO 与 ``pipeline_acceptance_authority``
的 public ``PipelineAcceptanceGate`` 真实 IO/捕获实例证明。

边界：不复制分类器/信封/台账/选链；不改旧轴语义。状态核（policy 快照、proof
形状、受信 verification）在 ``pipeline_acceptance_state``，其全部符号在此原样
重导出；本文只保留受权/后继门/readback 这些薄入口。
来源：pipeline-acceptance-qualified-contract 2dd9025d、作者补正 b44dca06。
"""
import copy
import json

from agent_coop.authority_guard import ConfigError
from agent_coop.pipeline_acceptance import select_current_adoption
from agent_coop.pipeline_acceptance_contracts import AXIS
from agent_coop.pipeline_acceptance_state import (
    PROOF_KEYS, _BLOCKING, _HOLD, _accept_goal_digest, _accept_request,
    _advance_current, _adopt_goal_digest, _guard_operation, _head_policy,
    _managed_policy, _opinion_digests, _policies, _require_action,
    _reverify_source, _rows, _subject, _trusted_verification, _verify_proof,
    current_summary)
from agent_coop.store import canonical_digest


def authorize_receipt(state, document, request, controller_check, *,
                      expected_revision, store):
    """LC proceed 后的 R 受权：Root/SourceUse/Controller 证明 + accept G 双门。"""
    observation = document.get('observation')
    if not isinstance(observation, dict):
        raise ConfigError('type_invalid')
    if not callable(controller_check):
        raise ValueError('pipeline_acceptance_controller_required')
    if state.get('revision') != expected_revision:
        raise ValueError('pipeline_acceptance_revision_not_loaded')
    operation, policy = observation['operation'], observation['policy']
    _guard_operation(state, policy, operation)
    if operation == 'adopt':
        goal_digest = _adopt_goal_digest(state, observation)
    elif operation == 'accept':
        goal_digest = _accept_goal_digest(store, state, observation)
    else:
        goal_digest = None
    subject = _subject(state, store, document, canonical_digest(request), goal_digest)
    proof = controller_check(AXIS, subject)
    _verify_proof(proof, subject, observation['authority'])
    if operation == 'accept':
        _trusted_verification(state, store, observation, 'eligible')
    return None


def require_begin(store, state, step, goal_context=None):
    """受管 B 的同事务后继门：未管理返回 None，其余失败关闭且不回 legacy。"""
    policy = _managed_policy(state, step)
    if policy is None:
        return None
    selection = select_current_adoption(state, policy)
    if selection['status'] == 'invalid':
        raise ValueError('pipeline_acceptance_chain_invalid; begin withheld')
    if selection['status'] != 'active' or selection['acceptance'] is None:
        raise ValueError('pipeline_acceptance_not_accepted; begin withheld')
    observation = selection['acceptance']['document']['observation']
    goal_digest = _advance_current(store, state, observation, policy)
    _reverify_source(store, state, selection, goal_digest)
    _trusted_verification(state, store, observation, 'accepted')
    return None


def accept_current(store, state, policy, *, verification_refs=None):
    """独立审结后沿 active adoption/原 grant 当前批准提交准确 accept。

    仅当已 eligible 才经原 publicLC 追加 accept（由 authorize_receipt 复核
    Root/SourceUse/G 双门与受信 verify）；证据未齐或未 eligible 时具名 withheld，
    不写票、不自产 Root、不跳坏链、不把文件 PASS 当接受。
    """
    from agent_coop import pipeline_acceptance, pipeline_runtime
    from agent_coop import verification_capture
    from agent_coop.pipeline_acceptance_authority import PipelineAcceptanceGate
    try:
        policy = pipeline_acceptance.validate_policy(policy)
    except (ValueError, ConfigError, TypeError):
        return {'decision': 'withheld', 'code': 'policy_invalid'}
    selection = select_current_adoption(state, policy)
    if selection['status'] != 'active' or selection['adoption'] is None:
        return {'decision': 'withheld', 'code': 'adoption_not_active'}
    if selection['acceptance'] is not None:
        return {'decision': 'accepted',
                'accepted_record_digest':
                    selection['acceptance']['record_digest']}
    if not isinstance(verification_refs, list) or not verification_refs:
        return {'decision': 'withheld', 'code': _HOLD}
    try:
        terminal = pipeline_runtime._author_terminal(state, policy)
        evidence = verification_capture.read_verification_evidence(
            store, verification_refs, policy, terminal)
        opinions = _opinion_digests(state, policy)
    except ValueError as error:
        return {'decision': 'withheld', 'code': str(error)}
    evaluation = pipeline_acceptance.evaluate(
        state, policy, verification_evidence=evidence)
    if evaluation.get('status') != 'eligible':
        return {'decision': 'withheld', 'code': evaluation.get('status'),
                'missing': evaluation.get('missing')}
    adoption = selection['adoption']
    observation = adoption['document']['observation']
    request = _accept_request(policy, adoption, terminal, observation,
                              opinions, verification_refs)
    gate = PipelineAcceptanceGate(observation['authority_ref'],
                                  observation['source_use_ref'])
    result = store.append_lifecycle_receipt(
        request, expected_revision=state['revision'], controller_check=gate)
    if result.get('decision') not in ('appended', 'idempotent'):
        return {'decision': 'withheld', 'code': result.get('code')}
    return {'decision': 'accepted',
            'accepted_record_digest': result['item_digest']}


def _require_parent_done(state, policy):
    from agent_coop import lifecycle_axes
    targets = set(policy['review_work_refs'])
    matches = [work_ref for work_ref, spec
               in lifecycle_axes._registered_specs(state).items()
               if spec.get('execution_kind') == 'review_control'
               and {child.get('work_ref')
                    for child in spec.get('review_children') or []} == targets]
    if len(matches) != 1:
        raise ValueError('pipeline_acceptance_readback_parent_unproven')
    step = matches[0][len('step:'):]
    if not any(item.get('name') == step and item.get('status') == 'done'
               for item in state.get('steps') or []):
        raise ValueError('pipeline_acceptance_readback_parent_not_done')


def _require_no_held(state):
    claims = (state.get('data') or {}).get('claims') or []
    if any(isinstance(row, dict) and row.get('occupancy') == 'held'
           for row in claims):
        raise ValueError('pipeline_acceptance_readback_held')


def _verify_current_snapshot(store, state, policy):
    from agent_coop import pipeline_runtime, project_execution_read as reader
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import resource_policy, terminal_provenance as provenance
    terminal = pipeline_runtime._author_terminal(state, policy)
    document = terminal.get('document') or {}
    receipt = reader.read_execution_receipt(
        store, contracts._digest(document.get('execution_receipt_digest')))
    author = reader.document(receipt)['observation']
    snapshot = provenance.validate_snapshot(author['execution_snapshot'])
    for ref in snapshot['source_refs'] + snapshot['artifact_refs']:
        resource_policy.read_ref(ref)
    return terminal


def _readback_publication(store, state):
    """同 revision 复用 publication/current_view 冷读；缺件/漂移/不一致 fail closed。"""
    from agent_coop import current_view
    from agent_coop.publication import FILE_NAMES, PUBLISHED_NAMES, read_published
    from agent_coop.work_fact import projection_sha256
    revision = state['revision']
    state_digest = canonical_digest(state)
    status, texts = read_published(store.root, revision)
    if status != 'ok' or set(texts) != set(PUBLISHED_NAMES):
        raise ValueError('pipeline_acceptance_readback_publication')
    try:
        snapshot = json.loads(texts[FILE_NAMES['snapshot']])
        views = {name: json.loads(texts[FILE_NAMES[name]])
                 for name in ('current', 'history', 'recovery')}
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError('pipeline_acceptance_readback_publication') from error
    if canonical_digest(snapshot) != state_digest:
        raise ValueError('pipeline_acceptance_readback_state_drift')
    for value in views.values():
        if not isinstance(value, dict) or value.get('revision') != revision:
            raise ValueError('pipeline_acceptance_readback_revision')
    items = views['current'].get('current_items')
    if not isinstance(items, list) or items:
        raise ValueError('pipeline_acceptance_readback_current_items')
    built = current_view.build_projection(state)
    if (canonical_digest(views['current']) != canonical_digest(built['current'])
            or canonical_digest(views['history']) != canonical_digest(built['history'])
            or canonical_digest(views['recovery']) != canonical_digest(built['recovery'])
            or texts[FILE_NAMES['status']] != built['status_text']):
        raise ValueError('pipeline_acceptance_readback_view_drift')
    return {
        'revision': revision, 'state_digest': state_digest,
        'publication': {
            'status': status,
            'view_sha256': {
                name: projection_sha256(texts[FILE_NAMES[name]])
                for name in ('current', 'history', 'recovery')}}}


def readback_current(store, *, policy_ref, verification_refs,
                     acceptance_record_digest):
    """真实只读验收：current adoption/policy/SourceUse/Goal/V + 同 revision publication。"""
    from agent_coop import pipeline_acceptance, project_execution_read as reader
    from agent_coop import verification_capture
    state = store.read()
    policy = pipeline_acceptance.validate_policy(reader.read_json_ref(policy_ref))
    selection = select_current_adoption(state, policy)
    if selection['status'] != 'active' or selection['acceptance'] is None:
        raise ValueError('pipeline_acceptance_readback_not_accepted')
    acceptance = selection['acceptance']
    if acceptance['record_digest'] != acceptance_record_digest:
        raise ValueError('pipeline_acceptance_readback_acceptance_mismatch')
    observation = acceptance['document']['observation']
    if (not verification_capture.same_ref(policy_ref, observation.get('policy_ref'))
            or canonical_digest(policy) != canonical_digest(observation['policy'])):
        raise ValueError('pipeline_acceptance_readback_policy_mismatch')
    accepted_refs = observation.get('verification_refs') or []
    if (not isinstance(accepted_refs, list)
            or len(accepted_refs) != len(verification_refs)
            or not all(verification_capture.same_ref(first, second)
                       for first, second in zip(accepted_refs, verification_refs))):
        raise ValueError('pipeline_acceptance_readback_refs_mismatch')
    _require_parent_done(state, policy)
    if state.get('current_step') is not None:
        raise ValueError('pipeline_acceptance_readback_current_step')
    _require_no_held(state)
    terminal = _verify_current_snapshot(store, state, policy)
    goal = _advance_current(store, state, observation, policy)
    _reverify_source(store, state, selection, goal)
    evidence = _trusted_verification(state, store, observation, 'accepted')
    publication = _readback_publication(store, state)
    return {
        'schema': 'verification-readback-evidence/1', 'status': 'accepted',
        'revision': state['revision'],
        'state_digest': publication['state_digest'],
        'policy_digest': policy['policy_digest'],
        'acceptance_record_digest': acceptance['record_digest'],
        'goal_record_digest': goal,
        'author_terminal_digest': terminal['record_digest'],
        'authority_ref': copy.deepcopy(observation['authority_ref']),
        'source_use_ref': copy.deepcopy(observation['source_use_ref']),
        'grant_ref': copy.deepcopy(observation['grant_ref']),
        'publication': publication['publication'],
        'verification_evidence': copy.deepcopy(evidence)}


def withhold_actions(current, recovery, summary):
    """同 revision 纯扣留被 R unknown/撤回阻断的 next_actions 与后继提示。"""
    if not isinstance(summary, dict):
        return
    blocked = {item.get('successor_work_ref')
               for item in summary.get('pipelines') or []
               if item.get('status') in _BLOCKING} - {None}
    unknown = summary.get('status') == 'unknown'
    if not unknown and not blocked:
        return
    for body in (current, recovery):
        if unknown:
            # 不可信/坏链：无条件清空，不因 blocked 非空只缩到 foreign target。
            body['next_actions'] = []
        elif blocked:
            body['next_actions'] = [
                action for action in body.get('next_actions') or []
                if action.get('work_ref') not in blocked]
    current['successor_prompt'] = None
    if 'successor_prompt' in recovery:
        recovery['successor_prompt'] = None
