"""分支退出意见、独立恢复和实际归档采用的证据合同。"""
import json
from pathlib import Path

from .paths import canonical_absolute
from .resource_policy import for_item, read_ref
from .store import canonical_digest

SOURCE_KIND = 'resource-branch-bootstrap'
BOOTSTRAP_SCHEMA = 'resource-branch-bootstrap-execution/1'
COLD_EXPECTED = 'resource-branch-cold-expected/1'
COLD_RESULT = 'resource-branch-cold-result/1'
_CONTENT_FIELDS = ('manifest_ref', 'files_digest', 'bundle', 'retained_refs',
                  'bundle_roots', 'reflog_sha256', 'restore_mapping_digest')
_ROW_FIELDS = ('resource_id', 'work_ref', 'owner', 'participants', 'epoch',
               'policy_digest', 'object_digest', 'observation_digest')
_RETAINED = 'refs/agent-coop/retained/'


def read_document(ref):
    value = json.loads(read_ref(ref))
    if not isinstance(value, dict):
        raise ValueError('resource branch evidence object required')
    return value


def same(left, right):
    return canonical_digest(left) == canonical_digest(right)


def _current_identity(row):
    identity = row.get('identity')
    if (row.get('kind') != 'branch' or not isinstance(identity, dict)
            or identity.get('kind') != 'branch'
            or row.get('object_digest') != canonical_digest(identity)):
        raise ValueError('resource branch current generation required')
    return identity


def _qualified_epoch(row, original):
    """q 来自冻结 terminal；无 cleanup 必须等于 q，有非空 cleanup 必须等于 q+1。"""
    subject = original.get('subject') if isinstance(original, dict) else None
    qualified = subject.get('epoch') if isinstance(subject, dict) else None
    current = row.get('epoch')
    if (type(qualified) is not int or qualified <= 0
            or type(current) is not int or current <= 0):
        raise ValueError('resource branch qualification epoch invalid')
    if 'cleanup_id' not in row:
        if current != qualified:
            raise ValueError('resource branch qualification epoch fence')
        return qualified
    cleanup = row.get('cleanup_id')
    if not isinstance(cleanup, str) or not cleanup or current != qualified + 1:
        raise ValueError('resource branch qualification epoch fence')
    return qualified


def _terminal(row):
    recorded = row.get('branch_terminal')
    if not isinstance(recorded, dict) or set(recorded) != {'ref', 'digest', 'disposition'}:
        raise ValueError('resource branch terminal original required')
    original = read_document(recorded['ref'])
    identity = _current_identity(row)
    expected = {key: row[key] for key in _ROW_FIELDS}
    qualified = _qualified_epoch(row, original)
    expected['epoch'] = qualified
    expected.update(branch=identity['branch'], head=identity['head'])
    if (original.get('schema') != 'resource-branch-terminal/1'
            or not same(original.get('subject'), expected)
            or original.get('disposition') != recorded['disposition']
            or canonical_digest(original) != recorded['digest']):
        raise ValueError('resource branch terminal generation drift')
    live = True
    if row.get('state') == 'reclaimed':
        _post_original(row, identity, {'common_git_dir': identity['common_git_dir']})
        live = False
    from .resource_branch import _verify_consumer_scope
    scope_ref = original.get('consumer_scope_ref')
    scope = _verify_consumer_scope(scope_ref, expected, identity['common_git_dir'], verify_live=live)
    return recorded['digest'], scope_ref, canonical_digest(scope), qualified


def subject(state, row, phase):
    identity = _current_identity(row)
    terminal, _, consumers, qualified = _terminal(row)
    p = for_item(state, row)
    value = {key: row[key] for key in _ROW_FIELDS}
    if phase == 'pre':
        value['epoch'] = qualified
    value.update(branch=identity['branch'], head=identity['head'],
                 common_git_dir=identity['common_git_dir'],
                 reflog_sha256=identity['branch_reflog']['sha256'],
                 source_digest=canonical_digest(p['source_refs']),
                 terminal_digest=terminal, consumer_scope_digest=consumers)
    if phase == 'post':
        value.update(_post_original(row, identity, p))
    return value


def _post_original(row, identity, p):
    from .resource_git import execution_evidence
    result = row.get('result')
    adoption = row.get('archive_adoption')
    if (not isinstance(result, dict) or canonical_digest(result) != row.get('result_digest')
            or result.get('schema') != 'resource-result/1'
            or result.get('branch_state') != 'reclaimed' or row.get('branch_state') != 'reclaimed'
            or not isinstance(adoption, dict) or not adoption.get('digest')):
        raise ValueError('resource branch post original result and adoption required')
    branch = result['branch']
    receipt = result['native']
    keys = {'argv', 'stdin', 'exit_code', 'stdout', 'stderr'}
    if (not isinstance(receipt, dict) or set(receipt) != keys
            or receipt['argv'] != ['git', '--git-dir', p['common_git_dir'],
                                   'update-ref', '--no-deref', '--stdin']
            or type(receipt['exit_code']) is not int or receipt['exit_code'] != 0
            or not all(isinstance(receipt[key], str) for key in ('stdin', 'stdout', 'stderr'))
            or not isinstance(branch, dict) or set(branch) != {'ref', 'head', 'receipt_ref'}
            or branch['ref'] != identity['branch'] or branch['head'] != identity['head']):
        raise ValueError('resource branch post execution receipt differs')
    ref = branch['receipt_ref']
    if (Path(canonical_absolute(ref['path'])) != execution_evidence(row)
            or not same(read_document(ref), receipt)):
        raise ValueError('resource branch post original execution drift')
    return {'result_digest': row['result_digest'], 'archive_adoption_digest': adoption['digest']}


def _opinion_identity(document):
    return {'phase': document['phase'], 'role': document['role'],
            'actor_id': document['reviewer_id'],
            'subject_digest': canonical_digest(document['subject'])}


def verify_opinion(row, document, *, historical=False):
    from .resource_review import _bootstrap
    # 迟到 CHANGES 也必须保留并校验当次实际原件。
    if document['source_kind'] != SOURCE_KIND or 'bootstrap_ref' not in document:
        raise ValueError('resource branch bootstrap opinion required')
    if (document['reviewer_id'] in row['participants']
            or document['reviewer_id'] == document['author_id']):
        raise ValueError('resource branch reviewer independence unproven')
    identity = _opinion_identity(document)
    common = {key: identity[key] for key in ('phase', 'subject_digest')}
    expected = {'schema': 'resource-branch-opinion-expected/1', **common}
    actual = {'schema': 'resource-branch-opinion-result/1', **common,
              'verdict': document['verdict']}
    _bootstrap(document['bootstrap_ref'], identity, expected, actual,
               original=document['original'], schema=BOOTSTRAP_SCHEMA, matches=same)


def independent_opinions(documents):
    from .resource_review import _read_process
    attempts, processes, originals = set(), set(), set()
    for document in documents:
        execution = read_document(document['bootstrap_ref'])
        pid = _read_process(execution['launch_ref'], execution['exit_ref'])
        attempt = execution['attempt_id']
        original = canonical_absolute(document['original']['path'])
        if attempt in attempts or pid in processes or original in originals:
            raise ValueError('resource branch opinion executions not independent')
        attempts.add(attempt)
        processes.add(pid)
        originals.add(original)


def archive_fields(ref, manifest):
    identity = manifest.get('identity')
    if (manifest.get('schema') != 'resource-archive-branch/1'
            or not isinstance(identity, dict) or identity.get('kind') != 'branch'
            or manifest.get('object_digest') != canonical_digest(identity)
            or not isinstance(manifest.get('files'), list) or len(manifest['files']) != 1):
        raise ValueError('resource branch archived generation invalid')
    log = manifest['files'][0]
    reflog = identity['branch_reflog']
    if (Path(log['source']) != Path(reflog['path']) or log['sha256'] != reflog['sha256']
            or not same(manifest['restore_mapping'], {log['source']: log['target']})):
        raise ValueError('resource branch archived reflog mapping differs')
    roots = manifest['storage']['bundle_roots']
    retained = manifest['retained_refs']
    if (not isinstance(retained, dict) or not retained
            or any(not name.startswith(_RETAINED) for name in retained)
            or not all(isinstance(oid, str) for oid in retained.values())
            or roots != sorted(set(retained.values())) or identity['head'] not in roots):
        raise ValueError('resource branch archive root/refset differs')
    return {'manifest_ref': ref, 'files_digest': canonical_digest(manifest['files']),
            'branch': identity['branch'], 'head': identity['head'],
            'reflog_sha256': reflog['sha256'], 'bundle_roots': roots,
            'bundle': manifest['bundle'], 'retained_refs': retained,
            'restore_mapping_digest': canonical_digest(manifest['restore_mapping'])}


def archive_subject(row):
    identity = _current_identity(row)
    ref = row['archive']['manifest']
    manifest = read_document(ref)
    fields = archive_fields(ref, manifest)
    if (manifest['resource_id'] != row['resource_id']
            or not same(identity, manifest['identity'])):
        raise ValueError('resource branch manifest differs from stored generation')
    fields.update({key: row[key] for key in ('resource_id', 'object_digest', 'policy_digest')})
    return fields, manifest


def cold_subject(row, role, actor):
    fields, _ = archive_subject(row)
    terminal, _, consumers, _qualified = _terminal(row)
    return {**fields, 'phase': 'cold', 'role': role, 'actor_id': actor,
            'terminal_digest': terminal, 'consumer_scope_digest': consumers}


def cold_expected(fields, subject_digest):
    return {'schema': COLD_EXPECTED, 'subject_digest': subject_digest,
            **{key: fields[key] for key in _CONTENT_FIELDS}}


def _cold_fact_paths(actual, execution):
    keys = {'owned_tmp', 'restore'}
    if not keys.intersection(actual):
        return {}
    if not keys <= set(actual):
        raise ValueError('resource branch COLD fixture evidence incomplete')
    request = read_document(execution['input_ref'])
    paths = (request.get('owned_tmp'), actual['owned_tmp'], actual['restore'])
    if not all(isinstance(value, str) and Path(value).is_absolute() for value in paths):
        raise ValueError('resource branch COLD fixture absolute paths required')
    root, owned, restore = (Path(canonical_absolute(value)) for value in paths)
    if root != owned or restore == owned or not restore.is_relative_to(owned):
        raise ValueError('resource branch COLD fixture outside authorized input')
    return {key: actual[key] for key in keys}


def verify_cold_execution(ref, identity, expected, *, original):
    from .resource_review import _bootstrap
    execution = read_document(ref)
    output = read_document(original)
    facts = {'restored_refs': {name: {'ref': 'refs/restored/' + name.removeprefix(_RETAINED),
                                     'oid': oid} for name, oid in expected['retained_refs'].items()},
             'verified_roots': expected['bundle_roots'], 'fsck_exit_code': 0, 'result': 'verified'}
    actual = {**expected, **facts, 'schema': COLD_RESULT, **_cold_fact_paths(output, execution)}
    return _bootstrap(ref, identity, expected, actual, original=original,
                      schema=BOOTSTRAP_SCHEMA, matches=same)


def _cold_original(row, ref, role, actor):
    doc = read_document(ref)
    subject = cold_subject(row, role, actor)
    cold = {key: value for key, value in subject.items() if key != 'phase'}
    fields = {'original_ref', 'reader_end', 'execution_ref'}
    if (set(doc) != set(cold) | fields | {'schema'}
            or doc['schema'] != 'resource-branch-cold/1'
            or not same({key: doc[key] for key in cold}, cold)):
        raise ValueError('resource branch COLD outer subject differs')
    digest = canonical_digest(subject)
    identity = {'phase': 'cold', 'role': role, 'actor_id': actor,
                'subject_digest': digest, 'reader_end': doc['reader_end']}
    expected = cold_expected(subject, digest)
    execution, process = verify_cold_execution(doc['execution_ref'], identity, expected,
                                                original=doc['original_ref'])
    return doc, execution, process


def _cold_originals(p, row, refs, adopter, state, controller):
    from .resource_review import _authorize_cold
    approved = p['branch_exit']['cold_actors']
    if (not isinstance(refs, list) or len(refs) != len(approved)
            or len(set(approved.values())) != len(approved)
            or set(approved.values()) & (set(row['participants']) | {adopter, p['author_id']})):
        raise ValueError('resource branch independent COLD originals required')
    roles, processes, attempts, originals = set(), set(), set(), set()
    for ref in refs:
        role = read_document(ref).get('role')
        if not isinstance(role, str) or role not in approved or role in roles:
            raise ValueError('resource branch COLD role not independent')
        doc, execution, process = _cold_original(row, ref, role, approved[role])
        attempt, original = execution['attempt_id'], doc['original_ref']['sha256']
        if process in processes or attempt in attempts or original in originals:
            raise ValueError('resource branch COLD execution original reused')
        if controller is not None:
            _authorize_cold(p, doc, execution, state, controller)
        roles.add(role)
        processes.add(process)
        attempts.add(attempt)
        originals.add(original)


def archive_adoption(p, row, ref, proof=None, *, state=None, controller=None):
    from .resource_archive import verify
    document = read_document(ref)
    fields, manifest = archive_subject(row)
    terminal, scope_ref, _, _qualified = _terminal(row)
    expected = {'schema': 'resource-branch-archive-adoption/1', **fields,
                'terminal_digest': terminal, 'consumer_scope_ref': scope_ref}
    if (set(document) != set(expected) | {'actor_id', 'original_ref', 'cold_refs'}
            or not same({key: document[key] for key in expected}, expected)):
        raise ValueError('resource branch archive adoption subject differs')
    actor = document['actor_id']
    digest = canonical_digest(document)
    if not isinstance(actor, str) or not actor or actor == p['author_id']:
        raise ValueError('resource branch archive adoption actor invalid')
    if (controller is not None and (proof is None or state is None)
            or proof is not None and (proof['actor_id'] != actor or proof.get('archive_adoption_digest') != digest)):
        raise ValueError('resource branch actual archive adoption authority missing')
    if not same(read_document(document['original_ref']), dict(fields, actor_id=actor)):
        raise ValueError('resource branch archive owner exact readback differs')
    if not same(verify(p, row['archive']), manifest):
        raise ValueError('resource branch archive changed during adoption')
    _cold_originals(p, row, document['cold_refs'], actor, state, controller)
    return digest


def verify_stored_adoption(p, row, state=None):
    stored = row.get('archive_adoption') or {}
    actual = archive_adoption(p, row, stored.get('ref'), state=state)
    if actual != stored.get('digest'):
        raise ValueError('resource branch archive adoption generation drift')
