"""自有空叶的身份原件、独立 COLD 和非作者归档采用。"""

import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .paths import canonical_absolute
from .resource_policy import read_ref
from .store import canonical_digest

MANIFEST_SCHEMA = 'resource-owned-empty-dir-archive/1'
COLD_EXPECTED = 'resource-owned-empty-dir-cold-expected/1'
COLD_RESULT = 'resource-owned-empty-dir-cold-result/1'
_SUBJECT_FIELDS = ('resource_id', 'work_ref', 'policy_digest', 'object_digest')
_FILE_REF_FIELDS = ('original_ref', 'reader_end', 'execution_ref')


def _same(left, right):
    return canonical_digest(left) == canonical_digest(right)


def _manifest(row):
    return {**{key: row[key] for key in _SUBJECT_FIELDS},
            'schema': MANIFEST_SCHEMA, 'identity': dict(row['identity']),
            'release': row['release'], 'files': []}


def _manifest_path(policy, row):
    root = Path(canonical_absolute(policy['archive_root']))
    victim = Path(canonical_absolute(row['identity']['path']))
    generation = canonical_digest([row[key] for key in _SUBJECT_FIELDS])
    path = Path(canonical_absolute(root / 'owned-empty-dir' / generation / 'manifest.json'))
    if not path.is_relative_to(root) or path.is_relative_to(victim):
        raise ValueError('resource owned empty dir archive path invalid')
    return path


def create(policy, row):
    """保存可由独立角色读回的精确身份原件，只允许原字节幂等复用。"""
    path = _manifest_path(policy, row)
    body = json.dumps(_manifest(row), sort_keys=True, ensure_ascii=False,
                      separators=(',', ':')).encode('utf-8')
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open('xb') as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        pass
    ref = {'path': str(path), 'sha256': hashlib.sha256(body).hexdigest()}
    if read_ref(ref) != body:
        raise ValueError('resource owned empty dir archive bytes differ')
    return {'manifest': ref}


def archive_subject(row):
    ref = row['archive']['manifest']
    manifest = json.loads(read_ref(ref))
    if not _same(manifest, _manifest(row)):
        raise ValueError('resource owned empty dir archive identity differs')
    subject = {key: row[key] for key in _SUBJECT_FIELDS}
    subject.update(manifest_ref=ref, files_digest=canonical_digest(manifest['files']),
                   terminal_digest=row['work_terminal']['record_digest'])
    return subject, manifest


def cold_subject(row, role, actor):
    subject, _ = archive_subject(row)
    return {**subject, 'phase': 'cold', 'role': role, 'actor_id': actor}


def cold_expected(subject):
    return {'schema': COLD_EXPECTED, 'subject_digest': canonical_digest(subject),
            'manifest_ref': subject['manifest_ref'], 'files_digest': subject['files_digest']}


def cold_check(row, subject, owned_tmp):
    """独立读原归档，并在调用者有权使用的临时根恢复、核验一个空叶。"""
    adopted = cold_subject(row, subject['role'], subject['actor_id'])
    if not _same(adopted, subject) or not Path(owned_tmp).is_absolute():
        raise ValueError('resource owned empty dir COLD input differs')
    with TemporaryDirectory(dir=canonical_absolute(owned_tmp), prefix='owned-empty-cold-') as directory:
        leaf = Path(directory) / 'leaf'
        leaf.mkdir()
        if not leaf.is_dir() or list(leaf.iterdir()):
            raise ValueError('resource owned empty dir COLD restore is not empty')
    return _cold_result(cold_expected(adopted))


def _cold_result(expected):
    return {**expected, 'schema': COLD_RESULT, 'restored_entries': [], 'result': 'verified'}


def _cold_original(row, ref, role, actor):
    from .resource_review import _bootstrap

    original = json.loads(read_ref(ref))
    subject = cold_subject(row, role, actor)
    expected = {key: value for key, value in subject.items() if key != 'phase'}
    expected['schema'] = 'resource-exit-cold/1'
    if (not isinstance(original, dict) or set(original) != set(expected) | set(_FILE_REF_FIELDS)
            or not _same({key: original[key] for key in expected}, expected)):
        raise ValueError('resource owned empty dir COLD subject differs')
    facts = cold_expected(subject)
    identity = {key: subject[key] for key in ('phase', 'actor_id', 'role')}
    identity.update(subject_digest=facts['subject_digest'], reader_end=original['reader_end'])
    execution, process = _bootstrap(original['execution_ref'], identity, facts, _cold_result(facts),
                                    original=original['original_ref'], matches=_same)
    evidence_input = json.loads(read_ref(execution['input_ref']))
    if (not isinstance(evidence_input, dict)
            or set(evidence_input) != {'subject', 'row', 'owned_tmp'}
            or not _same(evidence_input['subject'], subject)
            or not isinstance(evidence_input['row'], dict)
            or evidence_input['row'].get('state') != 'archived'
            or not _same(archive_subject(evidence_input['row'])[0], archive_subject(row)[0])
            or not isinstance(evidence_input['owned_tmp'], str)
            or not Path(evidence_input['owned_tmp']).is_absolute()):
        raise ValueError('resource owned empty dir COLD original input differs')
    canonical_absolute(evidence_input['owned_tmp'])
    return original, execution, process


def _cold_originals(policy, row, refs, adopter, state, controller):
    from .resource_review import _authorize_cold

    actors = policy['managed_exit']['cold_actors']
    disallowed = set(row['participants']) | {adopter, policy['author_id']}
    if not isinstance(refs, list) or len(refs) != len(actors) or set(actors.values()) & disallowed:
        raise ValueError('resource owned empty dir independent COLD originals required')
    roles, originals, attempts, processes = set(), set(), set(), set()
    for ref in refs:
        document = json.loads(read_ref(ref))
        role = document.get('role') if isinstance(document, dict) else None
        if not isinstance(role, str) or role not in actors or role in roles:
            raise ValueError('resource owned empty dir COLD role not independent')
        cold, execution, process = _cold_original(row, ref, role, actors[role])
        original, attempt = cold['original_ref']['sha256'], execution['attempt_id']
        if original in originals or attempt in attempts or process in processes:
            raise ValueError('resource owned empty dir COLD execution reused')
        if controller is not None:
            _authorize_cold(policy, cold, execution, state, controller)
        roles.add(role)
        originals.add(original)
        attempts.add(attempt)
        processes.add(process)


def archive_adoption(policy, row, ref, proof=None, *, state=None, controller=None):
    if ref is None:
        raise ValueError('resource owned empty dir archive adoption required')
    subject, _ = archive_subject(row)
    if Path(canonical_absolute(subject['manifest_ref']['path'])) != _manifest_path(policy, row):
        raise ValueError('resource owned empty dir archive path differs')
    document = json.loads(read_ref(ref))
    expected = {'schema': 'resource-exit-archive-adoption/1', **subject}
    if (not isinstance(document, dict) or set(document) != set(expected) | {
            'actor_id', 'original_ref', 'cold_refs'}
            or not _same({key: document[key] for key in expected}, expected)):
        raise ValueError('resource owned empty dir archive adoption subject differs')
    actor = document['actor_id']
    digest = canonical_digest(document)
    if not isinstance(actor, str) or not actor or actor == policy['author_id']:
        raise ValueError('resource owned empty dir archive adoption actor invalid')
    if (controller is not None and (state is None or proof is None)
            or proof is not None and (proof['actor_id'] != actor
                                      or proof.get('archive_adoption_digest') != digest)):
        raise ValueError('resource owned empty dir archive adoption authority missing')
    if not _same(json.loads(read_ref(document['original_ref'])), {**subject, 'actor_id': actor}):
        raise ValueError('resource owned empty dir archive owner readback differs')
    _cold_originals(policy, row, document['cold_refs'], actor, state, controller)
    return digest


def verify_stored_adoption(policy, row, state=None):
    stored = row.get('archive_adoption') or {}
    if archive_adoption(policy, row, stored.get('ref'), state=state) != stored.get('digest'):
        raise ValueError('resource owned empty dir archive adoption generation drift')
