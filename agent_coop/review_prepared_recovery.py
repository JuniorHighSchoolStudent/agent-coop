"""Prepared review recovery effects and continuation handler."""

import copy

from agent_coop.authority_guard import ConfigError
from agent_coop import review_prepared_read as evidence
from agent_coop.runner import ReviewControlHandler as _BaseReviewControlHandler

KIND = 'review_control_prepared_unspawned'
CONSUME_KEY = 'project-execution:recover-prestart:consume:'


class _Binding:
    def __init__(self, store, root, work_ref, consume_record_digest, proof,
                 handler, adapter_binding, override_binding, begin_binding,
                 continuation_source_use_ref=None, predecessor=None):
        self.store = store
        self.root = root
        self.work_ref = work_ref
        self.consume_record_digest = consume_record_digest
        self.proof = proof
        self.handler = handler
        self.adapter_binding = adapter_binding
        self.override_binding = override_binding
        self.begin_binding = begin_binding
        self.continuation_source_use_ref = continuation_source_use_ref
        self.predecessor = predecessor


def _recovery():
    from agent_coop import project_execution_recovery
    return project_execution_recovery


def _request(row):
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_execution_read as reader
    return contracts.validate_execution_request({
        'schema': contracts.EXECUTION_SCHEMA,
        'idempotency_key': row['idempotency_key'], **reader.document(row)})


def _consume_row(state, digest):
    from agent_coop import project_execution_read as reader
    row = reader.by_digest(state, digest)
    document = reader.document(row)
    observation = document.get('observation') or {}
    if (document.get('axis') != 'project_execution'
            or observation.get('operation') != 'recover_prestart'
            or observation.get('recovery_kind') != KIND
            or observation.get('action') != 'consume'):
        raise ConfigError('prepared_review_consume')
    return row


def _live(store, state, work_ref, goal_context):
    from agent_coop import goal_authorization, project_execution
    _recovery()._failed_entry(state, work_ref)
    step = work_ref[len('step:'):]
    if state.get('paused'):
        raise ConfigError('prepared_review_paused')
    if (state.get('current_step') is not None or any(
            item.get('status') == 'running' for item in state.get('steps') or [])):
        raise ConfigError('prepared_review_concurrent')
    if any(item.get('status') == 'failed' and item.get('name') != step
           for item in state.get('steps') or []):
        raise ConfigError('prepared_review_failed_conflict')
    if (not isinstance(goal_context, dict) or goal_context.get('work_ref') != work_ref
            or goal_context.get('action') != 'dispatch'):
        raise ConfigError('prepared_review_goal')
    project_execution.require_current_mode(store, state, work_ref)
    if goal_authorization.ever_enforced(state):
        goal_authorization.require_action(store, state, goal_context)


def _authorize(store, state, request, observation, controller_check):
    from agent_coop import project_prestart_evidence as composition, runner
    _live(store, state, request['work_ref'], observation['goal_context'])
    evidence.validate(store, state, request, observation)
    _unknown_fact(state, request['work_ref'], observation)
    _require_consume_root(store, state, request, observation, _override_binding())
    composition.validate_composition(
        store, state, observation['source_use_ref'], runner.Runner._run_locked)
    _recovery()._verify(store, state, request, observation, controller_check, current=True)


def _same_consume(observation, authorize_observation, authorize_digest):
    if (observation.get('action') != 'consume'
            or observation.get('previous_recovery_digest') != authorize_digest
            or set(observation) != set(authorize_observation)):
        raise ConfigError('prepared_review_consume_mismatch')
    for key in authorize_observation:
        if key not in ('action', 'previous_recovery_digest', 'grant_ref'):
            if observation.get(key) != authorize_observation.get(key):
                raise ConfigError('prepared_review_consume_mismatch')


def _no_duplicate_consume(state, authorize_digest):
    from agent_coop import project_execution_read as reader
    for row in reader.project_rows(state, 'recover_prestart'):
        observation = reader.document(row)['observation']
        if (observation.get('action') == 'consume' and
                observation.get('previous_recovery_digest') == authorize_digest):
            raise ConfigError('prepared_review_already_consumed')


def _unknown_fact(state, work_ref, observation=None):
    from agent_coop import project_execution_read as reader, store_lifecycle, work_fact
    matches = [fact for fact in state.get('work_facts') or []
               if isinstance(fact, dict) and fact.get('work_ref') == work_ref
               and fact.get('semantic_key') == 'process']
    if len(matches) != 1:
        raise ConfigError('prepared_review_fact_ambiguous')
    digest = evidence._unknown_digest(state, work_ref, evidence._failed_revision(state, work_ref))
    if observation is not None and observation['unknown_record_digest'] != digest:
        raise ConfigError('prepared_review_fact_binding')
    original = reader.document(reader.signed_envelope(reader.by_digest(state, digest)))
    expected = work_fact.normalize_fact(store_lifecycle._derive_fact(original))
    fact = work_fact.normalize_fact(matches[0])
    if (fact != expected or fact['disposition'] != 'active'
            or fact.get('freshness') != 'unknown'):
        raise ConfigError('prepared_review_fact')
    return fact


def _retire_unknown(state, work_ref, observation=None):
    from agent_coop import work_fact
    fact = _unknown_fact(state, work_ref, observation)
    if observation is not None:
        for field in ('evidence_ref', 'grant_ref'):
            if observation[field] not in fact['evidence_refs']:
                fact['evidence_refs'].append(copy.deepcopy(observation[field]))
    fact['disposition'] = 'superseded'
    work_fact.apply_fact(state, fact)


def _consume(store, state, request, observation, controller_check):
    from agent_coop import project_prestart_evidence as composition, runner, stage_state
    from agent_coop.store import PausedError
    if state.get('paused'):
        raise PausedError('paused; prepared consume withheld')
    recovery = _recovery()
    authorize_row = recovery._authorize_row(state, observation['previous_recovery_digest'])
    authorize_request = recovery._reconstruct_request(authorize_row)
    authorize_observation = authorize_request['observation']
    if (authorize_observation.get('recovery_kind') != KIND
            or authorize_observation.get('action') != 'authorize'):
        raise ConfigError('prepared_review_authorize')
    _same_consume(observation, authorize_observation, authorize_row['record_digest'])
    recovery._check_frame(request, authorize_request)
    expected_key = CONSUME_KEY + authorize_row['record_digest']
    if (request.get('idempotency_key') != expected_key
            or request.get('receipt_id') != expected_key):
        raise ConfigError('prepared_review_consume_key')
    _no_duplicate_consume(state, authorize_row['record_digest'])
    work_ref = request['work_ref']
    _live(store, state, work_ref, observation['goal_context'])
    evidence.validate(store, state, authorize_request, observation)
    _unknown_fact(state, work_ref, observation)
    _require_consume_root(store, state, request, observation, _override_binding())
    composition.validate_composition(
        store, state, observation['source_use_ref'], runner.Runner._run_locked)
    recovery._verify(store, state, request, observation, controller_check)
    stage_state.transition(state, work_ref[len('step:'):], 'recover_review_prepared')
    _retire_unknown(state, work_ref, observation)


def apply_receipt(store, state, next_revision, request, controller_check):
    from agent_coop import project_execution_contracts as contracts
    normalized = contracts.validate_execution_request(request)
    observation = normalized['observation']
    if observation.get('recovery_kind') != KIND:
        raise ConfigError('prepared_review_kind')
    if observation.get('action') == 'authorize':
        _authorize(store, state, normalized, observation, controller_check)
    elif observation.get('action') == 'consume':
        _consume(store, state, normalized, observation, controller_check)
    else:
        raise ConfigError('prepared_review_action')
    return None


def _override_binding():
    from agent_coop import resource_policy
    return resource_policy.controller_binding(PreparedReviewContinuationHandler._prepare_children)


def _begin_binding():
    from agent_coop import resource_policy, store_begin
    return resource_policy.controller_binding(store_begin.begin)


def _adapter(store, state, binding):
    from agent_coop import resource_policy, work_dispatch
    if type(binding.handler) is not PreparedReviewContinuationHandler:
        raise ConfigError('prepared_review_adapter')
    registered = work_dispatch.read_registered_work(store, state, binding.work_ref)
    actual = resource_policy.controller_binding(binding.handler)
    if (actual != registered['work_spec'].get('handler_ref')
            or actual != binding.adapter_binding or _override_binding() != binding.override_binding):
        raise ConfigError('prepared_review_adapter')
    if _begin_binding() != binding.begin_binding:
        raise ConfigError('prepared_review_begin_binding')


def begin_context(store, state, step, goal_context):
    from agent_coop import goal_authorization, project_execution
    from agent_coop.paths import canonical_absolute
    binding = getattr(store, '_prepared_recovery_binding', None)
    if binding is None:
        return None
    if not isinstance(binding, _Binding) or binding.store is not store:
        raise ConfigError('prepared_review_binding')
    work_ref = 'step:' + step
    if binding.work_ref != work_ref:
        return None
    if canonical_absolute(binding.root) != canonical_absolute(store.root):
        raise ConfigError('prepared_review_binding')
    row = _consume_row(state, binding.consume_record_digest)
    request = _request(row)
    if request['work_ref'] != work_ref:
        raise ConfigError('prepared_review_binding')
    entry = next((item for item in state.get('steps') or [] if item.get('name') == step), None)
    if entry is None or entry.get('status') != 'pending':
        raise ConfigError('prepared_review_stage')
    if (not isinstance(goal_context, dict) or goal_context.get('work_ref') != work_ref
            or goal_context.get('action') != 'dispatch'):
        raise ConfigError('prepared_review_goal')
    project_execution.require_current_mode(store, state, work_ref)
    if goal_authorization.ever_enforced(state):
        goal_authorization.require_action(store, state, goal_context)
    proof = evidence.validate(store, state, request, request['observation'])
    _adapter(store, state, binding)
    _require_consume_root(store, state, request, request['observation'], binding.override_binding)
    return {'work_ref': work_ref, 'consume_record_digest': binding.consume_record_digest,
            'proof': copy.deepcopy(proof), 'children': copy.deepcopy(proof['children']),
            'goal_context': copy.deepcopy(goal_context)}


def _gate_and_source(registered):
    from agent_coop import work_dispatch
    observation = registered['registration_record']['document']['observation']
    gate = work_dispatch.ProjectExecutionGate(observation['authority_ref'], observation['source_use_ref'])
    source = work_dispatch._load_authority(observation['authority_ref'])['receiver_id']
    return gate, source


def _reuse(store, state, registered, entry):
    from agent_coop import project_execution_read as reader, runner
    context = reader.permit_context(store, state, entry['permit_record_digest'], True)
    claim = context['claim']
    if (claim.get('claim_id') != entry['claim_id'] or claim.get('epoch') != entry['epoch']
            or claim.get('work_ref') != entry['work_ref']):
        raise runner.Hold('prepared_review_claim')
    gate, source = _gate_and_source(registered)
    return context['work_spec'], {'gate': gate, 'source': source,
                                  'permit': entry['permit_record_digest'], 'claim': claim}


class PreparedReviewContinuationHandler(_BaseReviewControlHandler):
    def __init__(self, launch_provider, consume_record_digest, *, max_workers=2):
        from agent_coop import project_execution_contracts as contracts
        super().__init__(launch_provider, max_workers=max_workers)
        self._consume_record_digest = contracts._text(consume_record_digest)

    def _prepare_children(self, store, state, registered, children):
        from agent_coop import review_prepared_read as read, runner
        row = _consume_row(state, self._consume_record_digest)
        request = _request(row)
        work_ref = request['work_ref']
        if state.get('current_step') != work_ref[len('step:'):]:
            raise runner.Hold('prepared_review_stage')
        proof = read.read(request['observation']['evidence_ref'])
        plans = read.entries(store, state, work_ref, proof)
        result, fresh = {}, []
        for child in children:
            item = plans.get(child['work_ref'])
            if item is None:
                raise runner.Hold('prepared_review_child_unproven')
            entry, _identity = item
            if entry.get('mode') == 'prepared':
                result[entry['work_ref']] = _reuse(store, state, registered, entry)
            elif entry.get('mode') == 'fresh':
                fresh.append(child)
            else:
                raise runner.Hold('prepared_review_child_unproven')
        if fresh:
            result.update(super()._prepare_children(store, state, registered, fresh))
        return result


def capture_prepared_evidence(store, parent_work_ref):
    return evidence.capture(store, parent_work_ref)


from agent_coop.review_prepared_cold_resume import (
    _require_consume_root, _current_consume, _historical_pair, _member,
    _running_context, _attach_running, resume_context, attach_prepared_handler)

__all__ = ['KIND', 'CONSUME_KEY', 'PreparedReviewContinuationHandler',
           'capture_prepared_evidence', 'apply_receipt', 'begin_context',
           'attach_prepared_handler', 'resume_context']
