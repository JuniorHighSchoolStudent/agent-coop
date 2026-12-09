"""资源独立意见的受信原件适配；不冒用typed_opinion计票/原生接入。"""
import datetime
import hashlib
import json
from operator import eq
from pathlib import Path

from . import resource_branch_review as branch_review
from . import resource_empty_dir_archive as owned_archive
from .resource_policy import authorize, for_item, optional_renewal, read_ref
from .store import canonical_digest

KEYS = frozenset(('schema source_kind phase role reviewer_id author_id verdict subject '
                  'original valid_until').split())
COPY_BOOTSTRAP = 'resource-copy-bootstrap'
BOOTSTRAP_REFS = ('code_ref', 'input_ref', 'expected_ref', 'original_ref', 'launch_ref', 'exit_ref')


def subject(state, row, phase):
    if row.get('kind') == 'branch':
        return branch_review.subject(state, row, phase)
    p = for_item(state, row)
    value = {'source_digest': canonical_digest(p['source_refs']),
            'policy_digest': canonical_digest(p), 'resource_id': row['resource_id'],
            'object_digest': row['object_digest'],
            'result_digest': row.get('result_digest') if phase == 'post' else None}
    if row.get('adoption_digest'):
        value['adoption_digest'] = row['adoption_digest']
    if row.get('kind') == 'owned_empty_dir' and phase == 'post' and row.get('archive_adoption'):
        value['adoption_digest'] = row['archive_adoption']['digest']
    bundle = optional_renewal(state, row)
    if bundle is not None:
        value.update(successor_policy_digest=bundle['policy_digest'],
                     successor_source_digest=bundle['renewal']['successor_source_digest'],
                     renewal_digest=bundle['renewal_digest'],
                     qualification_sha=bundle['qualification_sha'],
                     manifest_sha=bundle['manifest_sha'])
    return value


def verify(state, row, ref, callback=None, *, historical=False):
    document = json.loads(read_ref(ref))
    p = for_item(state, row)
    if (not isinstance(document, dict) or not KEYS <= set(document)
            or set(document) - KEYS - {'supersedes', 'resolution_ref', 'bootstrap_ref'}):
        raise ValueError('resource review adapter fields invalid')
    if (document['schema'] != 'resource-review-adapter/1'
            or document['source_kind'] not in ('manual-bootstrap', 'codex-original-adapter', COPY_BOOTSTRAP,
                                               branch_review.SOURCE_KIND)):
        raise ValueError('resource review provenance unsupported')
    phase = document['phase']
    if (not isinstance(phase, str) or phase not in ('pre', 'post')
            or not isinstance(document['role'], str)
            or document['role'] not in p['review_roles'][phase]):
        raise ValueError('resource review role invalid')
    if (not isinstance(document['reviewer_id'], str) or not document['reviewer_id']
            or document['author_id'] != p['author_id'] or document['reviewer_id'] == p['author_id']):
        raise ValueError('resource self review forbidden')
    compare = branch_review.same if row.get('kind') == 'branch' else eq
    if (not isinstance(document['subject'], dict)
            or (not historical and not compare(document['subject'], subject(state, row, phase)))):
        raise ValueError('resource review stale subject')
    if not isinstance(document['valid_until'], str):
        raise ValueError('resource review expiry required')
    expiry = datetime.datetime.fromisoformat(document['valid_until'].replace('Z', '+00:00'))
    if expiry.tzinfo is None or (not historical and expiry <= datetime.datetime.now(datetime.timezone.utc)):
        raise ValueError('resource review expired')
    if not read_ref(document['original']):
        raise ValueError('resource review original empty')
    if document['verdict'] not in ('PASS', 'CHANGES'):
        raise ValueError('resource review verdict unknown')
    if row.get('kind') == 'branch':
        branch_review.verify_opinion(row, document, historical=historical)
    elif document['source_kind'] == branch_review.SOURCE_KIND:
        raise ValueError('resource branch opinion requires branch row')
    else:
        _verify_copy_opinion(row, document, historical=historical)
    if callback is not None:
        bundle = optional_renewal(state, row)
        selected = p if bundle is None else bundle['policy']
        proof = authorize(state, callback, 'review', document, selected=selected)
        if proof['actor_id'] != document['reviewer_id']:
            raise ValueError('resource reviewer identity unproven')
    return document


def replace(state, row, document, ref):
    slot = document['phase'] + ':' + document['role']
    previous_ref = row['reviews'].get(slot)
    if previous_ref is not None and previous_ref != ref:
        previous = verify(state, row, previous_ref, historical=True)
        if previous['verdict'] == 'PASS' and document['verdict'] == 'PASS':
            # 仅 optional_renewal 成功返回覆盖束时要求新 PASS 的 supersedes；其余 ValueError 原样上抛。
            if optional_renewal(state, row) is not None and document.get('supersedes') != previous_ref:
                raise ValueError('resource fresh pass must supersede previous pass')
        if previous['verdict'] == 'CHANGES':
            if (document.get('supersedes') != previous_ref
                    or document['reviewer_id'] != previous['reviewer_id']):
                raise ValueError('resource unresolved blocking opinion cannot overwrite')
            if document['verdict'] == 'PASS':
                resolution = json.loads(read_ref(document.get('resolution_ref')))
                if not isinstance(resolution, dict):
                    raise ValueError('resource blocking resolution object required')
                expected = {'schema': 'resource-review-resolution/1', 'supersedes': previous_ref,
                            'subject': document['subject'], 'reviewer_id': document['reviewer_id'],
                            'resolution': 'resolved', 'reason': resolution.get('reason')}
                if (not isinstance(resolution.get('reason'), str) or not resolution['reason']
                        or len(resolution['reason']) > 512):
                    raise ValueError('resource blocking resolution reason required')
                compare = branch_review.same if row.get('kind') == 'branch' else eq
                if not compare(resolution, expected):
                    raise ValueError('resource blocking resolution identity invalid')
    row['reviews'][slot] = ref


def gate(state, row, phase):
    if phase == 'post':
        _no_unclosed_changes(state, row)
    required = for_item(state, row)['review_roles'][phase]
    selected, actors = {}, set()
    for slot, ref in row.get('reviews', {}).items():
        if not slot.startswith(phase + ':'):
            continue
        raw = json.loads(read_ref(ref))
        document = verify(state, row, ref, historical=raw.get('verdict') == 'CHANGES')
        if document['phase'] == phase:
            selected[document['role']] = document
    for role in required:
        document = selected.get(role)
        if document is None or document['verdict'] != 'PASS':
            raise ValueError('resource independent review missing/CHANGES')
        if document['reviewer_id'] in actors:
            raise ValueError('resource review roles not independent')
        actors.add(document['reviewer_id'])
    opinions = [selected[role] for role in required]
    if row.get('kind') == 'branch':
        branch_review.independent_opinions(opinions)
    else:
        _independent_copy_opinions(opinions)


def _no_unclosed_changes(state, row):
    """历史PASS无需续票，任何尚未有权闭合的反对都不能被别阶段代签。"""
    for ref in row.get('reviews', {}).values():
        document = verify(state, row, ref, historical=True)
        if document['verdict'] == 'CHANGES':
            raise ValueError('resource unclosed independent CHANGES; original owner resolution required')


def guard_identity_refinement(state, row):
    """旧subject退出计票前先保留并有权关闭其反对，不能靠重建row清票。"""
    _no_unclosed_changes(state, row)


def missing_current_roles(state, row, phase):
    roles = for_item(state, row)['review_roles'][phase]
    missing = []
    for role in roles:
        ref = row['reviews'].get(f'{phase}:{role}')
        if ref is None:
            missing.append(role)
            continue
        try:
            document = verify(state, row, ref)
        except ValueError as exc:
            if str(exc) not in ('resource review expired', 'resource review stale subject'):
                raise
            document = verify(state, row, ref, historical=True)
            missing.append(role)
        if document['verdict'] == 'CHANGES':
            raise ValueError('resource unclosed independent CHANGES')
    return missing


def _read_process(launch, exit):
    from .reconciliation import _valid_observation
    start, end = (json.loads(read_ref(ref)) for ref in (launch, exit))
    if (not _valid_observation(start) or not _valid_observation(end)
            or start['creation_time_status'] != 'observed' or end['creation_time_status'] != 'observed'
            or start['exit_code'] != 259 or end['exit_code'] != 0
            or (start['pid'], start['pid_creation_time']) != (end['pid'], end['pid_creation_time'])):
        raise ValueError('resource bootstrap/COLD original process unproven')
    return start['pid'], start['pid_creation_time']


def _bootstrap(ref, identity, expected, actual, *, original,
               schema='resource-copy-bootstrap-execution/1', matches=eq):
    document = json.loads(read_ref(ref))
    keys = {'schema', 'phase', 'role', 'actor_id', 'subject_digest', 'attempt_id', 'reader_end'}
    if (not isinstance(document, dict) or set(document) != keys | set(BOOTSTRAP_REFS)
            or document['schema'] != schema
            or any(not matches(document[key], value) for key, value in identity.items())
            or not matches(document['original_ref'], original)
            or not isinstance(document['attempt_id'], str) or not document['attempt_id']
            or len(document['attempt_id']) > 128):
        raise ValueError('resource copy bootstrap original identity differs')
    _reader_end(document['reader_end'])
    for key in ('code_ref', 'input_ref'):
        if not read_ref(document[key]):
            raise ValueError('resource copy bootstrap original input or executable missing')
    if (document['expected_ref']['sha256'] == original['sha256']
            or not matches(json.loads(read_ref(document['expected_ref'])), expected)
            or not matches(json.loads(read_ref(original)), actual)):
        raise ValueError('resource copy bootstrap independent expected or actual readback differs')
    process = _read_process(document['launch_ref'], document['exit_ref'])
    return document, process


def _verify_copy_opinion(row, document, *, historical):
    from .resource_exit import COPY_MODE
    copy_mode = row.get('exit_mode') == COPY_MODE
    if document['source_kind'] != COPY_BOOTSTRAP:
        if 'bootstrap_ref' in document or (copy_mode and not historical):
            raise ValueError('resource review stale subject')
        return
    if not copy_mode:
        raise ValueError('resource copy bootstrap review mode required')
    if document['reviewer_id'] in row['participants']:
        raise ValueError('resource copy bootstrap reviewer not independent from participants')
    common = {'phase': document['phase'], 'subject_digest': canonical_digest(document['subject'])}
    identity = {**common, 'role': document['role'], 'actor_id': document['reviewer_id']}
    expected = {'schema': 'resource-copy-bootstrap-opinion-expected/1', **common}
    actual = {'schema': 'resource-copy-bootstrap-opinion-result/1', **common, 'verdict': document['verdict']}
    _bootstrap(document.get('bootstrap_ref'), identity, expected, actual, original=document['original'])


def _independent_copy_opinions(documents):
    attempts, processes = set(), set()
    for document in documents:
        if document['source_kind'] != COPY_BOOTSTRAP:
            continue
        boot = json.loads(read_ref(document['bootstrap_ref']))
        process = _read_process(boot['launch_ref'], boot['exit_ref'])
        if boot['attempt_id'] in attempts or process in processes:
            raise ValueError('resource copy bootstrap opinion executions not independent')
        attempts.add(boot['attempt_id'])
        processes.add(process)


def _reader_end(value):
    if not isinstance(value, str):
        raise ValueError('resource bootstrap/COLD readerEnd invalid')
    ended = datetime.datetime.fromisoformat(value)
    if ended.tzinfo is None or ended > datetime.datetime.now(datetime.timezone.utc):
        raise ValueError('resource bootstrap/COLD readerEnd invalid')


def _cold_execution(cold, manifest, *, copy_mode):
    execution = json.loads(read_ref(cold['execution_ref']))
    subject = {key: value for key, value in cold.items()
               if key not in ('schema', 'original_ref', 'reader_end', 'execution_ref')}
    expected = {'schema': 'resource-exit-cold-execution/1',
                'subject_digest': canonical_digest({'phase': 'cold', **subject}),
                'original_ref': cold['original_ref'], 'reader_end': cold['reader_end']}
    extension = {'bootstrap_ref'} if copy_mode else {'managed_output'}
    if (not isinstance(execution, dict) or set(execution) - extension != set(expected) | {
            'attempt_id', 'launch_ref', 'exit_ref'}
            or any(execution[key] != value for key, value in expected.items())
            or not isinstance(execution['attempt_id'], str) or not execution['attempt_id']
            or len(execution['attempt_id']) > 128):
        raise ValueError('resource archive adoption COLD execution identity differs')
    if copy_mode:
        return execution, _bootstrap_cold(cold, execution, manifest)
    process = _read_process(execution['launch_ref'], execution['exit_ref'])
    output = json.loads(read_ref(cold['original_ref']))
    if output != {'schema': 'resource-exit-cold-result/1', 'subject_digest': expected['subject_digest'],
                  'result': 'verified'}:
        raise ValueError('resource archive adoption COLD actual result differs')
    return execution, process


def _bootstrap_cold(cold, execution, manifest):
    common = {key: cold[key] for key in ('manifest_ref', 'files_digest', 'bundle', 'retained_refs')}
    common.update(subject_digest=execution['subject_digest'], entry_count=len(manifest['files']),
                  restore_mapping_digest=canonical_digest(manifest['restore_mapping']),
                  bundle_roots=manifest['storage']['bundle_roots'])
    expected = {'schema': 'resource-copy-bootstrap-cold-expected/1', **common}
    actual = {'schema': 'resource-copy-bootstrap-cold-result/1', **common, 'fsck_exit_code': 0, 'result': 'verified'}
    identity = {key: cold[key] for key in ('role', 'actor_id', 'reader_end')}
    identity.update(phase='cold', attempt_id=execution['attempt_id'], subject_digest=execution['subject_digest'])
    if 'bootstrap_ref' not in execution:
        raise ValueError('resource archive adoption COLD copy bootstrap original required')
    document, process = _bootstrap(execution['bootstrap_ref'], identity, expected, actual, original=cold['original_ref'])
    if any(document[key] != execution[key] for key in ('launch_ref', 'exit_ref')):
        raise ValueError('resource archive adoption COLD copy bootstrap process differs')
    return process


def _cold_receipts(p, refs, subject, manifest, adopter, state, controller):
    from .resource_exit import COPY_MODE
    approved = p['managed_exit']['cold_actors']
    copy_mode = p['managed_exit'].get('mode') == COPY_MODE
    if not isinstance(refs, list) or len(refs) != len(approved):
        raise ValueError('resource archive adoption requires independent COLD originals')
    roles, originals, attempts, processes = set(), set(), set(), set()
    expected = {'schema': 'resource-exit-cold/1', **subject,
                'bundle': manifest['bundle'], 'retained_refs': manifest['retained_refs']}
    for ref in refs:
        cold = json.loads(read_ref(ref))
        if (not isinstance(cold, dict) or set(cold) != set(expected) | {
                'role', 'actor_id', 'original_ref', 'reader_end', 'execution_ref'}
                or any(cold[key] != value for key, value in expected.items())):
            raise ValueError('resource archive adoption COLD subject differs')
        role, actor = cold['role'], cold['actor_id']
        if (not isinstance(role, str) or role not in approved or role in roles
                or actor != approved[role] or actor == adopter):
            raise ValueError('resource archive adoption COLD independence invalid')
        _reader_end(cold['reader_end'])
        execution, process = _cold_execution(cold, manifest, copy_mode=copy_mode)
        if (cold['original_ref']['sha256'] in originals or execution['attempt_id'] in attempts
                or process in processes):
            raise ValueError('resource archive adoption COLD original missing or reused')
        if state is not None and not copy_mode:
            _managed_cold_original(state, cold, execution)
        if controller is not None:
            _authorize_cold(p, cold, execution, state, controller)
        roles.add(role)
        originals.add(cold['original_ref']['sha256'])
        attempts.add(execution['attempt_id'])
        processes.add(process)


def _authorize_cold(p, cold, execution, state, callback):
    subject = {'role': cold['role'], 'actor_id': cold['actor_id'], 'phase': 'cold',
               'subject_digest': execution['subject_digest'], 'attempt_id': execution['attempt_id'],
               'execution_ref': cold['execution_ref']}
    proof = authorize(state, callback, 'resource_exit_cold', subject, selected=p)
    if proof['actor_id'] != cold['actor_id'] or proof.get('execution_digest') != canonical_digest(execution):
        raise ValueError('resource archive adoption COLD execution authority missing')


def _managed_cold_original(state, cold, execution):
    from . import reconciliation
    loaded = reconciliation._registry(state)
    if loaded is None:
        raise ValueError('resource archive adoption COLD process registry unverifiable')
    claims, observations = loaded
    claim = next((row for row in claims if row.get('start_permit', {}).get('attempt_id')
                  == execution['attempt_id']), None)
    if claim is None:
        if 'managed_output' in execution:
            raise ValueError('resource archive adoption COLD managed attempt missing')
        return  # 既有独立进程仍由准确 controller 核其外侧原始证据。
    if not reconciliation.qualified_release_pair(state, claim):
        raise ValueError('resource archive adoption COLD managed reader not released')
    for process in observations:
        if process['claim_id'] == claim['claim_id']:
            for key, kind in (('launch_ref', 'spawn'), ('exit_ref', 'stop')):
                if json.loads(read_ref(execution[key])) != process[kind]['observation']:
                    raise ValueError('resource archive adoption COLD stored process differs')
            break
    ticket = json.loads(read_ref(claim['start_permit']['dispatch_ref']))
    if (ticket['stage'] != 'cold' or ticket['actor_id'] != cold['actor_id'] or ticket['role'] != cold['role']
            or ticket['subject_digest'] != execution['subject_digest']):
        raise ValueError('resource archive adoption COLD managed attempt subject differs')
    _managed_cold_output(state, cold, ticket, execution.get('managed_output'))


def _managed_cold_output(state, cold, ticket, outputs):
    from . import adapters
    from .paths import canonical_absolute
    from .runtime import resolve_log_dir
    profile = json.loads(read_ref(ticket['profile_ref']))
    root = Path(profile['permissions']['root'])
    log = resolve_log_dir(root, root / '.runtime' / 'resource-exit' / ticket['attempt_id'])
    names = {'stdout_ref': 'stdout.log', 'seal_ref': 'terminal-seal.json'}
    if not isinstance(outputs, dict) or set(outputs) != set(names):
        raise ValueError('resource archive adoption COLD managed output refs required')
    raw = {key: read_ref(outputs[key]) for key in names}
    if any(canonical_absolute(outputs[key]['path']) != canonical_absolute(log / name)
           for key, name in names.items()):
        raise ValueError('resource archive adoption COLD managed output paths differ')
    original, seal = raw['stdout_ref'], json.loads(raw['seal_ref'])
    parsed = adapters.parse(profile, original.decode('utf-8'), ticket['session_id'])
    pin, error = adapters.profile_pin(profile, 'profile missing')
    expected = {key: ticket[key] for key in ('attempt_id', 'actor_id', 'work_ref', 'required_reads')}
    expected.update(session_id=parsed['session_id'], profile=pin, config_digest=state['config_digest'],
                    subject_sha256=ticket['subject_digest'], input_digest=ticket['prompt_ref']['sha256'],
                    stdout_sha256=hashlib.sha256(original).hexdigest(), process_exit_code=0,
                    seal_final_sha256=hashlib.sha256(parsed['raw_text'].encode('utf-8')).hexdigest())
    if (error is not None or any(seal.get(key) != value for key, value in expected.items())
            or parsed['result'] != json.loads(read_ref(cold['original_ref']))):
        raise ValueError('resource archive adoption COLD managed stage output differs')


def _archive_subject(row):
    manifest_ref = row['archive']['manifest']
    manifest = json.loads(read_ref(manifest_ref))
    subject = {'resource_id': row['resource_id'], 'object_digest': row['object_digest'],
               'policy_digest': row['policy_digest'], 'manifest_ref': manifest_ref,
               'files_digest': canonical_digest(manifest['files'])}
    return subject, manifest


def archive_subject(row):
    if row.get('kind') == 'branch':
        return branch_review.archive_subject(row)
    if row.get('kind') == 'owned_empty_dir':
        return owned_archive.archive_subject(row)
    return _archive_subject(row)


def cold_subject(row, role, actor):
    if row.get('kind') == 'branch':
        return branch_review.cold_subject(row, role, actor)
    if row.get('kind') == 'owned_empty_dir':
        return owned_archive.cold_subject(row, role, actor)
    subject, manifest = _archive_subject(row)
    return {'phase': 'cold', **subject, 'role': role, 'actor_id': actor,
            'bundle': manifest['bundle'], 'retained_refs': manifest['retained_refs']}


def archive_adoption(p, row, ref, proof=None, *, state=None, controller=None):
    if row.get('kind') == 'branch':
        return branch_review.archive_adoption(p, row, ref, proof, state=state, controller=controller)
    if row.get('kind') == 'owned_empty_dir':
        return owned_archive.archive_adoption(p, row, ref, proof, state=state, controller=controller)
    if ref is None:
        raise ValueError('resource archive adoption required before native')
    document = json.loads(read_ref(ref))
    subject, manifest = _archive_subject(row)
    expected = {'schema': 'resource-exit-archive-adoption/1', **subject}
    if (not isinstance(document, dict)
            or set(document) != set(expected) | {'actor_id', 'original_ref', 'cold_refs'}
            or any(document[key] != value for key, value in expected.items())):
        raise ValueError('resource archive adoption subject differs')
    actor = document['actor_id']
    if not isinstance(actor, str) or not actor or actor == p['author_id']:
        raise ValueError('resource archive adoption owner invalid')
    digest = canonical_digest(document)
    if proof is not None and (proof['actor_id'] != actor or proof.get('archive_adoption_digest') != digest):
        raise ValueError('resource archive adoption owner authority missing')
    if not read_ref(document['original_ref']):
        raise ValueError('resource archive adoption owner original missing')
    from .resource_exit import COPY_MODE
    options = p['managed_exit']
    if options.get('mode') == COPY_MODE and set(options['cold_actors'].values()) & set(row['participants']):
        raise ValueError('resource archive adoption COLD independence from copy participants invalid')
    _cold_receipts(p, document['cold_refs'], subject, manifest, actor, state, controller)
    return digest


def verify_stored_adoption(p, row, state=None):
    if row.get('kind') == 'branch':
        return branch_review.verify_stored_adoption(p, row, state)
    if row.get('kind') == 'owned_empty_dir':
        return owned_archive.verify_stored_adoption(p, row, state)
    from .resource_exit import ALLOCATION
    if ALLOCATION in row:
        stored = row.get('archive_adoption') or {}
        if archive_adoption(p, row, stored.get('ref'), state=state) != stored.get('digest'):
            raise ValueError('resource archive adoption generation drift')
