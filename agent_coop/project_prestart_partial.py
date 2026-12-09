"""partial 承接分支 owner：三席选择闭集与 S/Q/SUP 原件逐值核验。

只处理 review_control_partial_stopped：父身份与登记/失败/未知 exitNone、
review_children 闭集、reuse/successor/fresh 唯一模式、S tuple、Q1 native stop。
SUP 新提案无旧效果；常量与共享原语在 ``project_prestart_evidence`` 动态取用。
"""
from agent_coop.authority_guard import ConfigError


def _partial_identity(store, state, request, observation, proof):
    """partial 父身份：原 registered review_control、登记/失败110/未知95 与根域全等。"""
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_execution_read as reader, work_dispatch
    from agent_coop.paths import canonical_absolute
    config = state.get('config') or {}
    if canonical_absolute(contracts._text(proof['root'])) != canonical_absolute(store.root):
        raise ConfigError('recovery_proof_root')
    if (proof['store_identity'] != config.get('store_identity')
            or proof['config_digest'] != state.get('config_digest')):
        raise ConfigError('recovery_proof_config')
    registered = work_dispatch.read_registered_work(store, state, request['work_ref'])
    parent = registered['work_spec']
    if parent.get('execution_kind') != 'review_control':
        raise ConfigError('recovery_proof_identity')
    if (proof['project_id'] != parent['project_id']
            or proof['binding_digest']
            != parent['execution_root_ref']['binding_digest']):
        raise ConfigError('recovery_proof_binding')
    if proof['work_ref'] != request['work_ref']:
        raise ConfigError('recovery_proof_identity')
    if (proof['registration_record_digest']
            != observation['registration_record_digest']
            or proof['registration_record_digest']
            != registered['registration_record']['record_digest']):
        raise ConfigError('recovery_proof_chain')
    if (contracts._revision(proof['failed_revision'])
            != observation['failed_revision']
            or proof['unknown_record_digest']
            != observation['unknown_record_digest']):
        raise ConfigError('recovery_proof_failure')
    contracts._digest(proof['previous_consumed_recovery_digest'])
    unknown = reader.document(
        reader.by_digest(state, observation['unknown_record_digest']))
    if (unknown.get('axis') != 'process'
            or (unknown.get('observation') or {}).get('exit_code') is not None
            or unknown.get('work_ref') != request['work_ref']):
        raise ConfigError('recovery_proof_unknown')
    return parent


def _partial_children(store, state, request, observation, proof):
    """S 复用/Q2 后继/SUP 新提案：父闭集唯一、席对齐、无多缺重或分叉。"""
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_prestart_evidence as evidence
    contracts._mapping(proof['successor'], evidence.PARTIAL_SUCCESSOR_KEYS)
    contracts._mapping(proof['supervision_plan'], evidence.PARTIAL_SUPERVISION_KEYS)
    selections = proof['selections']
    if not isinstance(selections, list) or len(selections) != 3:
        raise ConfigError('recovery_partial_selection_count')
    parent = _partial_identity(store, state, request, observation, proof)
    expected = {child['work_ref']: child['role_instance_id']
                for child in parent['review_children']}
    by_ref, modes = {}, {}
    for sel in selections:
        contracts._mapping(sel, evidence.PARTIAL_SELECTION_KEYS)
        ref = contracts._text(sel['work_ref'])
        if ref in by_ref:
            raise ConfigError('recovery_partial_selection_duplicate')
        by_ref[ref] = sel
        mode, seat = sel['mode'], sel['seat_kind']
        if mode not in ('reuse', 'successor', 'fresh'):
            raise ConfigError('recovery_partial_mode')
        if seat not in ('content', 'supervision'):
            raise ConfigError('recovery_partial_seat')
        modes[mode] = modes.get(mode, 0) + 1
    if set(by_ref) != set(expected):
        raise ConfigError('recovery_partial_selection_group')
    for ref, sel in by_ref.items():
        if sel['role_instance_id'] != expected[ref]:
            raise ConfigError('recovery_partial_role')
    if any(count != 1 for count in modes.values()) or len(modes) != 3:
        raise ConfigError('recovery_partial_mode_unique')
    reuse = next(sel for sel in selections if sel['mode'] == 'reuse')
    successor = next(sel for sel in selections if sel['mode'] == 'successor')
    fresh = next(sel for sel in selections if sel['mode'] == 'fresh')
    if (reuse['seat_kind'], successor['seat_kind'], fresh['seat_kind']) != (
            'content', 'content', 'supervision'):
        raise ConfigError('recovery_partial_seat_role')
    if (proof['successor']['work_ref'] != successor['work_ref']
            or proof['supervision_plan']['work_ref'] != fresh['work_ref']):
        raise ConfigError('recovery_partial_plan_binding')
    return reuse, successor, fresh


def _partial_reuse(state, sel):
    """S 原件：signed terminal/opinion 与所选 permit/start/claim/epoch/stop 同 tuple。"""
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_execution_read as reader, reconciliation
    from agent_coop import project_prestart_evidence as evidence
    data = state.get('data') or {}
    terminal = [row for row in data.get('typed_terminals') or []
                if isinstance(row, dict)
                and row.get('record_digest') == sel['terminal_record_digest']]
    if len(terminal) != 1:
        raise ConfigError('recovery_partial_reuse_terminal')
    term_row = terminal[0]
    evidence._signed_row(term_row, 'recovery_partial_reuse_terminal')
    document = term_row.get('document') or {}
    opinion = [row for row in data.get('typed_opinions') or []
               if isinstance(row, dict)
               and row.get('record_digest') == sel['opinion_record_digest']]
    if len(opinion) != 1:
        raise ConfigError('recovery_partial_reuse_opinion')
    opinion_row = opinion[0]
    evidence._signed_row(opinion_row, 'recovery_partial_reuse_opinion')
    epoch = contracts._revision(sel['epoch'])
    context = reader.permit_context(
        None, state, sel['permit_record_digest'], True)
    manifest = context['launch_manifest']
    if (context['work_ref'] != sel['work_ref']
            or context['attempt_id'] != sel['attempt_id']
            or context['claim_id'] != sel['claim_id']
            or context['epoch'] != epoch
            or context['start_record_digest'] != sel['start_record_digest']
            or context['work_spec'].get('role_instance_id')
            != sel['role_instance_id']
            or document.get('work_ref') != sel['work_ref']
            or document.get('attempt_id') != sel['attempt_id']
            or document.get('session_id') != manifest.get('session_id')
            or document.get('execution_receipt_digest')
            != sel['stop_record_digest']):
        raise ConfigError('recovery_partial_reuse_tuple')
    start = reader.document(reader.execution_op(
        state, context['start_record_digest'], 'start'))['observation']
    if start.get('claim_id') != sel['claim_id'] or start.get('epoch') != epoch:
        raise ConfigError('recovery_partial_reuse_chain')
    actor = contracts._text(document.get('actor_id'))
    session = contracts._text(document.get('session_id'))
    attempt = contracts._text(document.get('attempt_id'))
    if (opinion_row.get('work_ref') != sel['work_ref']
            or opinion_row.get('opinion_kind') != sel['seat_kind']
            or opinion_row.get('opinion_id') != f'opinion:{session}:{attempt}'
            or opinion_row.get('actor_id') != actor
            or opinion_row.get('session_id') != session
            or opinion_row.get('attempt_id') != attempt
            or opinion_row.get('execution_receipt_digest')
            != sel['stop_record_digest']):
        raise ConfigError('recovery_partial_reuse_opinion_tuple')
    claim = reader.claim(state, sel['claim_id'])
    if (claim.get('work_ref') != sel['work_ref'] or claim.get('epoch') != epoch
            or claim.get('occupancy') != 'released'):
        raise ConfigError('recovery_partial_reuse_claim')
    if not reconciliation.qualified_release_pair(state, claim):
        raise ConfigError('recovery_partial_reuse_qualified')
    stop = reader.document(reader.by_digest(state, sel['stop_record_digest']))[
        'observation']
    release = reader.document(reader.by_digest(
        state, sel['release_record_digest']))['observation']
    if (stop.get('operation') not in ('stop', 'reconcile')
            or stop.get('claim_id') != sel['claim_id']
            or release.get('operation') != 'release'
            or release.get('claim_id') != sel['claim_id']):
        raise ConfigError('recovery_partial_reuse_settlement')


def _partial_successor(state, sel, successor):
    """Q1 native-only：node stop 经 reconciliation/native_stop，release 经已释放 claim。

    mode=successor 的既有 selection 语义（不扩键）：
      stop_record_digest = reconciliation stop nested record_digest（非 C4 stop LC）；
      release_record_digest = released claim record_digest（非 C4 release LC）。
    permit/start/attempt/claim/epoch/work 同链，原生 producer/PID creation/exit1 与
    spawn/stop 配对；未知活进程、错 claim/epoch/permit/attempt 或伪 C4 LC 一律拒绝。
    """
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_execution_read as reader, reconciliation
    if (successor['work_ref'] != sel['work_ref']
            or successor['role_instance_id'] != sel['role_instance_id']):
        raise ConfigError('recovery_partial_successor_binding')
    attempt = contracts._text(successor['attempt_id'])
    contracts._text(successor['session_id'])
    contracts._text(successor['log_dir'], contracts._MAX_PATH)
    contracts._text(successor['cwd'], contracts._MAX_PATH)
    contracts._text(successor['profile_target'])
    if attempt == sel['attempt_id']:
        raise ConfigError('recovery_partial_successor_attempt')
    epoch = contracts._revision(sel['epoch'])
    context = reader.permit_context(
        None, state, sel['permit_record_digest'], True)
    if (context['work_spec'].get('work_ref') != sel['work_ref']
            or context['claim_id'] != sel['claim_id']
            or context['epoch'] != epoch
            or context['attempt_id'] != sel['attempt_id']
            or context['start_record_digest'] != sel['start_record_digest']):
        raise ConfigError('recovery_partial_q1_chain')
    claim = reader.claim(state, sel['claim_id'])
    if (claim.get('work_ref') != sel['work_ref'] or claim.get('epoch') != epoch
            or claim.get('occupancy') != 'released'
            or claim.get('record_digest') != sel['release_record_digest']):
        raise ConfigError('recovery_partial_q1_release')
    loaded = reconciliation._registry(state)
    if loaded is None:
        raise ConfigError('recovery_partial_q1_native')
    row = next((item for item in loaded[1]
                if item.get('claim_id') == sel['claim_id']), None)
    if (row is None or row.get('occupancy') != 'released'
            or row.get('spawn') is None or row.get('stop') is None):
        raise ConfigError('recovery_partial_q1_native')
    digest = contracts._digest(sel['stop_record_digest'])
    if row['stop'].get('record_digest') != digest:
        raise ConfigError('recovery_partial_q1_native')
    native = reader.native_stop(state, digest)
    observation = native.get('observation') or {}
    if (observation.get('exit_code') != 1
            or observation.get('creation_time_status') != 'observed'
            or observation.get('pid') in (None, 'unknown')
            or observation.get('pid_creation_time') in (None, 'unknown')
            or native.get('stop_status') != 'writer_stopped'
            or native.get('producer') != row['spawn'].get('producer')):
        raise ConfigError('recovery_partial_q1_exit')
    if any(row['spawn']['observation'].get(key) != observation.get(key)
           for key in ('pid', 'pid_creation_time')):
        raise ConfigError('recovery_partial_q1_native')


def _partial_fresh(state, sel, plan):
    """SUP 新提案：无旧效果，身份与提案逐值对齐。"""
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_execution_read as reader
    if (plan['work_ref'] != sel['work_ref']
            or plan['role_instance_id'] != sel['role_instance_id']):
        raise ConfigError('recovery_partial_supervision_binding')
    contracts._text(plan['attempt_id'])
    contracts._text(plan['session_id'])
    contracts._text(plan['log_dir'], contracts._MAX_PATH)
    contracts._text(plan['cwd'], contracts._MAX_PATH)
    for row in reader.project_rows(state, 'permit'):
        if reader.document(row).get('work_ref') == sel['work_ref']:
            raise ConfigError('recovery_partial_supervision_exists')


def _partial_refs(proof):
    """逐 Ref 原件 SHA：原快照/组合/构造源/来源/输入/producer。"""
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_prestart_evidence as evidence
    for ref in (proof['original_result_ref'], proof['composition_ref'],
                proof['successor']['manifest_construction_source_ref'],
                proof['supervision_plan']['manifest_construction_source_ref']):
        evidence.verified_ref(ref)
    for group in (proof['source_refs'], proof['input_refs']):
        if not isinstance(group, list) or not group:
            raise ConfigError('recovery_proof_refs')
        for item in group:
            evidence.verified_ref(item)
    producer = contracts._code(proof['producer_binding'])
    evidence.verified_ref({'path': producer['path'], 'sha256': producer['sha256']})
    contracts._text(proof['attestor_id'])


def _validate_partial_proof(store, state, request, observation, proof):
    """partial 26 键 trust 正文：承接旧 100、S/Q/SUP 选择、边界/主体/Ref/双内容+SUP。"""
    from agent_coop import project_execution_contracts as contracts
    from agent_coop import project_prestart_evidence as evidence
    from agent_coop.store import canonical_digest
    contracts._mapping(proof, evidence.PARTIAL_KEYS)
    if (proof['schema'] != evidence.PROOF_SCHEMA
            or proof['proof_kind'] != evidence.PARTIAL_PROOF_KIND):
        raise ConfigError('recovery_proof_kind')
    if (proof['boundary'] != evidence.PARTIAL_BOUNDARY
            or proof['conclusion'] != evidence.PARTIAL_CONCLUSION):
        raise ConfigError('recovery_proof_boundary')
    body = {key: value for key, value in proof.items()
            if key not in ('subject_digest', 'review_refs', 'supervision_ref')}
    if contracts._digest(proof['subject_digest']) != canonical_digest(body):
        raise ConfigError('recovery_proof_subject')
    reuse, successor, fresh = _partial_children(
        store, state, request, observation, proof)
    _partial_refs(proof)
    _partial_reuse(state, reuse)
    _partial_successor(state, successor, proof['successor'])
    _partial_fresh(state, fresh, proof['supervision_plan'])
    evidence._validate_reviews(proof, evidence.PARTIAL_DECISION)
    return proof
