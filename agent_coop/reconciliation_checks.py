"""对账 claim 资格复核：pin 预留退休、execution abort 与 C4 域判定；纯读取。"""
import copy

from .store import canonical_digest
from .store_claim import _claim_rows
from .reconciliation_records import _c4_reserve


def _pc_metadata_key(claim):
    from agent_coop import project_pin_reservation as pin
    key = claim.get('idempotency_key')
    return isinstance(key, str) and key.startswith(pin.CLAIM_KEY_PREFIX)


def _pc_pin_claim(claim):
    return (claim.get('occupancy') == 'released'
            and claim.get('start_intent') == 'not_started'
            and 'start_permit' not in claim
            and _pc_metadata_key(claim))


def _pc_adopt(rows, reserved):
    from agent_coop import project_pin_authority
    from agent_coop import project_pin_reservation as pin
    adoption = pin._find_row(
        rows, project_pin_authority.AXIS,
        reserved.get('authority_record_digest'))
    if adoption is None:
        return None
    observation = adoption['document']['observation']
    snapshot = observation.get('authority')
    if (observation.get('operation') != 'adopt'
            or not isinstance(snapshot, dict)
            or snapshot.get('purpose') != 'readonly_pin_only'):
        return None
    return adoption


def _pc_scope(adopt, reservation, claim):
    observation = adopt['document']['observation']
    snapshot = observation['authority']
    reserved = reservation['document']['observation']
    context = reserved.get('goal_context')
    if not isinstance(context, dict):
        return False
    receiver = snapshot.get('receiver_id')
    if (adopt['document'].get('source') != receiver
            or reservation['document'].get('source') != receiver):
        return False
    if (context.get('project_id') != snapshot.get('project_id')
            or context.get('binding_digest') != snapshot.get('binding_digest')
            or context.get('work_ref') != claim['work_ref']):
        return False
    if claim['work_ref'] not in (snapshot.get('work_refs') or ()):
        return False
    return reserved.get('role_instance_id') in (
        snapshot.get('role_instance_ids') or ())


def _pc_process_seen(state, claim):
    from agent_coop import project_pin_reservation as pin
    if pin._has_process_evidence(state, claim):
        return True
    rows = (state.get('data') or {}).get('lifecycle_receipts') or []
    for row in rows:
        document = row.get('document') if isinstance(row, dict) else None
        if not isinstance(document, dict) or document.get('axis') != 'project_execution':
            continue
        observation = document.get('observation') or {}
        if (observation.get('claim_id') == claim['claim_id']
                or document.get('work_ref') == claim['work_ref']):
            return True
    return False


def _pc_claim_in(state, claim_id):
    loaded = _claim_rows(state)
    if loaded is None:
        return None
    return next((row for row in loaded[1] if row['claim_id'] == claim_id), None)


def _pc_witness(state, claim, reservation, release):
    from agent_coop import project_pin_reservation as pin
    from .store_claim import _sign_claim
    before = canonical_digest(state)
    view = copy.deepcopy(state)
    target = _pc_claim_in(view, claim['claim_id'])
    if target is None:
        return False
    target.update(occupancy='held', start_intent='not_started',
                  store_revision=reservation['store_revision'])
    target.pop('start_permit', None)
    _sign_claim(target)
    document = copy.deepcopy(release['document'])
    request = {'schema': pin.REQUEST_SCHEMA,
               'idempotency_key': release['idempotency_key'], **document}
    if pin.apply_receipt(view, release['store_revision'], document, request,
                         None, store=None) is not None:
        return False
    if canonical_digest(state) != before:
        return False
    after = _pc_claim_in(view, claim['claim_id'])
    return after == claim


def _pc_pin_released(state, claim, *, checked_lifecycle_rows=None):
    from agent_coop import project_pin_reservation as pin
    if not _pc_pin_claim(claim):
        return False
    try:
        from agent_coop.store_lifecycle import _lifecycle_rows
        rows = _lifecycle_rows(state, checked_lifecycle_rows)
        releases = [row for row in rows
                    if row['document'].get('axis') == pin.AXIS
                    and row['document']['observation'].get('operation') == pin.RELEASE
                    and row['document']['observation'].get('claim_id') == claim['claim_id']]
        if len(releases) != 1:
            return False
        release = releases[0]
        observation = release['document']['observation']
        if (release['store_revision'] != claim['store_revision']
                or release['document'].get('source') != pin.CLEANUP_SOURCE
                or release['document'].get('work_ref') != claim['work_ref']
                or observation.get('epoch') != claim['epoch']):
            return False
        reservation = pin._reservation_row(
            rows, claim['idempotency_key'][len(pin.CLAIM_KEY_PREFIX):], claim)
        if reservation is None:
            return False
        reserved = reservation['document']['observation']
        if (reserved.get('authority_record_digest')
                != observation.get('authority_record_digest')
                or reservation['record_digest']
                != observation.get('reservation_record_digest')
                or reserved.get('attempt_id') != observation.get('attempt_id')
                or reserved.get('role_instance_id')
                != observation.get('role_instance_id')):
            return False
        adopt = _pc_adopt(rows, reserved)
        if adopt is None or not _pc_scope(adopt, reservation, claim):
            return False
        if not (adopt['store_revision'] < reservation['store_revision']
                < release['store_revision']):
            return False
        if _pc_process_seen(state, claim):
            return False
        return _pc_witness(state, claim, reservation, release)
    except Exception:
        return False


def _abort_release_row(state, claim, *, checked_lifecycle_rows=None):
    """只消费原 owner 完整校验的唯一 abort；普通 released 无此证据仍未知。"""
    from .store_lifecycle import _lifecycle_rows
    from .project_execution_contracts import ABORT_OPERATION
    rows = _lifecycle_rows(state, checked_lifecycle_rows)
    matches = [row for row in rows
               if row['document']['axis'] == 'project_execution'
               and row['document']['observation']['operation'] == ABORT_OPERATION
               and row['document']['observation']['claim_id'] == claim['claim_id']]
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError('abort_release_ambiguous')
    release = matches[0]
    if (release['store_revision'] != claim['store_revision']
            or release['document']['work_ref'] != claim['work_ref']):
        raise ValueError('abort_release_identity_mismatch')
    return release


def _abort_authorized(state, release, request, work_spec):
    """复核已签历史 abort 的准确新 op 授权/预像，不以当前 Gate 重执旧绑定。"""
    from . import work_dispatch as dispatch, project_execution as execution
    from .project_execution_contracts import ABORT_OPERATION
    obs = release['document']['observation']
    authority = dispatch._load_authority(obs['authority_ref'])
    dispatch._load_source_use(obs['source_use_ref'], obs['authority_ref'],
                              authority, ABORT_OPERATION)
    grant = dispatch._load_grant(obs['grant_ref'], obs['authority_ref'],
                                 obs['source_use_ref'], authority)
    return (authority['project_id'] == work_spec['project_id']
            and authority['binding_digest']
            == work_spec['execution_root_ref']['binding_digest']
            and grant['expected_revision'] == release['store_revision'] - 1
            and grant['expected_config_digest'] == state['config_digest']
            and grant['request_preimage'] == execution._abort_preimage(request))


def _abort_claim_witness(state, claim, release, reserve, request, *,
                         checked_lifecycle_rows=None):
    """重构准确原 held claim，再沿原 abort 归约复算释放后字节；不造 stop。"""
    from . import formal_pin_exit, project_execution as execution
    if release['document']['observation']['reason'] == formal_pin_exit.REASON:
        formal_pin_exit.require_retired(
            state, claim, release, request,
            checked_lifecycle_rows=checked_lifecycle_rows)
        return True
    from .store_claim import _sign_claim
    held = copy.deepcopy(claim)
    held.update(occupancy='held', store_revision=reserve['store_revision'])
    _sign_claim(held)
    view = {'data': {'claims': [held]}}
    obs = release['document']['observation']
    execution._abort_claim(view, obs, request, reserve)
    before = canonical_digest(state)
    execution._release_not_started_claim(
        view, held, obs, reserve, release['store_revision'])
    if held != claim or canonical_digest(state) != before:
        return False
    from . import work_dispatch
    from .store_lifecycle import _lifecycle_rows
    work_dispatch._require_no_execution_effects(
        state['data'], _lifecycle_rows(state, checked_lifecycle_rows),
        {claim['work_ref']}, 'abort_release_effected',
        exact_subject={'claim_id': claim['claim_id'], 'attempt_id': obs['attempt_id']},
        state=state, checked_lifecycle_rows=checked_lifecycle_rows)
    return True


def _execution_abort_released(state, claim, *, checked_lifecycle_rows=None):
    """True 为准确 abort，False 为坏/矛盾证据，None 为无 abort，沿原 native 配对。"""
    if _c4_reserve(claim) is not True:
        return None
    try:
        from . import project_execution as execution, project_execution_read as reader
        from . import project_execution_contracts as contracts
        release = _abort_release_row(state, claim, checked_lifecycle_rows=checked_lifecycle_rows)
        if release is None:
            return None
        if (claim.get('occupancy') != 'released'
                or claim.get('start_intent') != 'not_started'
                or 'start_permit' in claim):
            return False
        obs = release['document']['observation']
        request = {'schema': contracts.EXECUTION_SCHEMA,
                   'idempotency_key': release['idempotency_key'], **release['document']}
        work = reader.validated(obs['work_spec_ref'], contracts.validate_work_spec,
                                'work_spec_invalid')
        registration = execution._registration(state, obs['registration_record_digest'])
        execution._verify_mode(None, state, registration)
        execution._registration_contains_spec(registration, obs['work_spec_ref'],
                                               work['work_ref'])
        reserve = execution._abort_reserved(state, obs, work, request)
        reader.signed_envelope(reserve)
        execution._check_chain(state, request, None, work)
        if not (registration['store_revision'] < reserve['store_revision']
                < release['store_revision'] <= state['revision']):
            return False
        return (_abort_authorized(state, release, request, work)
                and _abort_claim_witness(
                    state, claim, release, reserve, request,
                    checked_lifecycle_rows=checked_lifecycle_rows))
    except Exception:
        return False  # 读取原件失败、坏 shape 或身份不符均不解锁 writer。
