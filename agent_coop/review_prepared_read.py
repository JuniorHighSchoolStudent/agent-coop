"""Prepared/unspawned review group 只读证据 owner：``review-prepared-unspawned-proof/1``。

范围：从现真实 accepted registration/reserve/claim/formal pin/permit/start 及 SUP 登记
TemplateRef 精确构造六键 proof，并沿两档只读校验：``capture``/``validate`` 用严格资格
（content 全 prepared 或全 fresh、SUP 未 reserve；已有 held 严格未启动且无 native/stop/typed）；
``entries`` 供 adapter 复用同一 proof 身份，允许自身已合法执行后的 spawn/stop/typed，
但逐值仍从现真实 permit/reserve/claim/start 重算，绝不取 latest 另挑新 attempt。
不写 Store、不执行模型、不 reserve/pin/permit/start、不自签 Root、不复制 contracts DTO。
"""

import copy

from agent_coop.authority_guard import ConfigError

PROOF_SCHEMA = 'review-prepared-unspawned-proof/1'
PROOF_KEYS = frozenset({
    'schema', 'parent_work_ref', 'registration_record_digest',
    'failed_revision', 'unknown_record_digest', 'children'})
PREPARED_KEYS = frozenset({
    'mode', 'work_ref', 'work_spec_ref', 'registration_record_digest',
    'reservation_record_digest', 'claim_id', 'epoch',
    'expected_claim_record_digest', 'attempt_id', 'session_id',
    'launch_manifest_ref', 'pin_record_digest', 'permit_record_digest',
    'start_record_digest'})
FRESH_KEYS = frozenset({'mode', 'work_ref', 'work_spec_ref'})
_STRICT_KEYS = PREPARED_KEYS - {'expected_claim_record_digest'}


def _closed(value, keys, code):
    if not isinstance(value, dict) or set(value) != keys:
        raise ConfigError(code)
    return value


def _ref(value):
    from agent_coop import project_execution_contracts as contracts
    return contracts._ref(value)


def read(ref):
    """按 FileRef 严格读取 proof 文件（逐字节 SHA 校验）；不执行其内容。"""
    from agent_coop import work_dispatch
    return work_dispatch._read_json(ref)


def _document(row):
    from agent_coop import project_execution_read as reader
    return reader.document(row)


def _entry(state, work_ref):
    step = work_ref[len('step:'):] if isinstance(work_ref, str) else None
    return next((item for item in state.get('steps') or []
                 if item.get('name') == step), None)


def _failed_revision(state, work_ref):
    entry = _entry(state, work_ref)
    revision = entry.get('terminal_revision') if isinstance(entry, dict) else None
    if isinstance(revision, bool) or type(revision) is not int:
        raise ConfigError('prepared_review_failed_revision')
    return revision


def _unknown_digest(state, work_ref, failed_revision):
    from agent_coop import project_execution_read as reader
    matches = []
    for row in reader.envelopes(state):
        document = row.get('document') if isinstance(row, dict) else None
        if not isinstance(document, dict):
            continue
        observation = document.get('observation')
        if (document.get('axis') == 'process'
                and document.get('work_ref') == work_ref
                and isinstance(observation, dict)
                and observation.get('exit_code') is None
                and type(row.get('store_revision')) is int
                and failed_revision < row['store_revision'] <= state['revision']):
            matches.append(row)
    if len(matches) != 1:
        raise ConfigError('prepared_review_unknown_unproven')
    unknown = reader.signed_envelope(matches[0])
    if unknown.get('store_revision', -1) <= failed_revision:
        raise ConfigError('prepared_review_unknown_unproven')
    return unknown['record_digest']


def _parent(store, state, parent_work_ref):
    from agent_coop import project_execution_read as reader, work_dispatch
    from agent_coop.pipeline_acceptance_contracts import review_slots_by_work_ref
    registered = work_dispatch.read_registered_work(store, state, parent_work_ref)
    spec = registered['work_spec']
    if spec.get('execution_kind') != 'review_control':
        raise ConfigError('prepared_review_parent')
    policy = reader.read_json_ref(registered['pipeline_policy_ref'])
    return registered, spec, review_slots_by_work_ref(policy)


def _only_row(state, operation, work_ref):
    from agent_coop import project_execution_read as reader
    rows = [row for row in reader.project_rows(state, operation)
            if _document(row).get('work_ref') == work_ref]
    if len(rows) != 1:
        raise ConfigError('prepared_review_' + operation)
    return rows[0]


def _row_work_ref(row, key):
    """按实际 owner 表示取事实 work_ref：typed 顶层与 document 都在则须一致。"""
    if not isinstance(row, dict):
        return None
    top = row.get('work_ref')
    document = row.get('document')
    nested = document.get('work_ref') if isinstance(document, dict) else None
    if top is not None and nested is not None and top != nested:
        raise ConfigError('prepared_review_typed_conflict')
    return top if top is not None else nested


def _prepared_identity(store, state, registration, registration_digest,
                       permit_digest):
    """从现真实 permit/reserve/manifest/claim/start 派生 14 键中除 expected 外全部值。"""
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_execution_read as reader
    context = reader.permit_context(store, state, permit_digest, True)
    permit = reader.execution_op(state, permit_digest, 'permit')
    observation = _document(permit)['observation']
    reserve = reader.execution_op(
        state, observation['reservation_record_digest'], 'reserve')
    reserved = _document(reserve)['observation']
    if (reserved.get('registration_record_digest') != registration_digest
            or context['work_spec'].get('work_ref') != context['work_ref']):
        raise ConfigError('prepared_review_registration')
    pin = observation.get('pin_digest')
    if pin is None:
        raise ConfigError('prepared_review_pin')
    pin_row = reader.find_pin(state, contracts._digest(pin))
    provenance = pin_row.get('dispatch_provenance') or {}
    if (pin_row.get('attempt_id') != reserved['attempt_id']
            or provenance.get('claim_id') != observation['claim_id']
            or provenance.get('lease_epoch') != observation['epoch']):
        raise ConfigError('prepared_review_pin')
    reader.require_review_resolved(
        store, state, context['work_spec'], registration)
    return {
        'mode': 'prepared', 'work_ref': context['work_ref'],
        'work_spec_ref': _ref(reserved['work_spec_ref']),
        'registration_record_digest': registration_digest,
        'reservation_record_digest': observation['reservation_record_digest'],
        'claim_id': observation['claim_id'], 'epoch': observation['epoch'],
        'attempt_id': reserved['attempt_id'],
        'session_id': context['launch_manifest']['session_id'],
        'launch_manifest_ref': _ref(observation['launch_manifest_ref']),
        'pin_record_digest': contracts._digest(pin),
        'permit_record_digest': permit_digest,
        'start_record_digest': context['start_record_digest']}


def _no_effects(state, work_ref, claim_id):
    from agent_coop import project_execution_read as reader, reconciliation
    for operation in ('stop', 'reconcile', 'release'):
        if any(_document(row).get('work_ref') == work_ref
               for row in reader.project_rows(state, operation)):
            raise ConfigError('prepared_review_effect')
    data = state.get('data') or {}
    for key in ('typed_terminals', 'typed_opinions'):
        for row in data.get(key) or []:
            if _row_work_ref(row, key) == work_ref:
                raise ConfigError('prepared_review_effect')
    loaded = reconciliation._registry(state)
    if loaded is None:
        raise ConfigError('prepared_review_registry')
    if any(row.get('claim_id') == claim_id for row in loaded[1]):
        raise ConfigError('prepared_review_effect')


def _strict_prepared(store, state, registration, registration_digest, child):
    from agent_coop import project_execution_read as reader
    work_ref = child['work_ref']
    permit = _only_row(state, 'permit', work_ref)
    identity = _prepared_identity(
        store, state, registration, registration_digest, permit['record_digest'])
    reserve = _only_row(state, 'reserve', work_ref)
    if reserve['record_digest'] != identity['reservation_record_digest']:
        raise ConfigError('prepared_review_reserve')
    claim = reader.claim(state, identity['claim_id'])
    if (claim.get('occupancy') != 'held'
            or claim.get('start_intent') != 'not_started'
            or 'start_permit' in claim
            or claim.get('epoch') != identity['epoch']
            or claim.get('work_ref') != work_ref):
        raise ConfigError('prepared_review_claim')
    if claim.get('request_digest') != reserve.get('request_digest'):
        raise ConfigError('prepared_review_claim')
    _no_effects(state, work_ref, identity['claim_id'])
    identity['expected_claim_record_digest'] = claim['record_digest']
    return identity


def _pin_seen(state, work_ref):
    data = state.get('data') or {}
    pins = (data.get('deployment_state') or {}).get('attempt_pins') or []
    for pin in pins:
        if isinstance(pin, dict) and (
                pin.get('work_ref_or_package_id') == work_ref
                or pin.get('work_ref') == work_ref):
            return True
    return False


def _strict_fresh(state, child, registered):
    from agent_coop import project_execution_read as reader, reconciliation
    work_ref = child['work_ref']
    if (registered['work_spec'].get('role_instance_id') != child.get('role_instance_id')
            or registered['work_spec'].get('write_paths')):
        raise ConfigError('prepared_review_fresh_identity')
    for operation in ('reserve', 'permit', 'start', 'stop', 'reconcile', 'release'):
        if any(_document(row).get('work_ref') == work_ref
               for row in reader.project_rows(state, operation)):
            raise ConfigError('prepared_review_fresh_effect')
    data = state.get('data') or {}
    if any(isinstance(row, dict) and row.get('work_ref') == work_ref
           for row in data.get('claims') or []):
        raise ConfigError('prepared_review_fresh_claim')
    for key in ('typed_terminals', 'typed_opinions'):
        for row in data.get(key) or []:
            if _row_work_ref(row, key) == work_ref:
                raise ConfigError('prepared_review_fresh_effect')
    loaded = reconciliation._registry(state)
    if loaded is None:
        raise ConfigError('prepared_review_registry')
    if any(row.get('work_ref') == work_ref for row in loaded[1]):
        raise ConfigError('prepared_review_fresh_effect')
    if _pin_seen(state, work_ref):
        raise ConfigError('prepared_review_fresh_effect')
    return {'mode': 'fresh', 'work_ref': work_ref,
            'work_spec_ref': _ref(registered['work_spec_ref'])}


def _child(store, state, registration, registration_digest, slot, child):
    from agent_coop import work_dispatch
    kind = slot.get('kind')
    from agent_coop import project_execution_read as reader
    reserved = any(_document(row).get('work_ref') == child['work_ref']
                   for row in reader.project_rows(state, 'reserve'))
    if kind == 'content' and reserved:
        return _strict_prepared(
            store, state, registration, registration_digest, child)
    if kind in ('content', 'supervision'):
        registered = work_dispatch.read_registered_work(store, state, child['work_ref'])
        return _strict_fresh(state, child, registered)
    raise ConfigError('prepared_review_slot')


def _content_modes(children, slots):
    """每席严格举证后允许 prepared/fresh 混合；坏准备不得降级为 fresh。"""
    modes = {child.get('mode') for child in children
             if slots.get(child.get('work_ref'), {}).get('kind') == 'content'}
    if not modes or not modes <= {'prepared', 'fresh'}:
        raise ConfigError('prepared_review_content_modes')


def _expected_proof(store, state, parent_work_ref):
    registered, spec, slots = _parent(store, state, parent_work_ref)
    registration = registered['registration_record']
    registration_digest = registration['record_digest']
    failed = _failed_revision(state, parent_work_ref)
    unknown = _unknown_digest(state, parent_work_ref, failed)
    children = []
    for child in spec.get('review_children') or []:
        slot = slots.get(child['work_ref'])
        if (slot is None
                or slot.get('profile_role') != child.get('role_instance_id')):
            raise ConfigError('prepared_review_seat')
        children.append(_child(
            store, state, registration, registration_digest, slot, child))
    _content_modes(children, slots)
    prepared = {child['claim_id'] for child in children
                if child.get('mode') == 'prepared'}
    held = {row.get('claim_id') for row in (state.get('data') or {}).get('claims') or []
            if isinstance(row, dict) and row.get('occupancy') == 'held'}
    if held != prepared:
        raise ConfigError('prepared_review_foreign_held')
    return {'schema': PROOF_SCHEMA, 'parent_work_ref': parent_work_ref,
            'registration_record_digest': registration_digest,
            'failed_revision': failed, 'unknown_record_digest': unknown,
            'children': children}


def capture(store, parent_work_ref):
    """只读资格提案：按现真实 group 全量构造六键 proof；无批准、不写 Store。"""
    if not isinstance(parent_work_ref, str) or not parent_work_ref.startswith('step:'):
        raise ConfigError('prepared_review_parent')
    return _expected_proof(store, store.read(), parent_work_ref)


def validate(store, state, request, observation):
    """authorize/consume 共用严格资格：proof 必须等于现真实重算，且 observation 绑定。"""
    from agent_coop.store import canonical_digest
    proof = _closed(
        read(observation['evidence_ref']), PROOF_KEYS, 'prepared_review_proof_shape')
    work_ref = request['work_ref']
    if proof['schema'] != PROOF_SCHEMA or proof['parent_work_ref'] != work_ref:
        raise ConfigError('prepared_review_proof')
    expected = _expected_proof(store, state, work_ref)
    if canonical_digest(proof) != canonical_digest(expected):
        raise ConfigError('prepared_review_proof_drift')
    for key in ('registration_record_digest', 'failed_revision',
                'unknown_record_digest'):
        if observation.get(key) != proof[key]:
            raise ConfigError('prepared_review_proof_binding')
    return copy.deepcopy(expected)


def _ordered_children(value, spec):
    if not isinstance(value, list):
        raise ConfigError('prepared_review_children')
    expected = spec.get('review_children') or []
    by_ref = {}
    for child in value:
        if not isinstance(child, dict) or not isinstance(child.get('work_ref'), str):
            raise ConfigError('prepared_review_children')
        if child['work_ref'] in by_ref:
            raise ConfigError('prepared_review_children')
        by_ref[child['work_ref']] = child
    if set(by_ref) != {child['work_ref'] for child in expected}:
        raise ConfigError('prepared_review_children')
    return [by_ref[child['work_ref']] for child in expected]


def entries(store, state, work_ref, proof):
    """adapter 复用：沿同一 proof 身份重算现真实条目；允许自身已合法执行后的效果。"""
    from agent_coop import work_dispatch
    _closed(proof, PROOF_KEYS, 'prepared_review_proof_shape')
    registered, spec, slots = _parent(store, state, work_ref)
    registration = registered['registration_record']
    if (proof['schema'] != PROOF_SCHEMA
            or proof['parent_work_ref'] != work_ref
            or proof['registration_record_digest'] != registration['record_digest']):
        raise ConfigError('prepared_review_proof')
    if proof['failed_revision'] != _failed_revision(state, work_ref):
        raise ConfigError('prepared_review_proof_drift')
    if proof['unknown_record_digest'] != _unknown_digest(
            state, work_ref, proof['failed_revision']):
        raise ConfigError('prepared_review_proof_drift')
    result = {}
    roles = {child.get('work_ref'): child.get('role_instance_id')
             for child in spec.get('review_children') or []
             if isinstance(child, dict)}
    children = _ordered_children(proof['children'], spec)
    _content_modes(children, slots)
    for child in children:
        work = child['work_ref']
        role = roles.get(work)
        slot = slots.get(work)
        if role is None or slot is None or slot.get('profile_role') != role:
            raise ConfigError('prepared_review_seat')
        registered_child = work_dispatch.read_registered_work(store, state, work)
        if registered_child['work_spec'].get('role_instance_id') != role:
            raise ConfigError('prepared_review_seat')
        kind = slot.get('kind')
        if kind == 'content' and child.get('mode') == 'prepared':
            _closed(child, PREPARED_KEYS, 'prepared_review_entry')
            identity = _prepared_identity(
                store, state, registration, registration['record_digest'],
                child['permit_record_digest'])
            for key in _STRICT_KEYS:
                if child[key] != identity[key]:
                    raise ConfigError('prepared_review_entry_drift')
            if child['mode'] != 'prepared':
                raise ConfigError('prepared_review_entry')
            result[work] = (child, identity)
        elif kind in ('content', 'supervision') and child.get('mode') == 'fresh':
            _closed(child, FRESH_KEYS, 'prepared_review_fresh')
            if (child['mode'] != 'fresh'
                    or child['work_spec_ref']
                    != _ref(registered_child['work_spec_ref'])):
                raise ConfigError('prepared_review_fresh')
            result[work] = (child, None)
        else:
            raise ConfigError('prepared_review_slot')
    return result


__all__ = [
    'PROOF_SCHEMA', 'PROOF_KEYS', 'PREPARED_KEYS', 'FRESH_KEYS',
    'read', 'capture', 'validate', 'entries']
