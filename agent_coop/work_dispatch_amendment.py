"""Apply append-only work registration amendments."""
from agent_coop.authority_guard import ConfigError
from agent_coop.store import canonical_digest
from agent_coop.paths import canonical_absolute
from agent_coop import project_execution_contracts as contracts


def _wd():
    import importlib
    return importlib.import_module('agent_coop.work_dispatch')


def _amend_replacements(store, state, observation, authority, leaves):
    owner = _wd()
    replacements = {}
    for item in observation['successors']:
        work = item['work_ref']
        leaf = leaves.get(work)
        if leaf is None:
            raise ConfigError('amend_unknown_work')
        if leaf['record_digest'] != item['previous_registration_record_digest']:
            raise ConfigError('amend_predecessor_not_leaf')
        if leaf['spec_ref'] != item['previous_work_spec_ref']:
            raise ConfigError('amend_predecessor_spec_mismatch')
        previous = owner._read_spec(item['previous_work_spec_ref'])
        successor = owner._read_spec(item['successor_work_spec_ref'])
        contracts.validate_amendment_specs(previous, successor)
        if successor['execution_root_ref']['binding_digest'] != authority['binding_digest']:
            raise ConfigError('execution_root_mismatch')
        owner._guard_amend_item(store, state, work, item, successor, leaf['policy_ref'],
                                observation['pipeline_policy_ref'])
        owner._require_goal(store, state, observation['goal_context'], successor)
        replacements[work] = successor
    return replacements


def _apply_amendment(store, state, next_revision, document, request, controller_check):
    owner = _wd()
    observation = document['observation']
    from agent_coop import resource_policy
    authority = owner._load_authority(observation['authority_ref'])
    if canonical_absolute(store.root) != canonical_absolute(authority['root']):
        raise ConfigError('authority_root_mismatch')
    if resource_policy.controller_binding(controller_check) != authority['controller_binding']:
        raise ConfigError('controller_binding_drift')
    owner._load_source_use(observation['source_use_ref'], observation['authority_ref'],
                           authority, contracts.AMEND_OPERATION)
    owner._read_json(observation['pipeline_policy_ref'])
    goal_context = observation['goal_context']
    if goal_context['action'] != 'dispatch':
        raise ConfigError('goal_context_mismatch')
    leaves = owner._chain_leaves(state)
    owner._require_policy_target(leaves, observation)
    replacements = _amend_replacements(store, state, observation, authority, leaves)
    combined = [replacements.get(work) or owner._read_spec(leaf['spec_ref'])
                for work, leaf in leaves.items()]
    project = None
    for spec in combined:
        if project is None:
            project = spec['project_id']
        elif spec['project_id'] != project:
            raise ConfigError('project_mismatch')
    owner._child_map(combined)
    from agent_coop import project_settings
    project_settings.require_settings(state, list(replacements.values()))
    subject = {
        'axis': owner.AXIS, 'root': canonical_absolute(store.root),
        'project_id': project, 'binding_digest': authority['binding_digest'],
        'operation': contracts.AMEND_OPERATION,
        'revision': state['revision'], 'config_digest': state['config_digest'],
        'request_digest': canonical_digest(request),
        'origin_authority_ref': authority['origin_authority_ref'],
        'authority_ref': observation['authority_ref'],
        'source_use_ref': observation['source_use_ref'],
        'grant_ref': observation['grant_ref'],
        'request_preimage': owner._amendment_preimage(request)}
    proof = controller_check(owner.AXIS, subject)
    owner._verify_proof(proof, subject, authority, observation['source_use_ref'],
                        observation['grant_ref'])
