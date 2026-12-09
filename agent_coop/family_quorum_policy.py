'''Cross-family audit vote validation with tainted-origin and quorum checks.'''

import copy
import threading
from collections import Counter

AUDIT_SEATS = ('REVIEW-SPEC', 'REVIEW-QUALITY', 'SUP')
VALID_VERDICTS = ('PASS', 'CHANGES_REQUESTED', 'HOLD')
_TAINT_KEYS = (('families', 'origin_family'), ('actors', 'actor_id'), ('sessions', 'session_id'))
_IDENTITY_FIELDS = ('origin_family', 'actor_id', 'session_id')
_COLLISION_FIELDS = ('seat',) + _IDENTITY_FIELDS


def _nonempty_str(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _clean_id(value) -> str | None:
    '''Return the canonical identity string, or None when it carries no identity.'''
    if isinstance(value, str) and (s := value.strip()) and s != 'unknown':
        return s
    return None


def _normalize_audit_seats(audit_seats) -> tuple[str, ...]:
    '''Return a validated immutable tuple of unique non-empty audit seats.'''
    if isinstance(audit_seats, (str, bytes)) or not hasattr(audit_seats, '__iter__'):
        raise ValueError('invalid_audit_seats')
    seats = tuple(audit_seats)
    if not seats or not all(_nonempty_str(seat) for seat in seats):
        raise ValueError('invalid_audit_seats')
    if len(set(seats)) != len(seats):
        raise ValueError('invalid_audit_seats')
    return seats


def _valid_identity(value) -> bool:
    return _clean_id(value) is not None


def _is_tainted(identity, tainted_origins) -> bool:
    '''Return True when a cleaned identity component appears in any taint bucket.'''
    tainted = tainted_origins or {}
    for value, key in zip(identity, ('families', 'actors', 'sessions')):
        cleaned = _clean_id(value)
        if cleaned is None:
            continue
        if cleaned in {_clean_id(item) for item in tainted.get(key, ()) or ()}:
            return True
    return False


def _identity_collides(other, identity) -> bool:
    pairs = zip(identity, _IDENTITY_FIELDS)
    return any(_clean_id(other.get(field)) == value for value, field in pairs)


def compute_tainted_origins(author_attempts, prior_tainted=None) -> dict:
    '''Merge prior taint with canonicalized origins from author attempts.'''
    buckets = {key: set() for key, _ in _TAINT_KEYS}
    prior = prior_tainted or {}
    for key, _ in _TAINT_KEYS:
        for value in prior.get(key) or ():
            if value is None:
                continue
            cleaned = _clean_id(value)
            if cleaned is None:
                raise ValueError('invalid_author_attempt_identity')
            buckets[key].add(cleaned)
    for attempt in author_attempts or ():
        for key, field in _TAINT_KEYS:
            source = attempt if isinstance(attempt, dict) else {}
            cleaned = _clean_id(source.get(field))
            if cleaned is None:
                raise ValueError('invalid_author_attempt_identity')
            buckets[key].add(cleaned)
    return {key: frozenset(values) for key, values in buckets.items()}


def _check_siblings(seat, identity, active_sibling_votes):
    siblings = active_sibling_votes.values() if isinstance(active_sibling_votes, dict) else active_sibling_votes
    for other in siblings or ():
        if other.get('seat') == seat:
            return (False, 'duplicate_seat_vote')
        if _identity_collides(other, identity):
            return (False, 'sibling_family_collision')
    return (True, 'ok')


def validate_vote_submission(
    vote, tainted_origins, active_sibling_votes,
    expected_input_digest, expected_policy_digest, *, audit_seats=AUDIT_SEATS,
) -> tuple[bool, str]:
    '''Return (ok, reason) for a single vote against quorum rules.'''
    digests = (expected_input_digest, expected_policy_digest)
    if not all(_nonempty_str(value) for value in digests):
        return (False, 'invalid_expected_digest')
    seat = vote.get('seat')
    if seat not in audit_seats:
        return (False, 'invalid_seat')
    if vote.get('verdict') not in VALID_VERDICTS:
        return (False, 'invalid_verdict')
    identity = tuple(_clean_id(vote.get(field)) for field in _IDENTITY_FIELDS)
    if None in identity:
        return (False, 'unknown_vote_identity')
    if vote.get('input_digest') != digests[0] or vote.get('policy_digest') != digests[1]:
        return (False, 'stale_input_or_policy')
    if _is_tainted(identity, tainted_origins):
        return (False, 'tainted_author_origin')
    return _check_siblings(seat, identity, active_sibling_votes)


def submit_vote_atomic(
    lock, get_tainted_fn, recorded_votes_list,
    vote, expected_input_digest, expected_policy_digest, *, audit_seats=AUDIT_SEATS,
) -> tuple[bool, str]:
    '''Validate and append an isolated vote copy while holding the supplied lock.'''
    with lock:
        vote_copy = copy.deepcopy(vote)
        ok, reason = validate_vote_submission(
            vote_copy, get_tainted_fn(), recorded_votes_list,
            expected_input_digest, expected_policy_digest, audit_seats=audit_seats,
        )
        if ok:
            recorded_votes_list.append(vote_copy)
        return (ok, reason)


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


def _recount_votes(
    completed_votes, tainted_origins,
    expected_input_digest, expected_policy_digest, audit_seats,
):
    counted_votes, retired_votes, conflicted_seats = {}, [], set()
    for vote in completed_votes or ():
        seat = vote.get('seat')
        siblings = [v for s, v in counted_votes.items() if s != seat]
        ok, reason = validate_vote_submission(
            vote, tainted_origins, siblings,
            expected_input_digest, expected_policy_digest, audit_seats=audit_seats,
        )
        if not ok:
            _retire(retired_votes, vote, reason)
            continue
        _apply_vote(vote, seat, counted_votes, conflicted_seats, retired_votes)
    return counted_votes, retired_votes


def _claim_is_invalid(claim, counts, tainted_origins, counted_votes) -> bool:
    identity = tuple(_clean_id(claim.get(field)) for field in _IDENTITY_FIELDS)
    if None in identity:
        return True
    if _is_tainted(identity, tainted_origins):
        return True
    if any(_identity_collides(vote, identity) for vote in counted_votes.values()):
        return True
    return any(
        counts[field][_clean_id(claim.get(field)) if field != 'seat' else claim.get('seat')] > 1
        for field in _COLLISION_FIELDS
        if field == 'seat' or _clean_id(claim.get(field)) is not None
    )


def _invalidate_claims(inflight_claims, tainted_origins, counted_votes, audit_seats):
    claims = [
        claim for claim in inflight_claims or ()
        if isinstance(claim, dict)
        and claim.get('occupancy') == 'held'
        and claim.get('seat') in audit_seats
    ]
    counts = {
        field: Counter(
            _clean_id(c.get(field)) if field != 'seat' else c.get('seat')
            for c in claims
            if field == 'seat' or _clean_id(c.get(field)) is not None
        )
        for field in _COLLISION_FIELDS
    }
    return [
        claim.get('claim_id')
        for claim in claims
        if _claim_is_invalid(claim, counts, tainted_origins, counted_votes)
    ]


def _open_blocking_findings(prior_findings, counted_votes):
    open_findings = []
    for finding in prior_findings or ():
        if finding.get('severity') != 'blocking' or finding.get('closed'):
            continue
        counted = counted_votes.get(finding.get('source_seat'))
        closed_ids = () if counted is None else counted.get('closed_finding_ids') or ()
        if finding.get('finding_id') not in closed_ids:
            open_findings.append(finding)
    return open_findings


def revalidate_quorum_state(
    completed_votes, inflight_claims, tainted_origins,
    expected_input_digest, expected_policy_digest, prior_findings,
    *, audit_seats=AUDIT_SEATS,
) -> dict:
    '''Recompute quorum state and return an isolated deep-copied snapshot.'''
    seats = _normalize_audit_seats(audit_seats)
    counted_votes, retired_votes = _recount_votes(
        completed_votes, tainted_origins,
        expected_input_digest, expected_policy_digest, seats,
    )
    invalidated_claim_ids = _invalidate_claims(
        inflight_claims, tainted_origins, counted_votes, seats
    )
    open_blocking_findings = _open_blocking_findings(prior_findings, counted_votes)
    seats_pass = bool(seats) and all(counted_votes.get(seat, {}).get('verdict') == 'PASS' for seat in seats)
    quorum_passed = not open_blocking_findings and seats_pass
    return {
        'counted_votes': copy.deepcopy(counted_votes),
        'retired_votes': copy.deepcopy(retired_votes),
        'invalidated_claim_ids': copy.deepcopy(invalidated_claim_ids),
        'open_blocking_findings': copy.deepcopy(open_blocking_findings),
        'quorum_passed': quorum_passed,
    }


class QuorumStateController:
    '''Authoritative shared lock and monotonic taint state for one quorum round.'''

    def __init__(
        self, expected_input_digest, expected_policy_digest,
        *, initial_tainted=None, initial_claims=None, prior_findings=None,
        audit_seats=AUDIT_SEATS,
    ):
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
            attempt_copy = copy.deepcopy(attempt)
            self._tainted = compute_tainted_origins([attempt_copy], prior_tainted=self._tainted)
            return dict(self._tainted)

    def submit_vote(self, vote: dict) -> tuple[bool, str]:
        with self.lock:
            vote_copy = copy.deepcopy(vote)
            active_counted, _ = _recount_votes(
                self._votes, self._tainted, self.expected_input_digest,
                self.expected_policy_digest, self.audit_seats,
            )
            ok, reason = validate_vote_submission(
                vote_copy, self._tainted, active_counted,
                self.expected_input_digest, self.expected_policy_digest,
                audit_seats=self.audit_seats,
            )
            if ok:
                self._votes.append(vote_copy)
            return (ok, reason)

    def evaluate(self) -> dict:
        with self.lock:
            state = revalidate_quorum_state(
                self._votes, self._claims, self._tainted,
                self.expected_input_digest, self.expected_policy_digest,
                self._findings, audit_seats=self.audit_seats,
            )
            return copy.deepcopy(state)
