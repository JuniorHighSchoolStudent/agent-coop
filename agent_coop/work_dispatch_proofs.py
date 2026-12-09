from agent_coop.authority_guard import ConfigError
from agent_coop.store import canonical_digest
from agent_coop import project_execution_contracts as contracts


_EFFECT_KEYS = ('reconciliation_observations', 'typed_terminals',
                'typed_opinions', 'typed_receipts')
_LIVE_OPERATIONS = ('permit', 'start', 'stop', 'reconcile', 'release')
_CARRIER_IDENTITY_KEYS = frozenset({
    'work_ref', 'work_ref_or_package_id', 'claim_id', 'attempt_id'})


def _claim_rows(data):
    from agent_coop import store_claim
    loaded = store_claim._claim_rows({'data': data})
    if loaded is None:
        raise ConfigError('claim_invalid')
    return loaded[1]


def _typed_rows(rows, code):
    """Effect carrier: absent is empty; any non-list/non-dict row fails closed."""
    if rows is None:
        return []
    if not isinstance(rows, list) or any(
            not isinstance(row, dict) for row in rows):
        raise ConfigError(code)
    return rows


def _carrier_identities(row, code):
    """只读 owner 的显式层：top/document、执行 observation 及 dispatch_provenance。"""
    sources = [row]
    if 'document' in row:
        if not isinstance(row['document'], dict):
            raise ConfigError(code)
        sources.append(row['document'])
    document = row.get('document', row)
    if document.get('axis') == 'project_execution':
        if not isinstance(document.get('observation'), dict):
            raise ConfigError(code)
        sources.append(document['observation'])
    identities = []
    for source in sources:
        for key in _CARRIER_IDENTITY_KEYS & set(source):
            try:
                identities.append((key, contracts._text(source[key])))
            except ConfigError as exc:
                raise ConfigError(code) from exc
        if 'dispatch_provenance' in source:
            from agent_coop import profile_launch_pin
            provenance = source['dispatch_provenance']
            if profile_launch_pin._provenance_code(
                    provenance, source.get('evidence_category')) is not None:
                raise ConfigError(code)
            if provenance['claim_id'] is not None:
                identities.append(('claim_id', provenance['claim_id']))
    if not identities:
        raise ConfigError(code)
    return identities


def _carrier_rows(rows, code):
    from agent_coop import work_dispatch as owner
    rows = owner._typed_rows(rows, code)
    for row in rows:
        owner._carrier_identities(row, code)
    return rows


def _effect_receipts(data):
    """真实 LC owner 完整复算闭集/文档/request_digest/record_digest，坏行不跳过。"""
    from agent_coop import store_lifecycle
    try:
        return store_lifecycle._load_rows({'data': data})[1]
    except (ConfigError, ValueError, TypeError) as exc:
        raise ConfigError('execution_effect_unverifiable') from exc


def _review_descendants(state, work_ref):
    """Actual review children derived from this work's hash-bound leaf spec."""
    from agent_coop import work_dispatch as owner
    leaf = owner._chain_leaves(state).get(work_ref)
    if leaf is None:
        return set()
    spec = owner._read_spec(leaf['spec_ref'])
    if spec.get('execution_kind') != 'review_control':
        return set()
    return {child['work_ref'] for child in spec.get('review_children') or []
            if isinstance(child, dict) and isinstance(child.get('work_ref'), str)}


def _aborted_claim_ids(receipts):
    result = set()
    for row in receipts:
        document = row['document']
        if document.get('axis') != 'project_execution':
            continue
        observation = document['observation']
        if observation.get('operation') == contracts.ABORT_OPERATION:
            result.add(observation.get('claim_id'))
    return result


def _work_claims(data, receipts, relevant):
    """Claims of target/descendants; held blocks and released needs an abort."""
    from agent_coop import work_dispatch as owner
    rows = [row for row in owner._claim_rows(data) if row.get('work_ref') in relevant]
    if any(row.get('occupancy') == 'held' for row in rows):
        raise ConfigError('amend_requires_abort')
    aborts = owner._aborted_claim_ids(receipts)
    for row in rows:
        if row.get('occupancy') == 'released' and row.get('claim_id') not in aborts:
            raise ConfigError('amend_abort_unproven')
    return rows


def _amend_effects(data, receipts, relevant, claim_ids, *, state=None):
    """amend 与 abort 共用完整 carrier 集合和同一个归属判据。"""
    from agent_coop import work_dispatch as owner
    owner._require_no_execution_effects(
        data, receipts, relevant, 'amend_execution_effect', state=state)


def _effect_carriers(data):
    """仅扫描既有 owner 的精确集合；不递归搜字段或把 probe LC 当作 pin。"""
    from agent_coop import work_dispatch as owner
    deployment = data.get('deployment_state')
    if deployment is not None and not isinstance(deployment, dict):
        raise ConfigError('execution_effect_unverifiable')
    pins = owner._carrier_rows(deployment.get('attempt_pins')
                               if isinstance(deployment, dict) else None, 'pin_unproven')
    registry = data.get('attempt_registry')
    if registry is not None and not isinstance(registry, dict):
        raise ConfigError('execution_effect_unverifiable')
    from agent_coop import store_transactions
    if registry is not None and set(registry) != store_transactions.ATTEMPT_REGISTRY_KEYS:
        raise ConfigError('execution_effect_unverifiable')
    issuances = owner._carrier_rows(registry.get('attempt_pin_issuances')
                                   if isinstance(registry, dict) else None,
                                   'execution_effect_unverifiable')
    for issuance in issuances:
        owner._validate_effect_issuance(issuance)
    rows = list(pins) + list(issuances)
    for key in _EFFECT_KEYS:
        rows.extend(owner._carrier_rows(data.get(key), 'execution_effect_unverifiable'))
    return pins, rows


def _validate_effect_issuance(row):
    """该 owner 尚无读取 validator；用其唯一 canonical builder 复算精确原件。"""
    from agent_coop import store_transactions
    try:
        for key in ('idempotency_key', 'project_id', 'attempt_id'):
            contracts._text(row[key])
        for key in ('binding_digest', 'pin_digest', 'selection_decision_digest',
                    'request_digest', 'issuance_digest'):
            contracts._digest(row[key])
        contracts._revision(row['store_revision'])
        rebuilt = store_transactions._build_issuance(
            row, row['pin_digest'], row['selection_decision_digest'],
            row['store_revision'], row['request_digest'])
        if rebuilt != row:
            raise ConfigError('execution_effect_unverifiable')
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigError('execution_effect_unverifiable') from exc


def _bind_effect_attempt(attempts, attempt, work, *, claim_id=None,
                         attempt_claims=None):
    attempt = contracts._text(attempt)
    if attempt in attempts and attempts[attempt] != work:
        raise ConfigError('execution_effect_unverifiable')
    attempts[attempt] = work
    if attempt_claims is not None:
        attempt_claims.setdefault(attempt, set()).add(claim_id)


def _effect_owners(data, receipts, *, attempt_claims=None):
    """attempt 仅由真正 owner 已签 claim 与已签 reserve 的 request_digest 配对派生。"""
    from agent_coop import project_execution_read as reader
    from agent_coop import work_dispatch as owner
    claims = owner._claim_rows(data)
    owners = {row['claim_id']: row['work_ref'] for row in claims}
    attempts = {}
    for claim in claims:
        if 'start_permit' in claim:
            owner._bind_effect_attempt(attempts, claim['start_permit']['attempt_id'],
                                       claim['work_ref'], claim_id=claim['claim_id'],
                                       attempt_claims=attempt_claims)
    for row in receipts:
        document = row['document']
        observation = document.get('observation')
        if (document.get('axis') != 'project_execution'
                or observation.get('operation') != 'reserve'):
            continue
        reader.signed_envelope(row)
        normalized = contracts.validate_execution_request({
            'schema': contracts.EXECUTION_SCHEMA,
            'idempotency_key': row['idempotency_key'], **document})
        if canonical_digest(normalized) != row['request_digest']:
            raise ConfigError('execution_effect_unverifiable')
        matches = [claim for claim in claims
                   if claim['request_digest'] == row['request_digest']
                   and claim['work_ref'] == document['work_ref']]
        if len(matches) != 1:
            raise ConfigError('execution_effect_unverifiable')
        owner._bind_effect_attempt(attempts, observation['attempt_id'],
                                   matches[0]['work_ref'], claim_id=matches[0]['claim_id'],
                                   attempt_claims=attempt_claims)
    return owners, attempts


def _effect_work(row, owners, attempts):
    """唯一归属谓词：未知 claim/attempt 或矛盾身份不可作为无关记录跳过。"""
    from agent_coop import work_dispatch as owner
    works = set()
    for key, value in owner._carrier_identities(row, 'execution_effect_unverifiable'):
        if key in ('work_ref', 'work_ref_or_package_id'):
            works.add(value)
        else:
            mapping = owners if key == 'claim_id' else attempts
            if value not in mapping:
                raise ConfigError('execution_effect_unverifiable')
            works.add(mapping[value])
    if len(works) != 1:
        raise ConfigError('execution_effect_unverifiable')
    return next(iter(works))


def _validate_effect_pins(pins, owners, attempts):
    from agent_coop import profile_launch_pin
    from agent_coop import work_dispatch as owner
    for pin in pins:
        if profile_launch_pin.pin_shape_code(pin) is not None:
            raise ConfigError('pin_unproven')
        # pin_value_code 的 current bundle 检查不适用于合法的历史 pin；这里只核
        # owner 的形状/provenance，归属必须落到已经复算的 claim，不自造 bundle。
        identities = owner._carrier_identities(pin, 'pin_unproven')
        claims = [value for key, value in identities if key == 'claim_id']
        if len(claims) != 1 or claims[0] not in owners:
            raise ConfigError('execution_effect_unverifiable')
        # pin 是待检查的效应，不能凭自报 attempt 建立自己的归属。
        if attempts.get(pin['attempt_id']) != owners[claims[0]]:
            raise ConfigError('execution_effect_unverifiable')


def _exact_effect_claim(subject, relevant, owners, attempts, attempt_claims):
    """可选 scope 也须由真正 reserve/claim 证明；不接受 caller 布尔或错配 tuple。"""
    contracts._mapping(subject, frozenset({'claim_id', 'attempt_id'}))
    claim = contracts._text(subject['claim_id'])
    attempt = contracts._text(subject['attempt_id'])
    if (owners.get(claim) not in relevant
            or attempts.get(attempt) != owners.get(claim)
            or attempt_claims.get(attempt) != {claim}):
        raise ConfigError('execution_effect_unverifiable')
    return claim


def _effect_matches(row, relevant, owners, attempts, exact_claim, attempt_claims):
    from agent_coop import work_dispatch as owner
    work = owner._effect_work(row, owners, attempts)
    if exact_claim is None:
        return work in relevant  # 默认工作级语义逐值保持。
    if work not in relevant:
        return False
    claims = set()
    for key, value in owner._carrier_identities(row, 'execution_effect_unverifiable'):
        if key == 'claim_id':
            claims.add(value)
        elif key == 'attempt_id':
            known = attempt_claims.get(value)
            if not known or len(known) != 1:
                raise ConfigError('execution_effect_unverifiable')
            claims.update(known)
    # 同 work 无 tuple、或同 work 的 claim/attempt 彼此错配，均不能视为后继效应。
    if len(claims) != 1:
        raise ConfigError('execution_effect_unverifiable')
    return exact_claim in claims
