"""verification prestart successor 只读见证 owner：历史 consume/retirement/新 manifest。

只服务 ``recover_prestart`` 的 ``recovery_kind='verification_prestart_successor'``：
历史已签 consume + authorize 预像、精确新 spec/attempt/session/prompt/manifest 只读重构、
retirement 精确 claim_id 集合与已签退役见证。只读返回，不改 state。
"""
import copy

from agent_coop.authority_guard import ConfigError


def _rows(state, *, checked_lifecycle_rows=None):
    from agent_coop import store_lifecycle
    rows = store_lifecycle._lifecycle_rows(state, checked_lifecycle_rows)
    if any(row['store_revision'] > state['revision'] for row in rows):
        raise ConfigError('verification_prestart_receipt_future')
    return rows


def _request_of(row):
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_execution_read as reader
    from agent_coop.store import canonical_digest
    value = contracts.validate_execution_request({
        'schema': contracts.EXECUTION_SCHEMA,
        'idempotency_key': row['idempotency_key'], **reader.document(row)})
    if canonical_digest(value) != row['request_digest']:
        raise ConfigError('verification_prestart_receipt')
    return value


class _RootView:
    def __init__(self, root):
        self.root = root


def _suites(state, work_ref, *, checked_lifecycle_rows=None):
    """逐独立 authorize/claim/epoch/attempt 核历史；禁止同一 episode 重复消费。"""
    from agent_coop.verification_prestart_successor import (
        CONSUME_KEY, KIND, OPERATION, _linked, _FRAME)
    from agent_coop import project_prestart_evidence as evidence
    from agent_coop import project_execution_contracts as contracts
    rows = [row for row in _rows(state, checked_lifecycle_rows=checked_lifecycle_rows)
            if row.get('document', {}).get('axis') == 'project_execution'
            and row.get('document', {}).get('work_ref') == work_ref]
    consumes = []
    for row in rows:
        observation = _request_of(row)['observation']
        if (observation.get('operation') == OPERATION
                and observation.get('recovery_kind') == KIND
                and observation.get('action') == 'consume'):
            consumes.append(row)
    suites, authorizations, identities = [], set(), set()
    for consume in consumes:
        request = _request_of(consume)
        authorize_row, authorized = _linked(state, request['observation'])
        if any(request[key] != authorized[key] for key in _FRAME):
            raise ConfigError('verification_prestart_consume_frame')
        if (consume['store_revision'] <= authorize_row['store_revision']
                or consume['idempotency_key'] != CONSUME_KEY + authorize_row['record_digest']):
            raise ConfigError('verification_prestart_consume_key')
        proof = evidence.read(request['observation']['evidence_ref'])
        identity = (contracts._text(proof['claim_id']), contracts._revision(proof['epoch']),
                    contracts._text(proof['attempt_id']))
        if authorize_row['record_digest'] in authorizations or identity in identities:
            raise ConfigError('verification_prestart_duplicate_consume')
        authorizations.add(authorize_row['record_digest'])
        identities.add(identity)
        suites.append((consume, request, authorized))
    return suites


def _suite(state, work_ref, claim=None, *, checked_lifecycle_rows=None):
    """当前选最新；历史退役须选准确 claim+epoch，不能被更晚 attempt 覆盖。"""
    from agent_coop import project_prestart_evidence as evidence
    suites = _suites(state, work_ref, checked_lifecycle_rows=checked_lifecycle_rows)
    if claim is not None:
        suites = [suite for suite in suites if all(
            evidence.read(suite[1]['observation']['evidence_ref'])[key] == claim[key]
            for key in ('claim_id', 'epoch'))]
    if not suites:
        return None
    selected = max(suites, key=lambda suite: suite[0]['store_revision'])
    if len([s for s in suites if s[0]['store_revision'] == selected[0]['store_revision']]) != 1:
        raise ConfigError('verification_prestart_consume_ambiguous')
    return selected


def consumed_successor(state, work_ref):
    """精确已签 consume 的新 spec/attempt/session/prompt/manifest；历史可重核。"""
    suite = _suite(state, work_ref)
    return None if suite is None else _consumed_suite(state, work_ref, suite)


def _consumed_suite(state, work_ref, suite):
    """只复核选中的完整历史正文；不恢复旧 failed/claim 的当前状态。"""
    from agent_coop import project_prestart_evidence as evidence
    from agent_coop.verification_prestart_evidence import validate_proof
    from agent_coop.verification_prestart_successor import KIND, OPERATION
    consume, request, _ = suite
    observation = request['observation']
    proof = validate_proof(_RootView(evidence.read(
        observation['evidence_ref'])['root']), state, request, observation)
    return {
        'operation': OPERATION, 'recovery_kind': KIND, 'work_ref': work_ref,
        'claim_id': proof['claim_id'], 'epoch': proof['epoch'],
        'failed_revision': proof['failed_revision'],
        'unknown_record_digest': observation['unknown_record_digest'],
        'reservation_record_digest': proof['reservation_record_digest'],
        'previous_work_spec_ref': proof['previous_work_spec_ref'],
        'successor_work_spec_ref': proof['successor_work_spec_ref'],
        'previous_policy_ref': proof['previous_policy_ref'],
        'successor_policy_ref': proof['successor_policy_ref'],
        'new_attempt_id': proof['new_attempt_id'],
        'new_session_id': proof['new_session_id'],
        'new_prompt_ref': proof['new_prompt_ref'],
        'successor_manifest_ref': proof['successor_manifest_ref'],
        'evidence_ref': observation['evidence_ref']}


def select_current_successor(state, work_ref):
    """跨两恢复种类按已签 consume 真实版本选择，然后只调用所选严格 loader。"""
    from agent_coop import verification_retry_read as stopped
    from agent_coop.verification_prestart_successor import KIND, OPERATION
    candidates = []
    for row in _rows(state):
        document = row['document']
        observation = document.get('observation') or {}
        if (document.get('axis') != 'project_execution' or document.get('work_ref') != work_ref
                or observation.get('action') != 'consume'):
            continue
        if (observation.get('operation') == stopped.OPERATION
                or (observation.get('operation') == OPERATION
                    and observation.get('recovery_kind') == KIND)):
            _request_of(row)
            candidates.append(row)
    if not candidates:
        return None
    if len({r['store_revision'] for r in candidates}) != len(candidates):
        raise ConfigError('verification_recovery_consume_ambiguous')
    selected = max(candidates, key=lambda row: row['store_revision'])
    if selected['document']['observation']['operation'] == stopped.OPERATION:
        return stopped.consumed_successor(state, work_ref)
    return consumed_successor(state, work_ref)


def require_amendment_successor(consumed, item, successor, old_policy_ref,
                                new_policy_ref):
    """WD 修订共用：V-only 已签后继，A 同 Ref、spec/policy 逐值；只读返回 True。"""
    from agent_coop import project_execution_contracts as contracts
    pairs = ((item['previous_work_spec_ref'], consumed['previous_work_spec_ref']),
             (item['successor_work_spec_ref'], consumed['successor_work_spec_ref']),
             (old_policy_ref, consumed['previous_policy_ref']),
             (new_policy_ref, consumed['successor_policy_ref']))
    if (successor.get('execution_kind') != 'verification_command'
            or any(contracts._ref(left) != contracts._ref(right)
                   for left, right in pairs)):
        raise ConfigError('verification_prestart_amend')
    return True


def retirement_witness(state, claim, *, checked_lifecycle_rows=None):
    """reconciliation 共享：True 精确已签退役；False 矛盾；None 非此 tuple。"""
    if (not isinstance(claim, dict) or claim.get('occupancy') != 'released'
            or claim.get('start_intent') != 'not_started'
            or 'start_permit' in claim):
        return None
    try:
        suite = _suite(state, claim['work_ref'], claim,
                       checked_lifecycle_rows=checked_lifecycle_rows)
        if suite is None:
            return None
        consumed = _consumed_suite(state, claim['work_ref'], suite)
        if consumed['claim_id'] != claim['claim_id']:
            return None
        if (consumed['epoch'] != claim['epoch']
                or consumed['work_ref'] != claim['work_ref']):
            return False
        data = state.get('data') or {}
        if any(isinstance(row, dict) and row.get('claim_id') == claim['claim_id']
               for row in data.get('reconciliation_observations') or []):
            return False
        from agent_coop import project_execution as execution
        from agent_coop import project_execution_read as reader, store_claim
        reserve = reader.execution_op(
            state, consumed['reservation_record_digest'], 'reserve')
        held = copy.deepcopy(claim)
        held.update(occupancy='held', start_intent='not_started',
                    store_revision=reserve['store_revision'])
        held.pop('start_permit', None)
        store_claim._sign_claim(held)
        execution._release_not_started_claim(
            {'data': {'claims': [held]}}, held,
            {'epoch': claim['epoch'],
             'expected_claim_record_digest': held['record_digest']},
            reserve, claim['store_revision'])
        return held == claim
    except (ConfigError, KeyError, TypeError, ValueError):
        return False


def retired_claims(state, relevant, *, checked_lifecycle_rows=None):
    """精确 claim_id 集合；只收 retirement_witness 为 True 的原构造 tuple。"""
    from agent_coop import store_claim
    loaded = store_claim._claim_rows(state)
    if loaded is None:
        return frozenset()
    return frozenset(claim['claim_id'] for claim in loaded[1]
                     if claim.get('work_ref') in relevant
                     and retirement_witness(
                         state, claim,
                         checked_lifecycle_rows=checked_lifecycle_rows) is True)
