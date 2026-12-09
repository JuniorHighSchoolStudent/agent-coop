"""Store 受管边界守卫与受管变更事务：递归拒绝 payload 中的受管字段与 schema、
受管写入分类、attempt-pin 签发请求的形状校验，以及原子签发事务。
Store 仅保留薄门面。"""

import copy
import sqlite3

from agent_coop.authority_guard import ConfigError


def _managed_snapshot_factory():
    token = object()

    class _ManagedSnapshot(dict):
        __slots__ = ()

        def __init__(self, value, *, token_arg=None):
            if token_arg is not token:
                raise TypeError('managed snapshot token required')
            dict.__init__(self, value)

    def build(value):
        return _ManagedSnapshot(value, token_arg=token)

    return build


_build_managed_snapshot = _managed_snapshot_factory()


MANAGED_PARENT_KEYS = frozenset({
    'resource_reclaims',
    'deployment_state', 'attempt_registry', 'selection_decisions',
    'attempt_pins', 'attempt_pin_issuances', 'stage_workspace_bindings',
    'stage_execution_states', 'stage_execution_current',
    'stage_io_runtime_write_observations',
    'immutable_documents', 'acceptance_evidence', 'project_bindings',
    'capability_evidence', 'availability_observations',
    'manual_dispatch_records', 'product_selector_failures', 'release_events',
    'activation_current', 'pcp3_selection_activation',
    'admitted_binding_bundle', 'admitted_binding_bundles',
    'global_config_revisions', 'project_role_spec_revisions',
    'assignment_revisions', 'latest', 'lifecycle_receipts',
    'typed_terminals', 'typed_opinions', 'claims', 'reconciliation_observations',
    'store_identity', 'c1_binding_authority_ref', 'goal_authority_ref',
})

MANAGED_SCHEMAS = frozenset({
    'resource-intent/1', 'resource-result/1', 'resource-review-adapter/1',
    'attempt-pin/2', 'attempt-pin-issuance/1', 'stage-workspace-binding/1',
    'selection-decision/1', 'stage-execution-state/1',
    'stage-execution-current/1', 'stage-io-runtime-write-observation/1',
    'immutable-document-registry/1', 'immutable-document-record/1',
    'acceptance-evidence-store-record/1', 'acceptance-evidence/1',
    'project-binding-store-record/1', 'project-binding/1',
    'capability-evidence-store-record/1', 'capability-evidence-record/1',
    'availability-observation-store-record/1', 'availability-observation/1',
    'manual-dispatch-store-record/1', 'manual-dispatch-record/1',
    'product-selector-failure-store-record/1', 'product-selector-failure/1',
    'release-event/1', 'activation-current/1',
    'pcp3-selection-activation/1', 'admitted-binding-bundle/1',
    'c1-bind-plan/1', 'c1-bind-authority/1', 'c1-bind-dry-run/1',
    'c1-bind-execution-authority/1', 'c1-bind-intent/1',
    'c1-bind-receipt/1', 'admitted-binding-readback/1',
    'global-config-revision/1', 'project-role-spec-revision/1',
    'assignment-revision/1', 'attempt-pin-context/1',
    'managed-write-classification/1', 'release-prepare-request/1',
    'release-activate-request/1', 'release-rollback-request/1',
    'project-bind-request/1', 'acceptance-evidence-request/1',
    'capability-evidence-request/1', 'probe-append-request/1',
    'manual-dispatch-request/1', 'product-selector-failure-request/1',
    'lifecycle-receipt-request/1', 'lifecycle-receipt-store-record/1',
    'roadmap-binding-request/1',
    'roadmap-binding-successor-request/1',
    'typed-terminal-store-record/1', 'typed-terminal-request/1',
    'typed-opinion-request/1', 'typed-opinion-store-record/1',
    'claim/1', 'claim-commit-request/1',
    'reconciliation-observation/1', 'reconciliation-spawn/1', 'reconciliation-stop/1',
    'reconciliation-spawn-request/1', 'reconciliation-stop-request/1',
    'claim-successor-request/1', 'owned-process-observation/1',
    'goal-authorization-request/1', 'goal-scope/1', 'goal-user-intent/1',
    'goal-authority/1', 'Root-goal-source-use-grant/1',
    'Root-goal-operation-grant/1',
    'project-binding-successor-request/1',
    'project-binding-successor-store-record/1',
})

ATTEMPT_PIN_ISSUE_REQUEST_SCHEMA = 'attempt-pin-issue-request/1'
ATTEMPT_PIN_ISSUE_REQUEST_KEYS = (
    'schema', 'idempotency_key', 'project_id', 'attempt_id',
    'binding_digest', 'role_instance_id', 'subject_kind',
    'work_ref_or_package_id', 'candidate_identity', 'dispatch_provenance',
    'evidence_category', 'product_selector_failure_digest',
)

ATTEMPT_PIN_ISSUANCE_SCHEMA = 'attempt-pin-issuance/1'
WRITE_RESULT_SCHEMA = 'store-managed-write-result/1'
ATTEMPT_PIN_CONTEXT_KEYS = frozenset({
    'bundle', 'trusted_observation_set', 'selection_decision', 'pin',
})
ATTEMPT_REGISTRY_KEYS = frozenset({
    'attempt_pin_issuances', 'stage_workspace_bindings',
})


class _NoWriteResult(Exception):
    """携带 no-write 精确结果的私有异常：让 _mutate 回滚并由调用侧立即捕获。"""

    def __init__(self, result):
        super().__init__('no-write result')
        self.result = result


def guard_managed_payload(payload):
    """递归遍历 dict/list/tuple，命中受管父键或受管 schema 即拒绝。"""
    _guard_node(payload)


def _guard_node(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if key in MANAGED_PARENT_KEYS:
                raise ConfigError(f'managed_field: {key}')
            if key == 'schema' and value in MANAGED_SCHEMAS:
                raise ConfigError(f'managed_schema: {value}')
            _guard_node(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            _guard_node(item)


def _require_revision_int(value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError('type_invalid')


def _classification(outcome, code, stored):
    if stored is None:
        record_digest = None
        store_revision = None
    else:
        record_digest = stored['record_digest']
        store_revision = stored['store_revision']
    return {
        'schema': 'managed-write-classification/1',
        'outcome': outcome,
        'code': code,
        'stored_record_digest': record_digest,
        'stored_store_revision': store_revision,
    }


def classify_managed_write(*, idempotency_match, identity_match,
                           request_digest, proposed_record_digest,
                           expected_revision, loaded_revision):
    """按固定顺序分类一次受管写入；纯函数，不写 Store。"""
    _require_revision_int(expected_revision)
    _require_revision_int(loaded_revision)
    if idempotency_match is not None:
        if idempotency_match['request_digest'] == request_digest:
            return _classification(
                'replay', 'idempotent_same_digest', idempotency_match)
        return _classification(
            'digest_conflict', 'digest_conflict', idempotency_match)
    if expected_revision != loaded_revision:
        return _classification(
            'revision_conflict', 'revision_conflict', None)
    if identity_match is not None:
        if identity_match['record_digest'] == proposed_record_digest:
            return _classification(
                'content_replay', 'idempotent_same_content', identity_match)
        return _classification(
            'identity_conflict', 'identity_conflict', identity_match)
    return _classification('proceed', 'proceed', None)


def validate_attempt_pin_issue_request(request):
    """先校验缺失/多余字段，再校验 schema 值；全部通过留给后续载具。"""
    if not isinstance(request, dict):
        raise ValueError('missing_field: request must be a dict')
    missing = [k for k in ATTEMPT_PIN_ISSUE_REQUEST_KEYS
               if k not in request]
    if missing:
        raise ValueError('missing_field: ' + ', '.join(missing))
    extras = sorted(k for k in request
                    if k not in ATTEMPT_PIN_ISSUE_REQUEST_KEYS)
    if extras:
        raise ValueError('unknown_field: ' + ', '.join(extras))
    if request['schema'] != ATTEMPT_PIN_ISSUE_REQUEST_SCHEMA:
        raise ValueError(
            'unknown_field: schema must be '
            + ATTEMPT_PIN_ISSUE_REQUEST_SCHEMA)


def _canonical_digest(value):
    from agent_coop.store import canonical_digest
    return canonical_digest(value)


def _validate_attempt_pin_context(context):
    if not isinstance(context, dict):
        raise ValueError('invalid_context: expected dict')
    if set(context) != ATTEMPT_PIN_CONTEXT_KEYS:
        raise ValueError('invalid_context: unexpected keys')
    decision = context['selection_decision']
    pin = context['pin']
    if not isinstance(decision, dict):
        raise ValueError('invalid_selection_decision')
    if decision.get('schema') != 'selection-decision/1':
        raise ValueError('invalid_selection_decision schema')
    if not isinstance(pin, dict):
        raise ValueError('invalid_attempt_pin')
    if pin.get('schema') != 'attempt-pin/2':
        raise ValueError('invalid_attempt_pin schema')
    if _canonical_digest(decision) != pin.get('selection_decision_digest'):
        raise ValueError('selection_decision_digest mismatch')


def _validate_carriers(data):
    """校验三个既有载具存在且类型正确；registry 只允许精确键，可为非空。"""
    if not isinstance(data, dict):
        raise ValueError('missing carrier: data')
    deployment = data.get('deployment_state')
    if not isinstance(deployment, dict):
        raise ValueError('missing carrier: deployment_state')
    if not isinstance(deployment.get('attempt_pins'), list):
        raise ValueError('invalid carrier: attempt_pins')
    registry = data.get('attempt_registry')
    if not isinstance(registry, dict) or set(registry) != ATTEMPT_REGISTRY_KEYS:
        raise ValueError('invalid carrier: attempt_registry')
    if not isinstance(registry.get('attempt_pin_issuances'), list):
        raise ValueError('invalid carrier: attempt_pin_issuances')
    decisions = data.get('selection_decisions')
    if not isinstance(decisions, list):
        raise ValueError('missing carrier: selection_decisions')
    return deployment, registry, decisions


def _carrier_views(data):
    """三既有载具全无时给临时空视图；部分缺失/坏形状仍由原校验拒绝。"""
    if not isinstance(data, dict):
        raise ValueError('missing carrier: data')
    keys = ('deployment_state', 'attempt_registry', 'selection_decisions')
    if not any(key in data for key in keys):
        return ({'attempt_pins': []},
                {'attempt_pin_issuances': [], 'stage_workspace_bindings': []},
                [], True)
    return (*_validate_carriers(data), False)


def _match_issuance(issuances, idempotency_key):
    """按 idempotency_key 精确匹配；多于一条命中时 fail closed。"""
    matches = []
    for issuance in issuances:
        if not isinstance(issuance, dict):
            raise ValueError('invalid carrier: attempt_pin_issuances')
        if issuance.get('idempotency_key') == idempotency_key:
            matches.append(issuance)
    if len(matches) > 1:
        raise ValueError('duplicate idempotency_key: attempt_pin_issuances')
    return matches[0] if matches else None


def _match_attempt_pin(pins, project_id, attempt_id):
    """按 (project_id, attempt_id) 精确匹配；非 dict 或多于一条时 fail closed。"""
    matches = []
    for pin in pins:
        if not isinstance(pin, dict):
            raise ValueError('invalid carrier: attempt_pins')
        if (pin.get('project_id') == project_id
                and pin.get('attempt_id') == attempt_id):
            matches.append(pin)
    if len(matches) > 1:
        raise ValueError('duplicate attempt identity: attempt_pins')
    return matches[0] if matches else None


def _guard_new_attempt_pin(state, deployment, issuances, request,
                           request_digest, expected_revision):
    """幂等键、revision、identity 前置；命中即 no-write，不改状态。"""
    matched = _match_issuance(issuances, request['idempotency_key'])
    if matched is not None:
        if matched['request_digest'] == request_digest:
            raise _NoWriteResult(_replay_result(matched))
        raise _NoWriteResult(
            _digest_conflict_result(
                matched, request_digest, state['revision']))
    if state['revision'] != expected_revision:
        raise _NoWriteResult(
            _write_result(
                'conflict', 'revision_conflict', None, request_digest,
                state['revision']))
    existing = _match_attempt_pin(
        deployment['attempt_pins'], request['project_id'],
        request['attempt_id'])
    if existing is not None:
        raise _NoWriteResult(
            _write_result(
                'conflict', 'identity_conflict',
                _canonical_digest(existing), request_digest,
                state['revision']))


def _decision_reevaluation_key(decision):
    if not isinstance(decision, dict):
        raise ValueError('invalid carrier: selection_decisions')
    return decision.get('consumed_observation_reevaluation_key')


def _reuse_or_append_decision(decisions, incoming):
    """同 reevaluation key 的相同 SelectionDecision 复用；digest 不同则冲突。"""
    key = _decision_reevaluation_key(incoming)
    existing = None
    for decision in decisions:
        if _decision_reevaluation_key(decision) != key:
            continue
        if existing is not None:
            raise ValueError('duplicate reevaluation key: selection_decisions')
        existing = decision
    if existing is None:
        decisions.append(incoming)
        return incoming
    if _canonical_digest(existing) == _canonical_digest(incoming):
        return existing
    raise _NoWriteResult(_write_result(
        'conflict', 'selection_decision_conflict',
        _canonical_digest(existing), None, None))


def _write_result(decision, code, item_digest, request_digest,
                  store_revision):
    return {
        'schema': WRITE_RESULT_SCHEMA,
        'decision': decision,
        'code': code,
        'collection': 'attempt_pins',
        'item_digest': item_digest,
        'request_digest': request_digest,
        'store_revision': store_revision,
    }


def _replay_result(issuance):
    return _write_result(
        'idempotent', 'idempotent_same_digest', issuance['pin_digest'],
        issuance['request_digest'], issuance['store_revision'])


def _digest_conflict_result(issuance, request_digest, store_revision):
    return _write_result(
        'conflict', 'digest_conflict', issuance['pin_digest'],
        request_digest, store_revision)


def _build_issuance(request, pin_digest, decision_digest, store_revision,
                    request_digest):
    issuance = {
        'schema': ATTEMPT_PIN_ISSUANCE_SCHEMA,
        'idempotency_key': request['idempotency_key'],
        'request_digest': request_digest,
        'pin_digest': pin_digest,
        'project_id': request['project_id'],
        'attempt_id': request['attempt_id'],
        'binding_digest': request['binding_digest'],
        'selection_decision_digest': decision_digest,
        'store_revision': store_revision,
    }
    issuance['issuance_digest'] = _canonical_digest(issuance)
    return issuance


def issue_attempt_pin_transaction(store, request, *, expected_revision,
                                  controller_check=None):
    def apply(state, next_revision):
        try:
            deployment, registry, decisions, initialized = _carrier_views(
                state.get('data'))
            request_digest = _canonical_digest(request)
            _guard_new_attempt_pin(
                state, deployment, registry['attempt_pin_issuances'],
                request, request_digest, expected_revision)
            from agent_coop import lifecycle_axes
            context, pc_context = lifecycle_axes.pin_source_context(
                store, state, request, controller_check, initialized)
            _validate_attempt_pin_context(context)
            decision = copy.deepcopy(context['selection_decision'])
            pin = copy.deepcopy(context['pin'])
            pin_digest = _canonical_digest(pin)
            try:
                stored = _reuse_or_append_decision(decisions, decision)
            except _NoWriteResult as conflict:
                conflict.result['request_digest'] = request_digest
                conflict.result['store_revision'] = state['revision']
                raise
            decision_digest = _canonical_digest(stored)
            issuance = _build_issuance(
                request, pin_digest, decision_digest, next_revision,
                request_digest)
            deployment['attempt_pins'].append(pin)
            registry['attempt_pin_issuances'].append(issuance)
            if initialized or not pc_context:
                data = state.setdefault('data', {})
                data['deployment_state'] = deployment
                data['attempt_registry'] = registry
                data['selection_decisions'] = decisions
            if pc_context:
                from agent_coop import project_pin_reservation
                exit_request = project_pin_reservation.pin_exit_request(
                    state, request, pin_digest)
                if exit_request is not None:
                    project_pin_reservation.close_after_pin(
                        store, state, next_revision, exit_request, pin_digest)
            return True, _write_result(
                'appended', 'attempt_pin_appended', pin_digest,
                request_digest, next_revision)
        except _NoWriteResult as no_write:
            return False, no_write.result

    return copy.deepcopy(store._mutate_managed(apply))


def mutate_managed_transaction(store, apply, publish=True, *, existing_only=False):
    from .resource_control import mutation_scope
    if existing_only:
        _require_existing_store(store)
    with mutation_scope(store):
        return _mutate_managed_unlocked(
            store, apply, publish, existing_only=existing_only)


def _require_existing_store(store):
    """existing_only 前置只读探测：缺库不重建、未初始化/异库不改写，仅映射固定 code。"""
    if not store.db_path.exists():
        raise ConfigError('store_missing')
    try:
        conn = store._connect(create=False)
    except sqlite3.OperationalError:
        raise ConfigError('store_missing')
    try:
        try:
            row = conn.execute(
                'SELECT snapshot FROM state WHERE id = 1').fetchone()
        except sqlite3.OperationalError:
            raise ConfigError('store_uninitialized')
    finally:
        conn.close()
    if row is None:
        raise ConfigError('store_uninitialized')


def _mutate_managed_unlocked(store, apply, publish=True, *, existing_only=False):
    """受管变更事务：dirty 时一次 revision 与一个 event 同事务提交，提交后才 publish。"""
    conn = store._connect(create=not existing_only)
    committed = False
    try:
        if not existing_only:
            store._ensure_schema(conn)
        conn.execute('BEGIN IMMEDIATE')
        try:
            state = store._load_state(conn)
        except (sqlite3.OperationalError, RuntimeError):
            if existing_only:
                raise ConfigError('store_uninitialized')
            raise
        next_revision = state['revision'] + 1
        dirty, result = apply(state, next_revision)
        if type(dirty) is bool:
            if dirty:
                state['revision'] = next_revision
                store._record(conn, state)
                conn.execute('COMMIT')
                committed = True
            else:
                conn.execute('ROLLBACK')
        else:
            raise ConfigError('type_invalid')
    except BaseException:
        store._rollback(conn)
        raise
    finally:
        conn.close()
    if committed and publish:
        try:
            store.publish()
        except BlockingIOError:
            pass  # 发布锁忙：仅受控延后，事件已落 events outbox，后续 publish 重放
    return result
