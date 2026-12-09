"""Cross-coordinator write-claim scope normalization and conflict checks."""

from __future__ import annotations

from collections.abc import Mapping

from .disjoint_writeset_claims import (
    ClaimConflictError,
    canonical_worktree_root,
    normalize_writeset,
    path_within_writeset,
    roots_overlap,
    writesets_overlap,
)
from .journal_fencing_primitives import FencingError, _wt_key


_IDENTITY_FIELDS = (
    "worktree_id",
    "canonical_worktree_root",
    "profile_id",
    "backend_pool_id",
)


def valid_stored_scope(scope) -> bool:
    """Return True when a persisted claim scope is structurally usable."""
    if scope is None:
        return True
    if not isinstance(scope, dict):
        return False
    for field in _IDENTITY_FIELDS:
        value = scope.get(field)
        if not isinstance(value, str) or not value.strip():
            return False
    write_set = scope.get("write_set")
    if not isinstance(write_set, list) or len(write_set) < 1:
        return False
    return all(isinstance(p, str) and bool(p.strip()) for p in write_set)


def normalize_claim_scope(claim_scope: Mapping) -> dict:
    """Normalize a caller-supplied claim scope into a canonical dict."""
    wt_id = str(claim_scope.get("worktree_id") or "").strip()
    prof = str(claim_scope.get("profile_id") or "").strip()
    pool = str(claim_scope.get("backend_pool_id") or "").strip()
    raw_root = claim_scope.get("canonical_worktree_root") or claim_scope.get(
        "worktree_root"
    )
    if not wt_id or not prof or not pool or not isinstance(raw_root, str):
        raise FencingError("invalid_claim_identity")
    try:
        canon_root = canonical_worktree_root(raw_root)
        norm_ws = list(normalize_writeset(claim_scope.get("write_set")))
    except ClaimConflictError as exc:
        raise FencingError(exc.code) from exc
    return {
        "worktree_id": wt_id,
        "canonical_worktree_root": canon_root,
        "write_set": norm_ws,
        "profile_id": prof,
        "backend_pool_id": pool,
    }


def valid_entry_scopes(entry: Mapping, cur_ep) -> bool:
    """Enforce bidirectional isolation between scoped and unscoped refs."""
    active_sc = entry.get("claim_scope")
    last_sc = entry.get("last_claim_scope")
    if not valid_stored_scope(active_sc) or not valid_stored_scope(last_sc):
        return False
    if cur_ep is None:
        return active_sc is None
    if active_sc is not None and last_sc is not None and active_sc != last_sc:
        return False
    if active_sc is None and last_sc is not None:
        return False
    return True


def resolve_retained_scope(
    entry: Mapping | None,
    claim_scope=None,
    local_scope=None,
    *,
    locally_initialized: bool = False,
) -> dict | None:
    """Resolve the scope to retain, enforcing monotonic non-expanding scopes."""
    prev = None
    entry_present = isinstance(entry, Mapping)
    if entry_present:
        stored = entry.get("claim_scope") or entry.get("last_claim_scope")
        if isinstance(stored, dict):
            if locally_initialized and local_scope is None:
                raise FencingError("claim_scope_escalation")
            prev = stored
        elif isinstance(local_scope, dict):
            raise FencingError("claim_scope_escalation")
    elif isinstance(local_scope, dict):
        prev = local_scope
    if claim_scope is None:
        return dict(prev) if isinstance(prev, dict) else None
    norm_new = normalize_claim_scope(claim_scope)
    if (entry_present or locally_initialized) and not isinstance(prev, dict):
        raise FencingError("claim_scope_escalation")
    if isinstance(prev, dict):
        if (
            norm_new["worktree_id"] != prev["worktree_id"]
            or norm_new["canonical_worktree_root"] != prev["canonical_worktree_root"]
        ):
            raise FencingError("claim_scope_escalation")
        if not all(
            path_within_writeset(p, prev["write_set"]) for p in norm_new["write_set"]
        ):
            raise FencingError("claim_scope_escalation")
    return norm_new


def ensure_no_active_scoped_peers(epochs: Mapping, *, target_ref: str) -> None:
    """Reject an unscoped claim when any peer epoch still holds a scope."""
    for ref, entry in epochs.items():
        if ref == target_ref:
            continue
        if entry.get("epoch") is None:
            continue
        if isinstance(entry.get("claim_scope"), dict):
            raise FencingError("unscoped_active_epoch_conflict")


def _active_peers(epochs: Mapping, target_ref: str) -> list[dict]:
    """Collect claim scopes of every active epoch other than the target."""
    peers = []
    for ref, entry in epochs.items():
        if ref == target_ref or entry.get("epoch") is None:
            continue
        scope = entry.get("claim_scope")
        if not isinstance(scope, dict):
            raise FencingError("unscoped_active_epoch_conflict")
        peers.append(scope)
    return peers


def check_shared_scope_conflicts(
    epochs: Mapping,
    *,
    target_ref: str,
    norm_scope: dict,
    global_max_parallel: int | None = None,
    pool_limits: Mapping | None = None,
) -> None:
    """Reject a claim whose scope collides with any active peer claim."""
    peers = _active_peers(epochs, target_ref)
    for peer in peers:
        if peer["worktree_id"] == norm_scope["worktree_id"] or roots_overlap(
            norm_scope["canonical_worktree_root"], peer["canonical_worktree_root"]
        ):
            raise FencingError("worktree_conflict")
        if writesets_overlap(norm_scope["write_set"], peer["write_set"]):
            raise FencingError("writeset_conflict")
    for peer in peers:
        if peer["profile_id"] == norm_scope["profile_id"]:
            raise FencingError("profile_busy")
    if global_max_parallel is not None and len(peers) >= global_max_parallel:
        raise FencingError("global_parallel_exceeded")
    pool = norm_scope["backend_pool_id"]
    if isinstance(pool_limits, Mapping) and pool in pool_limits:
        used = sum(1 for peer in peers if peer["backend_pool_id"] == pool)
        if used >= pool_limits[pool]:
            raise FencingError("pool_concurrency_exceeded")


def verify_write_against_stored_scope(entry: Mapping, worktree_root, rel_path: str) -> None:
    """Ensure a write stays inside the stored claim scope for its epoch."""
    scope = entry.get("claim_scope") or entry.get("last_claim_scope")
    if not isinstance(scope, dict):
        return
    if _wt_key(worktree_root) != scope["canonical_worktree_root"]:
        raise FencingError("worktree_conflict")
    try:
        ok = path_within_writeset(rel_path, scope["write_set"])
    except ClaimConflictError as exc:
        raise FencingError("undeclared_write_path") from exc
    if not ok:
        raise FencingError("undeclared_write_path")


def extract_active_scopes(epochs: Mapping) -> list[dict]:
    """Return active epoch claim scopes annotated with their ref metadata."""
    scopes = []
    for ref, entry in epochs.items():
        if entry.get("epoch") is None:
            continue
        if not isinstance(entry.get("claim_scope"), dict):
            continue
        scope = dict(entry["claim_scope"])
        scope["work_ref"] = ref
        scope["claim_id"] = entry["claim_id"]
        scope["epoch"] = entry["epoch"]
        scopes.append(scope)
    return scopes
