'''Cross-family audit vote validation with tainted-origin and quorum checks.'''

import copy
import threading
from collections import Counter

AUDIT_SEATS = ('REVIEW-SPEC', 'REVIEW-QUALITY', 'SUP')
VALID_VERDICTS = ('PASS', 'CHANGES_REQUESTED', 'HOLD')
_AUDIT_TIER_RANK = {'tier_s1': 3, 'tier_s': 2, 'tier_s2': 1}
_TAINT_KEYS = (('families', 'origin_family'), ('actors', 'actor_id'), ('sessions', 'session_id'))
_IDENTITY_FIELDS = ('origin_family', 'actor_id', 'session_id')
_COLLISION_FIELDS = ('seat',) + _IDENTITY_FIELDS


def _nonempty_str(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _clean_id(value) -> str | None:
    '''Return canonical identity, or None when absent.'''
    if isinstance(value, str) and (s := value.strip()) and s != 'unknown':
        return s
    return None


def _normalize_audit_seats(audit_seats) -> tuple[str, ...]:
    '''Return unique, validated audit seats.'''
    if isinstance(audit_seats, (str, bytes)) or not hasattr(audit_seats, '__iter__'):
        raise ValueError('invalid_audit_seats')
    seats = tuple(audit_seats)
    if not seats or not all(_nonempty_str(seat) for seat in seats) or len(set(seats)) != len(seats):
        raise ValueError('invalid_audit_seats')
    return seats


def _validate_vote_rank_args(min_audit_rank, require_explicit_tier):
    if (type(min_audit_rank) is not int or not 2 <= min_audit_rank <= 3
            or type(require_explicit_tier) is not bool):
        raise ValueError('auditor_capability_floor_violation')


def _vote_tier_ok(vote: dict, min_audit_rank: int, require_explicit_tier: bool) -> bool:
    present = [vote[k] for k in ('capability_tier', 'tier') if k in vote]
    if present:
        return min(_AUDIT_TIER_RANK.get(v, 0) for v in present) >= min_audit_rank
    return not (require_explicit_tier or min_audit_rank > 2)


def _valid_identity(value) -> bool:
    return _clean_id(value) is not None


def _is_tainted(identity, tainted_origins) -> bool:
    '''Check whether any cleaned identity occurs in a taint bucket.'''
    tainted = tainted_origins or {}
    for value, key in zip(identity, ('families', 'actors', 'sessions')):
        cleaned = _clean_id(value)
        if cleaned is not None and cleaned in {_clean_id(item) for item in tainted.get(key, ()) or ()}:
            return True
    return False


def _identity_collides(other, identity) -> bool:
    return any(_clean_id(other.get(field)) == value for value, field in zip(identity, _IDENTITY_FIELDS))


def compute_tainted_origins(author_attempts, prior_tainted=None) -> dict:
    '''Merge prior taint with canonicalized author origins.'''
    buckets = {key: set() for key, _ in _TAINT_KEYS}
    for key, _ in _TAINT_KEYS:
        for value in (prior_tainted or {}).get(key) or ():
            cleaned = _clean_id(value)
            if value is not None and cleaned is None:
                raise ValueError('invalid_author_attempt_identity')
            if cleaned is not None:
                buckets[key].add(cleaned)
    for attempt in author_attempts or ():
        source = attempt if isinstance(attempt, dict) else {}
        for key, field in _TAINT_KEYS:
            cleaned = _clean_id(source.get(field))
            if cleaned is None:
                raise ValueError('invalid_author_attempt_identity')
            buckets[key].add(cleaned)
    return {key: frozenset(values) for key, values in buckets.items()}


def _check_siblings(seat, identity, active_sibling_votes):
    siblings = active_sibling_votes.values() if isinstance(active_sibling_votes, dict) else active_sibling_votes
    for other in siblings or ():
        if other.get('seat') == seat:
            return False, 'duplicate_seat_vote'
        if _identity_collides(other, identity):
            return False, 'sibling_family_collision'
    return True, 'ok'


def validate_vote_submission(vote, tainted_origins, active_sibling_votes,
                             expected_input_digest, expected_policy_digest, *, audit_seats=AUDIT_SEATS,
                             min_audit_rank: int = 2,
                             require_explicit_tier: bool = False) -> tuple[bool, str]:
    '''Validate a vote against quorum rules.'''
    _validate_vote_rank_args(min_audit_rank, require_explicit_tier)
    if not isinstance(vote, dict):
        return False, 'invalid_vote'
    if not _vote_tier_ok(vote, min_audit_rank, require_explicit_tier):
        return False, 'insufficient_auditor_capability_tier'
    digests = (expected_input_digest, expected_policy_digest)
    if not all(_nonempty_str(value) for value in digests):
        return False, 'invalid_expected_digest'
    seat = vote.get('seat')
    if seat not in audit_seats:
        return False, 'invalid_seat'
    if vote.get('verdict') not in VALID_VERDICTS:
        return False, 'invalid_verdict'
    identity = tuple(_clean_id(vote.get(field)) for field in _IDENTITY_FIELDS)
    if None in identity:
        return False, 'unknown_vote_identity'
    if vote.get('input_digest') != digests[0] or vote.get('policy_digest') != digests[1]:
        return False, 'stale_input_or_policy'
    if _is_tainted(identity, tainted_origins):
        return False, 'tainted_author_origin'
    return _check_siblings(seat, identity, active_sibling_votes)


def submit_vote_atomic(lock, get_tainted_fn, recorded_votes_list, vote,
                       expected_input_digest, expected_policy_digest, *, audit_seats=AUDIT_SEATS,
                       min_audit_rank: int = 2,
                       require_explicit_tier: bool = False) -> tuple[bool, str]:
    '''Validate and append an isolated vote copy while holding the lock.'''
    _validate_vote_rank_args(min_audit_rank, require_explicit_tier)
    with lock:
        vote_copy = copy.deepcopy(vote)
        ok, reason = validate_vote_submission(vote_copy, get_tainted_fn(), recorded_votes_list,
            expected_input_digest, expected_policy_digest, audit_seats=audit_seats,
            min_audit_rank=min_audit_rank, require_explicit_tier=require_explicit_tier)
        if ok:
            recorded_votes_list.append(vote_copy)
        return ok, reason


def _retire(retired_votes, vote, reason) -> None:
    retired_votes.append({'vote_id': vote.get('vote_id'), 'seat': vote.get('seat'), 'reason': reason})


def _apply_vote(vote, seat, counted_votes, conflicted_seats, retired_votes):
    if seat in conflicted_seats:
        _retire(retired_votes, vote, 'conflicting_duplicate_seat_votes')
        return
    existing = counted_votes.get(seat)
    if existing is None:
        counted_votes[seat] = vote
        return
    _retire(retired_votes, vote, 'duplicate_seat_vote')
    if existing.get('verdict') != vote.get('verdict'):
        counted_votes.pop(seat, None)
        _retire(retired_votes, existing, 'conflicting_duplicate_seat_votes')
        conflicted_seats.add(seat)


def _recount_votes(completed_votes, tainted_origins, expected_input_digest,
                   expected_policy_digest, audit_seats, min_audit_rank=2,
                   require_explicit_tier=False):
    _validate_vote_rank_args(min_audit_rank, require_explicit_tier)
    counted, retired, conflicted = {}, [], set()
    for vote in completed_votes or ():
        seat = vote.get('seat')
        siblings = [v for key, v in counted.items() if key != seat]
        ok, reason = validate_vote_submission(vote, tainted_origins, siblings,
            expected_input_digest, expected_policy_digest, audit_seats=audit_seats,
            min_audit_rank=min_audit_rank, require_explicit_tier=require_explicit_tier)
        if ok:
            _apply_vote(vote, seat, counted, conflicted, retired)
        else:
            _retire(retired, vote, reason)
    return counted, retired


def _claim_is_invalid(claim, counts, tainted_origins, counted_votes) -> bool:
    identity = tuple(_clean_id(claim.get(field)) for field in _IDENTITY_FIELDS)
    if None in identity or _is_tainted(identity, tainted_origins):
        return True
    if any(_identity_collides(vote, identity) for vote in counted_votes.values()):
        return True
    return any(counts[field][_clean_id(claim.get(field)) if field != 'seat' else claim.get('seat')] > 1
        for field in _COLLISION_FIELDS if field == 'seat' or _clean_id(claim.get(field)) is not None)


def _invalidate_claims(inflight_claims, tainted_origins, counted_votes, audit_seats):
    claims = [c for c in inflight_claims or () if isinstance(c, dict)
              and c.get('occupancy') == 'held' and c.get('seat') in audit_seats]
    counts = {field: Counter(_clean_id(c.get(field)) if field != 'seat' else c.get('seat')
        for c in claims if field == 'seat' or _clean_id(c.get(field)) is not None)
        for field in _COLLISION_FIELDS}
    return [c.get('claim_id') for c in claims
            if _claim_is_invalid(c, counts, tainted_origins, counted_votes)]


def _open_blocking_findings(prior_findings, counted_votes):
    opened = []
    for finding in prior_findings or ():
        if finding.get('severity') != 'blocking' or finding.get('closed'):
            continue
        vote = counted_votes.get(finding.get('source_seat'))
        closed = () if vote is None else vote.get('closed_finding_ids') or ()
        if finding.get('finding_id') not in closed:
            opened.append(finding)
    return opened


def revalidate_quorum_state(completed_votes, inflight_claims, tainted_origins,
                             expected_input_digest, expected_policy_digest, prior_findings,
                             *, audit_seats=AUDIT_SEATS, min_audit_rank: int = 2,
                             require_explicit_tier: bool = False) -> dict:
    '''Recompute quorum state and return a copied snapshot.'''
    _validate_vote_rank_args(min_audit_rank, require_explicit_tier)
    seats = _normalize_audit_seats(audit_seats)
    counted, retired = _recount_votes(completed_votes, tainted_origins,
        expected_input_digest, expected_policy_digest, seats, min_audit_rank, require_explicit_tier)
    invalidated = _invalidate_claims(inflight_claims, tainted_origins, counted, seats)
    opened = _open_blocking_findings(prior_findings, counted)
    passed = bool(seats) and all(counted.get(s, {}).get('verdict') == 'PASS' for s in seats)
    return {'counted_votes': copy.deepcopy(counted), 'retired_votes': copy.deepcopy(retired),
        'invalidated_claim_ids': copy.deepcopy(invalidated),
        'open_blocking_findings': copy.deepcopy(opened), 'quorum_passed': passed and not opened}


class QuorumStateController:
    '''Shared lock and monotonic taint state for one quorum round.'''

    def __init__(self, expected_input_digest, expected_policy_digest, *, initial_tainted=None,
                 initial_claims=None, prior_findings=None, audit_seats=AUDIT_SEATS,
                 min_audit_rank: int = 2, require_explicit_tier: bool = False):
        _validate_vote_rank_args(min_audit_rank, require_explicit_tier)
        self.min_audit_rank = min_audit_rank
        self.require_explicit_tier = require_explicit_tier
        self.expected_input_digest = expected_input_digest
        self.expected_policy_digest = expected_policy_digest
        self.audit_seats = _normalize_audit_seats(audit_seats)
        self.lock = threading.RLock()
        self._tainted = compute_tainted_origins((), prior_tainted=initial_tainted)
        self._votes = []
        self._claims = copy.deepcopy(list(initial_claims or ()))
        self._findings = copy.deepcopy(list(prior_findings or ()))

    def _current_tainted(self):
        return self._tainted

    def record_author_attempt(self, attempt: dict) -> dict:
        with self.lock:
            copied = copy.deepcopy(attempt)
            self._tainted = compute_tainted_origins([copied], prior_tainted=self._tainted)
            return dict(self._tainted)

    def submit_vote(self, vote: dict) -> tuple[bool, str]:
        with self.lock:
            copied = copy.deepcopy(vote)
            active, _ = _recount_votes(self._votes, self._tainted, self.expected_input_digest,
                self.expected_policy_digest, self.audit_seats, self.min_audit_rank, self.require_explicit_tier)
            result = validate_vote_submission(copied, self._tainted, active,
                self.expected_input_digest, self.expected_policy_digest, audit_seats=self.audit_seats,
                min_audit_rank=self.min_audit_rank, require_explicit_tier=self.require_explicit_tier)
            if result[0]:
                self._votes.append(copied)
            return result

    def evaluate(self) -> dict:
        with self.lock:
            return copy.deepcopy(revalidate_quorum_state(self._votes, self._claims, self._tainted,
                self.expected_input_digest, self.expected_policy_digest, self._findings,
                audit_seats=self.audit_seats, min_audit_rank=self.min_audit_rank,
                require_explicit_tier=self.require_explicit_tier))
