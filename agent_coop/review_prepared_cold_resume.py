"""Cold prepared-review continuation and per-invocation verification reuse."""

import copy
import json
from types import ModuleType

from agent_coop.authority_guard import ConfigError
from agent_coop.paths import canonical_absolute


def _owner():
    from agent_coop import review_prepared_recovery
    return review_prepared_recovery


class _SingleCallVerificationMemo:
    def __init__(self):
        self._json = {}
        self._authority = {}
        self._source_use = {}
        self._composition = {}

    @staticmethod
    def _ref(ref):
        return canonical_absolute(ref['path']), ref['sha256']

    @staticmethod
    def _get(cache, key, load):
        if key not in cache:
            cache[key] = copy.deepcopy(load())
        return copy.deepcopy(cache[key])

    def read_json(self, ref):
        from agent_coop import work_dispatch
        return self._get(self._json, self._ref(ref), lambda: work_dispatch._read_json(ref))

    def load_authority(self, ref):
        from agent_coop import work_dispatch
        return self._get(self._authority, self._ref(ref),
                         lambda: work_dispatch._load_authority(ref))

    def load_source_use(self, source_use_ref, authority_ref, authority, operation):
        from agent_coop import work_dispatch
        key = self._ref(source_use_ref) + self._ref(authority_ref) + (operation,)
        return self._get(self._source_use, key, lambda: work_dispatch._load_source_use(
            source_use_ref, authority_ref, authority, operation))

    def validate_composition(self, store, state, source_use_ref, runner_callable):
        from agent_coop import project_prestart_evidence as composition, resource_policy
        rb = resource_policy.controller_binding(runner_callable)
        key = (canonical_absolute(store.root),
               json.dumps((state.get('config') or {}).get('goal_authority_ref'), sort_keys=True),
               *self._ref(source_use_ref), rb['path'], rb['sha256'], rb['code_sha256'])
        return self._get(self._composition, key, lambda: composition.validate_composition(
            store, state, source_use_ref, runner_callable))


def _require_consume_root(store, state, request, observation, override, begin=None, memo=None):
    from agent_coop import project_prestart_evidence as prestart, work_dispatch
    owner = _owner()
    authority_ref = observation['authority_ref']
    authority = (memo.load_authority(authority_ref) if memo else
                 work_dispatch._load_authority(authority_ref))
    if canonical_absolute(authority['root']) != canonical_absolute(store.root):
        raise ConfigError('prepared_review_source')
    source_ref = observation['source_use_ref']
    loaded = (memo.load_source_use(source_ref, authority_ref, authority, 'recover_prestart')
              if memo else work_dispatch._load_source_use(
                  source_ref, authority_ref, authority, 'recover_prestart'))
    document = memo.read_json(source_ref) if memo else work_dispatch._read_json(source_ref)
    prestart.validate_code_reception(document['code_reception_ref'], authority['receiver_id'],
                                    document['source_head'])
    begin = owner._begin_binding() if begin is None else begin
    for name, binding in (('override', override), ('begin', begin)):
        target = canonical_absolute(binding['path'])
        matches = [item for item in loaded['source_refs']
                   if canonical_absolute(item['path']) == target
                   and item['sha256'] == binding['sha256']]
        if len(matches) != 1:
            raise ConfigError('prepared_review_' + name + '_source')
    grant = work_dispatch._load_grant(observation['grant_ref'], authority_ref, source_ref, authority)
    preimage = copy.deepcopy(request)
    preimage['observation'].pop('grant_ref', None)
    if (grant.get('expected_config_digest') != state.get('config_digest')
            or grant.get('request_preimage') != preimage):
        raise ConfigError('prepared_review_grant')
    return begin


def _current_consume(state, work_ref):
    from agent_coop import project_execution_read as reader
    owner = _owner()
    revision = owner.evidence._failed_revision(state, work_ref)
    rows = []
    for row in reader.project_rows(state, 'recover_prestart'):
        document = reader.document(row)
        obs = document.get('observation') or {}
        if (document.get('work_ref') == work_ref and obs.get('recovery_kind') == owner.KIND
                and obs.get('action') == 'consume' and obs.get('failed_revision') == revision):
            rows.append(row)
    if len(rows) != 1:
        raise ConfigError('prepared_review_consume_ambiguous')
    return reader.signed_envelope(rows[0])


def _historical_pair(store, state, row, predecessor, memo=None):
    from agent_coop import project_execution_read as reader, work_dispatch, runner
    from agent_coop import project_prestart_evidence as composition, resource_policy
    from agent_coop.store import canonical_digest
    owner = _owner()
    request = owner._request(row)
    obs = request['observation']
    authorize = reader.signed_envelope(reader.by_digest(state, obs['previous_recovery_digest']))
    first = owner._request(authorize)
    if (first['work_ref'] != request['work_ref'] or first['observation'].get('action') != 'authorize'
            or first['observation'].get('recovery_kind') != owner.KIND
            or not authorize['store_revision'] < row['store_revision'] <= state['revision']):
        raise ConfigError('prepared_review_authorize')
    owner._same_consume(obs, first['observation'], authorize['record_digest'])
    owner._recovery()._check_frame(request, first)
    if request['idempotency_key'] != owner.CONSUME_KEY + authorize['record_digest']:
        raise ConfigError('prepared_review_consume_key')
    for signed, original in ((authorize, first), (row, request)):
        observation = original['observation']
        source_ref = observation['source_use_ref']
        source = memo.read_json(source_ref) if memo else work_dispatch._read_json(source_ref)
        owner._member(source, resource_policy.controller_binding(predecessor._override_binding))
        if signed['request_digest'] != canonical_digest(original):
            raise ConfigError('prepared_review_request_digest')
        owner._require_consume_root(store, state, original, observation,
                                    predecessor._override_binding(), predecessor._begin_binding(),
                                    memo=memo)
        authority = (memo.load_authority(observation['authority_ref']) if memo else
                     work_dispatch._load_authority(observation['authority_ref']))
        grant = work_dispatch._load_grant(observation['grant_ref'],
            observation['authority_ref'], source_ref, authority)
        if grant['expected_revision'] != signed['store_revision'] - 1:
            raise ConfigError('prepared_review_grant')
        callable_ = runner.registered_runtime().Runner._run_locked
        if memo:
            memo.validate_composition(store, state, source_ref, callable_)
        else:
            composition.validate_composition(store, state, source_ref, callable_)
    return request


def _member(source, binding):
    from agent_coop import resource_policy
    matches = [ref for ref in source.get('source_refs') or []
               if canonical_absolute(ref['path']) == canonical_absolute(binding['path'])
               and ref['sha256'] == binding['sha256']]
    if len(matches) != 1:
        raise ConfigError('prepared_review_continuation_source')
    resource_policy.read_ref(matches[0])


def _running_context(store, state, row, source_use_ref, predecessor, memo=None):
    from agent_coop import work_dispatch, runner, project_execution, goal_authorization
    from agent_coop import project_prestart_evidence as composition, resource_policy
    owner = _owner()
    if source_use_ref is None or not isinstance(predecessor, ModuleType):
        raise ConfigError('prepared_review_cold_binding_required')
    request = owner._historical_pair(store, state, row, predecessor, memo=memo)
    work = request['work_ref']
    entry = next((item for item in state['steps'] if 'step:' + item['name'] == work), None)
    if (entry is None or entry['status'] != 'running' or state.get('current_step') != work[5:]
            or owner._current_consume(state, work)['record_digest'] != row['record_digest']):
        raise ConfigError('prepared_review_stage')
    obs = request['observation']
    authority = (memo.load_authority(obs['authority_ref']) if memo else
                 work_dispatch._load_authority(obs['authority_ref']))
    source = (memo.load_source_use(source_use_ref, obs['authority_ref'], authority, 'recover_prestart')
              if memo else work_dispatch._load_source_use(
                  source_use_ref, obs['authority_ref'], authority, 'recover_prestart'))
    if memo:
        memo.validate_composition(store, state, source_use_ref, runner.Runner._run_locked)
    else:
        composition.validate_composition(store, state, source_use_ref, runner.Runner._run_locked)
    for binding in (owner._override_binding(), owner._begin_binding(),
                    resource_policy.controller_binding(predecessor._override_binding),
                    resource_policy.controller_binding(runner.registered_runtime().Runner._run_locked)):
        owner._member(source, binding)
    project_execution.require_current_mode(store, state, work)
    if goal_authorization.ever_enforced(state):
        goal_authorization.require_action(store, state, obs['goal_context'])
    proof = owner.evidence.read(obs['evidence_ref'])
    owner.evidence.entries(store, state, work, proof)
    registered = work_dispatch.read_registered_work(store, state, work)
    return {'request': request, 'proof': proof, 'registered': registered,
            'consume': row, 'recovery_kind': owner.KIND,
            'policy': memo.read_json(registered['pipeline_policy_ref']) if memo else
                      work_dispatch._read_json(registered['pipeline_policy_ref'])}


def _attach_running(drive, row, source_use_ref, predecessor):
    from agent_coop import resource_policy
    owner = _owner()
    store = drive.store
    state = store.read()
    memo = _SingleCallVerificationMemo()
    context = owner._running_context(store, state, row, source_use_ref, predecessor, memo=memo)
    work = context['request']['work_ref']
    original = drive.handlers.get(work[5:])
    if not isinstance(original, owner._BaseReviewControlHandler):
        raise ConfigError('prepared_review_handler')
    expected = context['registered']['work_spec']['handler_ref']
    if resource_policy.controller_binding(original) != expected:
        raise ConfigError('prepared_review_adapter')
    handler = owner.PreparedReviewContinuationHandler(original._provider,
        row['record_digest'], max_workers=original._max_workers)
    if resource_policy.controller_binding(handler) != expected:
        raise ConfigError('prepared_review_adapter')
    binding = owner._Binding(store, store.root, work, row['record_digest'], context['proof'],
        handler, expected, owner._override_binding(), owner._begin_binding(), source_use_ref, predecessor)
    store._prepared_recovery_binding = binding
    drive.handlers[work[5:]] = handler
    return handler


def resume_context(store, state, work_ref, *, runner_callable):
    from agent_coop import resource_policy, runner
    owner = _owner()
    memo = _SingleCallVerificationMemo()
    binding = getattr(store, '_prepared_recovery_binding', None)
    if (not isinstance(binding, owner._Binding) or binding.store is not store
            or binding.work_ref != work_ref or binding.root != store.root):
        raise ConfigError('prepared_review_cold_binding_required')
    row = owner._current_consume(state, work_ref)
    if row['record_digest'] != binding.consume_record_digest:
        raise ConfigError('prepared_review_binding')
    context = owner._running_context(store, state, row, binding.continuation_source_use_ref,
                                     binding.predecessor, memo=memo)
    owner._adapter(store, state, binding)
    if resource_policy.controller_binding(runner_callable) != resource_policy.controller_binding(
            runner.Runner._run_locked):
        raise ConfigError('prepared_review_runner')
    context['handler'] = binding.handler
    return context


def attach_prepared_handler(runner, consume_record_digest, *, source_use_ref=None, predecessor=None):
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import resource_policy, work_dispatch
    owner = _owner()
    store = runner.store
    state = store.read()
    digest = contracts._digest(consume_record_digest)
    row = owner._consume_row(state, digest)
    request = owner._request(row)
    work_ref = request['work_ref']
    step = work_ref[len('step:'):]
    entry = next((item for item in state.get('steps') or [] if item.get('name') == step), None)
    if entry is not None and entry.get('status') == 'running':
        return owner._attach_running(runner, row, source_use_ref, predecessor)
    original = runner.handlers.get(step)
    if (not isinstance(original, owner._BaseReviewControlHandler)
            or isinstance(original, owner.PreparedReviewContinuationHandler)):
        raise ConfigError('prepared_review_handler')
    registered = work_dispatch.read_registered_work(store, state, work_ref)
    if registered['work_spec'].get('execution_kind') != 'review_control':
        raise ConfigError('prepared_review_parent')
    expected = registered['work_spec'].get('handler_ref')
    if resource_policy.controller_binding(original) != expected:
        raise ConfigError('prepared_review_adapter')
    proof = owner.evidence.validate(store, state, request, request['observation'])
    handler = owner.PreparedReviewContinuationHandler(
        original._provider, digest, max_workers=original._max_workers)
    if type(handler) is not owner.PreparedReviewContinuationHandler:
        raise ConfigError('prepared_review_adapter')
    adapter = resource_policy.controller_binding(handler)
    if adapter != expected:
        raise ConfigError('prepared_review_adapter')
    override = owner._override_binding()
    begin = owner._require_consume_root(store, state, request, request['observation'], override)
    binding = owner._Binding(store, store.root, work_ref, digest, proof, handler, adapter, override, begin)
    runner.handlers[step] = handler
    store._prepared_recovery_binding = binding
    return handler
