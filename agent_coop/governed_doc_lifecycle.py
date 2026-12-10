import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path

from .collaboration_doc_governance import DocGovernanceError, evaluate_doc_update_gate, normalize_identity_set, validate_file_ref
from .fenced_workspace_commit import FencedEpochCoordinator
from .pool_gate_policy import PoolGatePolicyError, evaluate_pool_gate, normalize_pool_gate_policy

PROPOSAL_SCHEMA = 'governed-doc-amendment-proposal/1'
APPLIED_SCHEMA = 'governed-doc-amendment-applied/1'
AUDIT_TIER_RANK = {'tier_s1': 3, 'tier_s': 2, 'tier_s2': 1}


def _sha(payload):
    return hashlib.sha256(payload).hexdigest()


def _canonical(value):
    return _sha(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8'))


def _visible_lines(lines):
    fence = None
    for index, line in enumerate(lines):
        marker = re.match(r'^\s{0,3}(`{3,}|~{3,})(.*)$', line)
        if fence is not None:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            continue
        if marker:
            fence = marker[1]
            continue
        yield index, line


def replace_markdown_section(md_text: str, heading_line: str, replacement_section: str) -> str:
    heading = re.match(r'^(#{1,6})\s+', heading_line.strip())
    if heading is None:
        raise DocGovernanceError('invalid_section_heading')
    lines = md_text.replace('\r\n', '\n').splitlines()
    visible = list(_visible_lines(lines))
    matches = [i for i, line in visible if line.strip() == heading_line.strip()]
    if len(matches) != 1:
        raise DocGovernanceError('section_not_found' if not matches else 'ambiguous_section_heading', heading_line)
    start, end = matches[0], len(lines)
    for index, line in visible:
        found = re.match(r'^\s{0,3}(#{1,6})\s+', line)
        if index > start and found and len(found[1]) <= len(heading[1]):
            end = index
            break
    replacement = replacement_section.replace('\r\n', '\n').rstrip('\n').splitlines()
    suffix = lines[end:]
    while suffix and not suffix[0].strip():
        suffix.pop(0)
    return '\n'.join(lines[:start] + replacement + [''] + suffix).rstrip('\n') + '\n'


def _path(root, rel):
    if not isinstance(rel, str) or not rel.strip():
        raise DocGovernanceError('invalid_file_ref')
    path = Path(rel)
    if path.is_absolute() or '..' in path.parts:
        raise DocGovernanceError('invalid_file_ref')
    return Path(root) / path


def _bound_digest(root, paths):
    records = []
    for rel in sorted(set(paths)):
        path = _path(root, rel)
        if not path.is_file():
            raise DocGovernanceError('missing_bound_code_path', rel)
        records.append([rel, _sha(path.read_bytes())])
    return _canonical(records) if records else None


def _gate(root, slot, rel, sha, owner, pins):
    ref = validate_file_ref({'path': rel, 'sha256': sha, 'owner_role': owner})
    disk_sha = lambda p: _sha((Path(root) / p).read_bytes()) if (Path(root) / p).is_file() else None
    gate = evaluate_doc_update_gate({slot: ref}, active_pins=pins, disk_sha_fn=disk_sha)
    if not gate['all_pins_intact']:
        raise DocGovernanceError('active_pin_drift_detected')
    return gate['slots'][slot]


def _check_headings(content, required):
    visible = [line for _, line in _visible_lines(content.splitlines())]
    slugs, counts = set(), {}
    for line in visible:
        match = re.match(r'^\s{0,3}#{1,6}\s+(.+?)\s*$', line)
        if not match:
            continue
        title = re.sub(r'\s+#+\s*$', '', match[1]).strip().lower()
        title = re.sub(r'<[^>]*>', '', title)
        slug = re.sub(r'[^\w\-\s]', '', title).replace(' ', '-')
        number = counts.get(slug, 0)
        counts[slug] = number + 1
        slugs.add(slug if not number else f'{slug}-{number}')
    text = '\n'.join(visible)
    for heading in required:
        if heading not in text and heading.lstrip('#') not in slugs:
            raise DocGovernanceError('missing_required_heading', heading)


def _validate_payload(fields, new_content, heading, replacement):
    if not normalize_identity_set([fields[3]]):
        raise DocGovernanceError('invalid_author_family')
    if any(not isinstance(value, str) or not value.strip() for value in fields):
        raise DocGovernanceError('invalid_amendment_payload')
    full = isinstance(new_content, str) and heading is None and replacement is None
    section = new_content is None and isinstance(heading, str) and isinstance(replacement, str)
    if not (full or section):
        raise DocGovernanceError('invalid_amendment_payload')


def propose_doc_amendment(*, root, doc_slot: str, rel_path: str, owner_role: str,
                          author_family: str, rationale: str, new_content: str | None = None,
                          section_heading: str | None = None, section_replacement: str | None = None,
                          bound_code_paths=(), required_headings=(), active_pins=()) -> dict:
    _validate_payload((doc_slot, rel_path, owner_role, author_family, rationale),
                      new_content, section_heading, section_replacement)
    path = _path(root, rel_path)
    if not path.is_file():
        raise DocGovernanceError('missing_governed_doc', rel_path)
    base = path.read_bytes()
    base_sha = _sha(base)
    newline = '\r\n' if b'\r\n' in base else '\n'
    if new_content is not None:
        target = new_content.replace('\r\n', '\n')
        target += '' if target.endswith('\n') else '\n'
    else:
        target = replace_markdown_section(base.decode('utf-8'), section_heading, section_replacement)
    required, paths = list(required_headings), sorted(set(bound_code_paths))
    _check_headings(target, required)
    slot = _gate(root, doc_slot, rel_path, base_sha, owner_role, active_pins)
    body = {'schema': PROPOSAL_SCHEMA, 'doc_slot': doc_slot, 'rel_path': rel_path,
        'owner_role': owner_role, 'author_family': author_family.strip().casefold(),
        'rationale': rationale.strip(), 'base_sha256': base_sha,
        'target_sha256': _sha(target.replace('\n', newline).encode('utf-8')),
        'target_content_lf': target, 'preserve_crlf': newline == '\r\n',
        'required_headings': required, 'bound_code_paths': paths,
        'bound_code_digest': _bound_digest(root, paths),
        'gate_decision': 'in_place_blocked_stage_successor' if slot['blocking_pins'] else 'ready_for_quorum',
        'blocking_pins': slot['blocking_pins']}
    return dict(body, proposal_digest=_canonical(body))


def _verify_proposal(proposal):
    if not isinstance(proposal, Mapping) or proposal.get('schema') != PROPOSAL_SCHEMA:
        raise DocGovernanceError('invalid_amendment_proposal')
    try:
        digest = _canonical({key: value for key, value in proposal.items() if key != 'proposal_digest'})
    except (TypeError, ValueError):
        raise DocGovernanceError('invalid_amendment_proposal') from None
    if digest != proposal.get('proposal_digest'):
        raise DocGovernanceError('invalid_amendment_proposal')


def _receipt_families(receipts, digest, key, verdict, min_rank=2, require_tier=True, gate_norm=None):
    families = []
    try:
        iterator = iter(receipts)
    except TypeError:
        raise DocGovernanceError('quorum_not_satisfied') from None
    for receipt in iterator:
        if not isinstance(receipt, Mapping) or receipt.get('proposal_digest') != digest or receipt.get(key) != verdict or receipt.get('blocking_findings'):
            raise DocGovernanceError('quorum_not_satisfied', 'invalid_receipt')
        if gate_norm is not None:
            pool_id = (receipt.get('backend_pool_id') or receipt.get('backend_pool')
                       or receipt.get('account_group_id'))
            if not evaluate_pool_gate(pool_id, gate_norm)['allowed']:
                raise DocGovernanceError('quorum_not_satisfied', 'disabled_by_pool_gate')
        present = [receipt[k] for k in ('capability_tier', 'tier') if k in receipt]
        if present:
            if min(AUDIT_TIER_RANK.get(value, 0) for value in present) < min_rank:
                raise DocGovernanceError('quorum_not_satisfied', 'insufficient_auditor_capability_tier')
        elif require_tier:
            raise DocGovernanceError('quorum_not_satisfied', 'insufficient_auditor_capability_tier')
        identity = normalize_identity_set([receipt.get('origin_family')])
        if not identity:
            raise DocGovernanceError('quorum_not_satisfied', 'invalid_origin_family')
        families.extend(identity)
    return normalize_identity_set(families)


def _validate_floors(review_rank, supervision_rank, require_tier=True):
    if type(review_rank) is not int or not 2 <= review_rank <= 3:
        raise DocGovernanceError('invalid_capability_floor')
    if type(supervision_rank) is not int or not 2 <= supervision_rank <= 3:
        raise DocGovernanceError('invalid_capability_floor')
    if type(require_tier) is not bool:
        raise DocGovernanceError('invalid_capability_floor')


def verify_doc_amendment_quorum(proposal, *, review_receipts, supervision_receipts,
                                min_review_tier_rank=2, min_supervision_tier_rank=2,
                                require_explicit_tier=True, pool_gate_policy: Mapping | None = None) -> dict:
    _validate_floors(min_review_tier_rank, min_supervision_tier_rank, require_explicit_tier)
    _verify_proposal(proposal)
    gate_norm = None
    if pool_gate_policy is not None:
        try:
            gate_norm = normalize_pool_gate_policy(pool_gate_policy)
        except PoolGatePolicyError as err:
            raise DocGovernanceError('invalid_pool_gate_policy', err.code) from None
    authors = normalize_identity_set([proposal.get('author_family')])
    reviewers = _receipt_families(review_receipts, proposal['proposal_digest'], 'verdict', 'PASS',
                                  min_review_tier_rank, require_explicit_tier, gate_norm)
    supervisors = _receipt_families(supervision_receipts, proposal['proposal_digest'], 'decision', 'SUPPORT',
                                    min_supervision_tier_rank, require_explicit_tier, gate_norm)
    if (not authors or len(reviewers) < 3 or len(supervisors) < 2 or not authors.isdisjoint(reviewers)
            or not authors.isdisjoint(supervisors) or not reviewers.isdisjoint(supervisors)):
        raise DocGovernanceError('quorum_not_satisfied', 'insufficient_independent_families')
    return {'author_family': next(iter(authors)), 'reviewer_families': sorted(reviewers),
            'supervisor_families': sorted(supervisors)}


def _commit(root, journal_dir, proposal, target_bytes):
    coord = FencedEpochCoordinator(journal_dir=Path(journal_dir))
    suffix = proposal['proposal_digest'][:16]
    work_ref, claim_id = f"doc-amend-{proposal['doc_slot']}-{suffix}", f'claim-{suffix}'
    epoch = coord.reserve_next_inactive_epoch(work_ref, claim_id)
    try:
        return coord.write_file(Path(root), Path(journal_dir), work_ref=work_ref, claim_id=claim_id,
            epoch=epoch, rel_path=proposal['rel_path'], content_bytes=target_bytes)
    finally:
        coord.revoke_token(work_ref, qualified_stop_proven=True)


def apply_doc_amendment(*, root, journal_dir, proposal, review_receipts, supervision_receipts,
                        active_pins=(), min_review_tier_rank=2, min_supervision_tier_rank=2,
                        require_explicit_tier=True, pool_gate_policy: Mapping | None = None) -> dict:
    quorum = verify_doc_amendment_quorum(proposal, review_receipts=review_receipts,
        supervision_receipts=supervision_receipts, min_review_tier_rank=min_review_tier_rank,
        min_supervision_tier_rank=min_supervision_tier_rank, require_explicit_tier=require_explicit_tier,
        pool_gate_policy=pool_gate_policy)
    path = _path(root, proposal['rel_path'])
    if not path.is_file() or _sha(path.read_bytes()) != proposal['base_sha256']:
        raise DocGovernanceError('base_doc_drift_detected')
    slot = _gate(root, proposal['doc_slot'], proposal['rel_path'], proposal['base_sha256'],
                 proposal['owner_role'], active_pins)
    if slot['blocking_pins']:
        raise DocGovernanceError('blocked_by_active_pin')
    if proposal['bound_code_paths'] and _bound_digest(root, proposal['bound_code_paths']) != proposal['bound_code_digest']:
        raise DocGovernanceError('bound_code_drift_detected')
    content = proposal['target_content_lf']
    target = (content.replace('\n', '\r\n') if proposal.get('preserve_crlf') else content).encode('utf-8')
    if _sha(target) != proposal['target_sha256']:
        raise DocGovernanceError('invalid_amendment_proposal')
    result = _commit(root, journal_dir, proposal, target)
    body = {'schema': APPLIED_SCHEMA, 'doc_slot': proposal['doc_slot'], 'rel_path': proposal['rel_path'],
        'proposal_digest': proposal['proposal_digest'], 'previous_sha256': proposal['base_sha256'],
        'applied_sha256': result['sha256'], 'wal_intent_id': result['intent_id'],
        'wal_epoch': result['epoch'], 'bound_code_digest': proposal['bound_code_digest'], 'quorum': quorum}
    return dict(body, applied_digest=_canonical(body))
