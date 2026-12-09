"""未放行 formal pin 的只读退出见证。

范围：用既有 abort 十三键观测，从 state 重核唯一 formal pin 与 issuance。
权威：只返回两枚完整 carrier 的 canonical_digest；不释放 claim、不改 state。
状态：候选未接收。无 store 参数，因此不重跑 Goal 的 IO 当前性与 C1 读回；
历史 Goal 字节由已签 reserve 与 abort grant 预像钉住。来源：FORMAL-PIN-UNPERMITTED-EXIT-01。
"""

import copy

from agent_coop.authority_guard import ConfigError

REASON = 'formal_pin_unpermitted'
_UNPROVEN = 'formal_pin_exit_unproven'
_EFFECTED = 'formal_pin_exit_effected'


def require_unpermitted(state, request):
    """重核尚未放行的 held claim，返回唯一 pin 与 issuance 的完整行摘要。"""
    try:
        normalized, observation = _observation(request)
        work_spec, reserve, claim = _subject(
            state, normalized, observation, released=False)
        pin, issuance = _unique_carriers(
            state, observation, work_spec, reserve, claim, None)
        return _digests(pin, issuance)
    except ConfigError as exc:
        _reraise(exc)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ConfigError(_UNPROVEN) from exc


def require_retired(state, claim, release, request, *, checked_lifecycle_rows=None):
    """重核已释放见证。只返回同一对完整行摘要，供调用方过滤。"""
    try:
        normalized, observation = _observation(request)
        _stored_release(state, claim, release, normalized,
                        checked_lifecycle_rows=checked_lifecycle_rows)
        work_spec, reserve, loaded = _subject(
            state, normalized, observation, released=True,
            checked_lifecycle_rows=checked_lifecycle_rows)
        if loaded != claim:
            raise ConfigError(_UNPROVEN)
        _replay_held(claim, reserve, observation, release['store_revision'])
        _historical_grant(state, normalized, observation, work_spec, release)
        pin, issuance = _unique_carriers(
            state, observation, work_spec, reserve, claim, release,
            checked_lifecycle_rows=checked_lifecycle_rows)
        return _digests(pin, issuance)
    except ConfigError as exc:
        _reraise(exc)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ConfigError(_UNPROVEN) from exc


def _reraise(exc):
    if exc.args and exc.args[0] == _EFFECTED:
        raise exc
    raise ConfigError(_UNPROVEN) from exc


def _observation(request):
    from agent_coop import project_execution_contracts as contracts
    normalized = contracts.validate_execution_request(request)
    observation = normalized['observation']
    if (observation['operation'] != contracts.ABORT_OPERATION
            or observation['reason'] != REASON):
        raise ConfigError(_UNPROVEN)
    return normalized, observation


def _subject(state, normalized, observation, released, *, checked_lifecycle_rows=None):
    from agent_coop import project_execution as execution
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_execution_read as reader
    work_spec = reader.validated(
        observation['work_spec_ref'], contracts.validate_work_spec,
        'work_spec_invalid')
    registration = execution._registration(
        state, observation['registration_record_digest'])
    authority = execution._verify_mode(None, state, registration)
    execution._registration_contains_spec(
        registration, observation['work_spec_ref'], work_spec['work_ref'])
    execution._check_chain(state, normalized, None, work_spec)
    reserve = reader.signed_envelope(execution._abort_reserved(
        state, observation, work_spec, normalized))
    _binding(authority, work_spec, registration, reserve)
    claim = reader.claim(state, observation['claim_id'])
    _claim_state(claim, observation, normalized, reserve, released)
    _goal(state, observation, reader.document(reserve)['observation'], work_spec,
          checked_lifecycle_rows=checked_lifecycle_rows)
    return work_spec, reserve, claim


def _binding(authority, work_spec, registration, reserve):
    root = work_spec['execution_root_ref']['binding_digest']
    if (authority['project_id'] != work_spec['project_id']
            or authority['binding_digest'] != root
            or registration['store_revision'] >= reserve['store_revision']):
        raise ConfigError(_UNPROVEN)


def _claim_state(claim, observation, request, reserve, released):
    if (claim['start_intent'] != 'not_started' or 'start_permit' in claim
            or claim['epoch'] != observation['epoch']
            or claim['work_ref'] != request['work_ref']
            or claim['request_digest'] != reserve['request_digest']):
        raise ConfigError(_UNPROVEN)
    if released:
        if claim['occupancy'] != 'released':
            raise ConfigError(_UNPROVEN)
        return
    if (claim['occupancy'] != 'held' or claim['record_digest']
            != observation['expected_claim_record_digest']):
        raise ConfigError(_UNPROVEN)


def _goal(state, observation, reserved, work_spec, *, checked_lifecycle_rows=None):
    """钉住已签 reserve 的 Goal 字节。IO 当前性不在无 store 的本入口重跑。"""
    from agent_coop import goal_authorization
    if checked_lifecycle_rows is None:
        goal_authorization.ever_enforced(state)
    else:
        # 原 ever_enforced 的返回值不用于授权；其完整 LC 验算已由同次 owner 完成。
        from agent_coop import store_lifecycle
        store_lifecycle._lifecycle_rows(state, checked_lifecycle_rows)
    goal = observation['goal_context']
    root = work_spec['execution_root_ref']['binding_digest']
    reserved_goal = copy.deepcopy(reserved['goal_context'])
    reserved_goal['action'] = 'claim'
    if (goal != reserved_goal or goal['action'] != 'claim'
            or goal['work_ref'] != work_spec['work_ref']
            or goal['project_id'] != work_spec['project_id']
            or goal['binding_digest'] != root):
        raise ConfigError(_UNPROVEN)


def _stored_release(state, claim, release, normalized, *, checked_lifecycle_rows=None):
    from agent_coop import store_lifecycle
    from agent_coop.store import canonical_digest
    if not isinstance(state, dict) or not isinstance(release, dict):
        raise ConfigError(_UNPROVEN)
    rows = store_lifecycle._lifecycle_rows(state, checked_lifecycle_rows)
    if any(row['store_revision'] > state['revision'] for row in rows):
        raise ConfigError(_UNPROVEN)
    found = [row for row in rows if row['record_digest'] == release.get('record_digest')]
    document = release.get('document') if len(found) == 1 and found[0] == release else None
    observation = document.get('observation') if isinstance(document, dict) else None
    if (not isinstance(observation, dict)
            or document.get('axis') != 'project_execution'
            or observation.get('operation') != normalized['observation']['operation']
            or observation.get('reason') != REASON
            or document.get('work_ref') != claim.get('work_ref')
            or release.get('store_revision') != claim.get('store_revision')
            or canonical_digest(normalized) != release.get('request_digest')
            or release.get('idempotency_key') != normalized['idempotency_key']):
        raise ConfigError(_UNPROVEN)


def _replay_held(claim, reserve, observation, release_rev):
    from agent_coop import project_execution as execution
    from agent_coop import store_claim
    held = copy.deepcopy(claim)
    held.update(occupancy='held', store_revision=reserve['store_revision'])
    store_claim._sign_claim(held)
    if held['record_digest'] != observation['expected_claim_record_digest']:
        raise ConfigError(_UNPROVEN)
    replay = copy.deepcopy(held)
    execution._release_not_started_claim(
        None, replay, observation, reserve, release_rev)
    if replay != claim:
        raise ConfigError(_UNPROVEN)


def _historical_grant(state, normalized, observation, work_spec, release):
    from agent_coop import project_execution as execution
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import work_dispatch as dispatch
    authority = dispatch._load_authority(observation['authority_ref'])
    dispatch._load_source_use(
        observation['source_use_ref'], observation['authority_ref'],
        authority, contracts.ABORT_OPERATION)
    grant = dispatch._load_grant(
        observation['grant_ref'], observation['authority_ref'],
        observation['source_use_ref'], authority)
    root = work_spec['execution_root_ref']['binding_digest']
    if (authority['project_id'] != work_spec['project_id']
            or authority['binding_digest'] != root
            or grant['expected_revision'] != release['store_revision'] - 1
            or grant['expected_config_digest'] != state.get('config_digest')
            or grant['request_preimage'] != execution._abort_preimage(normalized)):
        raise ConfigError(_UNPROVEN)


def _unique_carriers(state, observation, work_spec, reserve, claim, release, *,
                     checked_lifecycle_rows=None):
    from agent_coop import work_dispatch as dispatch
    data = state.get('data') if isinstance(state, dict) else None
    if not isinstance(data, dict):
        raise ConfigError(_UNPROVEN)
    if checked_lifecycle_rows is None:
        receipts = dispatch._effect_receipts(data)
    else:
        from agent_coop import store_lifecycle
        receipts = store_lifecycle._lifecycle_rows(state, checked_lifecycle_rows)
    if any(row['store_revision'] > state['revision'] for row in receipts):
        raise ConfigError(_UNPROVEN)
    attempt_claims = {}
    owners, attempts = dispatch._effect_owners(
        data, receipts, attempt_claims=attempt_claims)
    relevant = {work_spec['work_ref']}
    exact = dispatch._exact_effect_claim(
        {'claim_id': observation['claim_id'],
         'attempt_id': observation['attempt_id']},
        relevant, owners, attempts, attempt_claims)
    if exact != claim['claim_id']:
        raise ConfigError(_UNPROVEN)
    pins, carriers = dispatch._effect_carriers(data)
    dispatch._validate_effect_pins(pins, owners, attempts)
    pin, issuance = _classify(
        dispatch, pins, carriers, receipts, relevant, owners, attempts,
        exact, attempt_claims)
    if issuance['store_revision'] > state['revision']:
        raise ConfigError(_UNPROVEN)
    _bind_pair(pin, issuance, observation, work_spec, claim, reserve, release)
    return pin, issuance


def _classify(dispatch, pins, carriers, receipts, relevant, owners, attempts,
              exact, attempt_claims):
    from agent_coop.store import canonical_digest
    pin_ids = {canonical_digest(pin) for pin in pins}
    matched_pins, matched_issues = [], []
    for row in carriers:
        if not dispatch._effect_matches(
                row, relevant, owners, attempts, exact, attempt_claims):
            continue
        if canonical_digest(row) in pin_ids:
            matched_pins.append(row)
        elif _issuance_keys(row):
            dispatch._validate_effect_issuance(row)
            matched_issues.append(row)
        else:
            raise ConfigError(_EFFECTED)
    _live(dispatch, receipts, relevant, owners, attempts, exact, attempt_claims)
    if len(matched_pins) != 1 or len(matched_issues) != 1:
        raise ConfigError(_UNPROVEN)
    return matched_pins[0], matched_issues[0]


def _issuance_keys(row):
    from agent_coop.store_transactions import ATTEMPT_PIN_ISSUANCE_SCHEMA
    return (isinstance(row, dict) and row.get('schema') == ATTEMPT_PIN_ISSUANCE_SCHEMA
            and 'pin_digest' in row and 'issuance_digest' in row)


def _live(dispatch, receipts, relevant, owners, attempts, exact, attempt_claims):
    for row in receipts:
        document = row['document']
        operation = document.get('observation', {}).get('operation')
        if (document.get('axis') == 'project_execution'
                and operation in dispatch._LIVE_OPERATIONS
                and dispatch._effect_matches(
                    row, relevant, owners, attempts, exact, attempt_claims)):
            raise ConfigError(_EFFECTED)


def _bind_pair(pin, issuance, observation, work_spec, claim, reserve, release):
    from agent_coop import profile_launch_pin
    from agent_coop.store import canonical_digest
    provenance = pin.get('dispatch_provenance')
    if (profile_launch_pin._provenance_code(provenance, pin.get('evidence_category'))
            is not None or provenance.get('mode') != 'product'
            or pin.get('evidence_category') != 'product_select_candidate'):
        raise ConfigError(_UNPROVEN)
    root = work_spec['execution_root_ref']['binding_digest']
    issued = issuance.get('store_revision')
    if (not isinstance(provenance, dict)
            or pin.get('attempt_id') != observation['attempt_id']
            or provenance.get('claim_id') != claim['claim_id']
            or provenance.get('lease_epoch') != observation['epoch']
            or pin.get('role_instance_id') != work_spec['role_instance_id']
            or pin.get('project_id') != work_spec['project_id']
            or pin.get('binding_digest') != root
            or issuance.get('pin_digest') != canonical_digest(pin)
            or issuance.get('attempt_id') != pin.get('attempt_id')
            or issuance.get('project_id') != pin.get('project_id')
            or issuance.get('binding_digest') != pin.get('binding_digest')
            or issuance.get('selection_decision_digest')
            != pin.get('selection_decision_digest')
            or not reserve['store_revision'] < issued
            or ('store_revision' in pin and pin.get('store_revision') != issued)
            or (release is not None and not issued < release['store_revision'])):
        raise ConfigError(_UNPROVEN)


def _digests(pin, issuance):
    from agent_coop.store import canonical_digest
    found = frozenset({canonical_digest(pin), canonical_digest(issuance)})
    if len(found) != 2:
        raise ConfigError(_UNPROVEN)
    return found
