import copy
import json

from agent_coop.authority_guard import ConfigError
from agent_coop.store import canonical_digest
from agent_coop import project_execution_contracts as contracts


AUTHORITY_SCHEMA = 'project-execution-authority/1'
SOURCE_USE_SCHEMA = 'Root-project-execution-source-use/1'
SOURCE_USE_DECISION = 'ADMIT_EXACT_PROJECT_EXECUTION'
GRANT_SCHEMA = 'Root-project-execution-mode-grant/1'
GRANT_DECISION = 'AUTHORIZE_EXACT_PROJECT_EXECUTION_MODE'
OPERATIONS = frozenset({
    'register', 'reserve', 'issue_pin', 'permit', 'start', 'observe', 'stop',
    'reconcile', 'release', 'recover_prestart',
    contracts.DELIVERY_RECOVERY_OPERATION,
    contracts.VERIFICATION_RECOVERY_OPERATION,
    contracts.RETRY_VERIFICATION_OPERATION,
    contracts.ABORT_OPERATION, contracts.AMEND_OPERATION,
    contracts.SETTINGS_SUCCESSOR_OPERATION})
AUTHORITY_KEYS = frozenset({
    'schema', 'root', 'project_id', 'binding_digest', 'origin_authority_ref',
    'author_id', 'receiver_id', 'controller_id', 'controller_binding', 'purpose'})
SOURCE_USE_KEYS = frozenset({
    'schema', 'decision', 'receiver_id', 'origin_authority_ref', 'authority_ref',
    'source_head', 'source_refs', 'code_reception_ref', 'allowed_operations'})
GRANT_KEYS = frozenset({
    'schema', 'decision', 'receiver_id', 'origin_authority_ref', 'authority_ref',
    'source_use_ref', 'expected_config_digest', 'expected_revision',
    'request_preimage', 'scope_review_refs'})
PROOF_KEYS = frozenset({
    'subject_digest', 'controller_id', 'actor_id', 'scope_complete',
    'issuer_authority_ref', 'origin_authority_ref', 'source_use_ref', 'grant_ref'})
SUBJECT_KEYS = frozenset({
    'axis', 'root', 'project_id', 'binding_digest', 'operation', 'revision',
    'config_digest', 'request_digest', 'origin_authority_ref', 'authority_ref',
    'source_use_ref', 'grant_ref', 'request_preimage'})


def _reject_constant(value):
    raise ValueError('non-finite number rejected')


def _no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key rejected')
        result[key] = value
    return result


def _loads(data):
    return json.loads(data, parse_constant=_reject_constant,
                      object_pairs_hook=_no_duplicates)


def _read_json(ref):
    from agent_coop import resource_policy
    return _loads(resource_policy.read_ref(contracts._ref(ref)))


def _read_verified(ref):
    from agent_coop import resource_policy
    resource_policy.read_ref(contracts._ref(ref))


def _load_authority(ref):
    from agent_coop import work_dispatch as owner
    anchor = contracts._ref(ref)
    document = owner._read_json(anchor)
    contracts._mapping(document, AUTHORITY_KEYS)
    if document['schema'] != AUTHORITY_SCHEMA:
        raise ConfigError('schema_unknown')
    if document['purpose'] != 'bounded_project_execution':
        raise ConfigError('type_invalid')
    origin = contracts._ref(document['origin_authority_ref'])
    controller = contracts._code(document['controller_binding'])
    author = contracts._text(document['author_id'])
    receiver = contracts._text(document['receiver_id'])
    if author == receiver:
        raise ConfigError('authority_not_independent')
    owner._read_verified({'path': controller['path'], 'sha256': controller['sha256']})
    return {'root': contracts._text(document['root'], contracts._MAX_PATH),
            'project_id': contracts._text(document['project_id']),
            'binding_digest': contracts._digest(document['binding_digest']),
            'origin_authority_ref': origin, 'author_id': author,
            'receiver_id': receiver,
            'controller_id': contracts._text(document['controller_id']),
            'controller_binding': controller}


def _load_source_use(ref, authority_ref, authority, operation):
    from agent_coop import work_dispatch as owner
    anchor = contracts._ref(ref)
    document = owner._read_json(anchor)
    contracts._mapping(document, SOURCE_USE_KEYS)
    if (document['schema'] != SOURCE_USE_SCHEMA
            or document['decision'] != SOURCE_USE_DECISION):
        raise ConfigError('schema_unknown')
    if contracts._text(document['receiver_id']) != authority['receiver_id']:
        raise ConfigError('source_use_receiver_mismatch')
    if contracts._ref(document['authority_ref']) != authority_ref:
        raise ConfigError('source_use_authority_mismatch')
    if contracts._ref(document['origin_authority_ref']) != authority['origin_authority_ref']:
        raise ConfigError('origin_authority_mismatch')
    allowed = document['allowed_operations']
    if (not isinstance(allowed, list) or len(set(allowed)) != len(allowed)
            or any(item not in OPERATIONS for item in allowed)):
        raise ConfigError('type_invalid')
    if operation not in allowed:
        raise ConfigError('operation_not_admitted')
    contracts._text(document['source_head'])
    source_refs = contracts._refs(document['source_refs'])
    if not source_refs:
        raise ConfigError('type_invalid')
    for item in source_refs:
        owner._read_verified(item)
    owner._read_verified(document['code_reception_ref'])
    return {'source_use_ref': anchor, 'allowed_operations': list(allowed),
            'source_refs': source_refs,
            'code_reception_ref': contracts._ref(document['code_reception_ref'])}


def _load_grant(ref, authority_ref, source_use_ref, authority):
    from agent_coop import work_dispatch as owner
    anchor = contracts._ref(ref)
    document = owner._read_json(anchor)
    contracts._mapping(document, GRANT_KEYS)
    if (document['schema'] != GRANT_SCHEMA
            or document['decision'] != GRANT_DECISION):
        raise ConfigError('schema_unknown')
    if contracts._text(document['receiver_id']) != authority['receiver_id']:
        raise ConfigError('grant_receiver_mismatch')
    if contracts._ref(document['authority_ref']) != authority_ref:
        raise ConfigError('grant_authority_mismatch')
    if contracts._ref(document['source_use_ref']) != source_use_ref:
        raise ConfigError('grant_source_use_mismatch')
    if contracts._ref(document['origin_authority_ref']) != authority['origin_authority_ref']:
        raise ConfigError('origin_authority_mismatch')
    contracts._digest(document['expected_config_digest'])
    contracts._revision(document['expected_revision'])
    preimage = document['request_preimage']
    if not isinstance(preimage, dict):
        raise ConfigError('type_invalid')
    reviews = document['scope_review_refs']
    if not isinstance(reviews, list) or not reviews:
        raise ConfigError('type_invalid')
    for review in reviews:
        owner._read_verified({'path': contracts._ref(review)['path'],
                              'sha256': contracts._ref(review)['sha256']})
    return {'grant_ref': anchor,
            'expected_config_digest': document['expected_config_digest'],
            'expected_revision': document['expected_revision'],
            'request_preimage': copy.deepcopy(preimage)}


def _verify_proof(proof, subject, authority, source_use_ref, grant_ref):
    """证明闭集与主体/authority/source-use/grant 逐项复核；绝不接受 caller 布尔。"""
    if not isinstance(proof, dict) or set(proof) != PROOF_KEYS:
        raise ConfigError('controller_proof_shape')
    if proof['subject_digest'] != canonical_digest(subject):
        raise ConfigError('controller_subject_digest')
    if proof['controller_id'] != authority['controller_id']:
        raise ConfigError('controller_identity')
    if proof['actor_id'] != authority['receiver_id']:
        raise ConfigError('controller_actor')
    if proof['scope_complete'] is not True:
        raise ConfigError('controller_scope_incomplete')
    if contracts._ref(proof['issuer_authority_ref']) != contracts._ref(
            subject['authority_ref']):
        raise ConfigError('controller_issuer')
    if contracts._ref(proof['origin_authority_ref']) != authority['origin_authority_ref']:
        raise ConfigError('controller_origin')
    if contracts._ref(proof['source_use_ref']) != contracts._ref(source_use_ref):
        raise ConfigError('controller_source_use')
    if contracts._ref(proof['grant_ref']) != contracts._ref(grant_ref):
        raise ConfigError('controller_grant')
    return copy.deepcopy(proof)


def _require_goal(store, state, goal_context, spec):
    from agent_coop import goal_authorization
    if not goal_authorization.ever_enforced(state):
        return
    if goal_context.get('action') != 'dispatch':
        raise ConfigError('goal_context_mismatch')
    context = copy.deepcopy(goal_context)
    context['work_ref'] = spec['work_ref']
    context['action'] = 'dispatch'
    # 逐 spec 用自身真实写集：绝不以空表冒充作者写集，也不把作者写集传给只读子席。
    context['write_paths'] = copy.deepcopy(spec['write_paths'])
    goal_authorization.require_action(store, state, context)


def _registration_preimage(request):
    preimage = copy.deepcopy(request)
    observation = preimage.get('observation')
    if not isinstance(observation, dict):
        raise ConfigError('type_invalid')
    observation.pop('grant_ref', None)
    return preimage


def _read_spec(ref):
    from agent_coop import work_dispatch as owner
    return contracts.validate_work_spec(owner._read_json(ref))


def _validated_batch(work_ref, refs, authority):
    """完整验证有限集合：项目/绑定/唯一 step 全通过才返回，任一不符即整批拒绝。"""
    from agent_coop import work_dispatch as owner
    specs, steps, project = [], set(), None
    for ref in refs:
        spec = owner._read_spec(ref)
        if project is None:
            project = spec['project_id']
        elif spec['project_id'] != project:
            raise ConfigError('project_mismatch')
        if spec['work_ref'] in steps:
            raise ConfigError('work_step_conflict')
        steps.add(spec['work_ref'])
        if spec['execution_root_ref']['binding_digest'] != authority['binding_digest']:
            raise ConfigError('execution_root_mismatch')
        specs.append(spec)
    if work_ref != 'project:' + project + ':execution':
        raise ConfigError('work_ref_mismatch')
    return specs


def _child_map(specs):
    """整批内存构造 child→parent map：父须 review_control、子须 model、唯一父、无环。"""
    by_ref = {}
    for spec in specs:
        if spec['work_ref'] in by_ref:
            raise ConfigError('work_step_conflict')
        by_ref[spec['work_ref']] = spec
    child_parent = {}
    for spec in specs:
        if spec['execution_kind'] != 'review_control':
            continue
        for child in spec['review_children']:
            work = child['work_ref']
            if work == spec['work_ref']:
                raise ConfigError('child_self_reference')
            target = by_ref.get(work)
            if target is None or target['execution_kind'] != 'model':
                raise ConfigError('child_not_model')
            if work in child_parent:
                raise ConfigError('child_multiple_parents')
            if target['role_instance_id'] != child['role_instance_id']:
                raise ConfigError('child_role_mismatch')
            if target['write_paths']:
                raise ConfigError('child_write_paths')
            if set(target['required_categories']) != set(contracts.REVIEW_CATEGORIES):
                raise ConfigError('child_category_mismatch')
            child_parent[work] = spec['work_ref']
    for start in child_parent:
        seen, node = set(), start
        while node in child_parent:
            if node in seen:
                raise ConfigError('child_cycle')
            seen.add(node)
            node = child_parent[node]
    for spec in specs:
        if (spec['work_ref'] not in child_parent and spec['execution_kind'] == 'model'
                and set(spec['required_categories']) != set(contracts.AUTHOR_CATEGORIES)):
            raise ConfigError('root_model_category_mismatch')
    return child_parent
