"""Disjoint write-set claims with isolated worktrees and read-only audit seats."""

from __future__ import annotations

import copy
import os
import secrets
import threading
from collections.abc import Mapping

_RESERVED_BASE_NAMES = frozenset({"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)})


class ClaimConflictError(RuntimeError):
    """Raised when a claim cannot be admitted, stored, or released."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


def _fold(path: str) -> str:
    return path.casefold()


def _validate_segment(segment: str) -> None:
    """Reject aliasing or ambiguous windows path segments."""
    if not segment or segment in (".", "..") or segment != segment.strip():
        raise ClaimConflictError("invalid_writeset_path")
    if segment.endswith(".") or "\\" in segment or ":" in segment or "~" in segment:
        raise ClaimConflictError("invalid_writeset_path")
    if segment.split(".", 1)[0].strip().upper() in _RESERVED_BASE_NAMES:
        raise ClaimConflictError("invalid_writeset_path")


def normalize_rel_path(rel_path: str) -> str:
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise ClaimConflictError("invalid_writeset_path")
    if os.path.isabs(rel_path) or os.path.splitdrive(rel_path)[0]:
        raise ClaimConflictError("invalid_writeset_path")
    if rel_path[0] in "/\\:" or rel_path[-1] in "/\\:":
        raise ClaimConflictError("invalid_writeset_path")
    segments = rel_path.split("/")
    for segment in segments:
        _validate_segment(segment)
    return "/".join(segments)


def normalize_writeset(paths) -> tuple[str, ...]:
    if isinstance(paths, (str, bytes)) or not hasattr(paths, "__iter__"):
        raise ClaimConflictError("empty_writeset")
    try:
        raw_items = list(paths)
    except TypeError:
        raise ClaimConflictError("empty_writeset") from None
    if not raw_items:
        raise ClaimConflictError("empty_writeset")
    normalized = sorted((normalize_rel_path(item) for item in raw_items),
                        key=lambda path: (path.count("/"), _fold(path), path))
    kept: list[str] = []
    for path in normalized:
        if not any(_fold(path) == _fold(root) or _fold(path).startswith(_fold(root) + "/") for root in kept):
            kept.append(path)
    return tuple(kept)


def paths_overlap(path_a: str, path_b: str) -> bool:
    fa = _fold(normalize_rel_path(path_a))
    fb = _fold(normalize_rel_path(path_b))
    return fa == fb or fa.startswith(fb + "/") or fb.startswith(fa + "/")


def writesets_overlap(paths_a, paths_b) -> bool:
    left = normalize_writeset(paths_a)
    right = normalize_writeset(paths_b)
    return any(paths_overlap(a, b) for a in left for b in right)


def path_within_writeset(rel_path: str, writeset) -> bool:
    target = _fold(normalize_rel_path(rel_path))
    roots = normalize_writeset(writeset)
    return any(target == _fold(root) or target.startswith(_fold(root) + "/") for root in roots)


def resolve_worktree_root(worktree_root: str) -> str:
    """Resolve a worktree root to an exact absolute filesystem path."""
    if not isinstance(worktree_root, str):
        raise ClaimConflictError("invalid_worktree_root")
    text = worktree_root.strip()
    if not text or text.lower() == "unknown":
        raise ClaimConflictError("invalid_worktree_root")
    resolved = os.path.realpath(os.path.abspath(text))
    if len(resolved) == 2 and resolved[1] == ":":
        resolved += os.sep
    return resolved


def canonical_worktree_root(worktree_root: str) -> str:
    norm = resolve_worktree_root(worktree_root).replace("\\", "/")
    if len(norm) > 1 and not (len(norm) == 3 and norm[1:] == ":/"):
        norm = norm.rstrip("/")
    return norm.casefold()


def roots_overlap(root_a: str, root_b: str) -> bool:
    if root_a == root_b:
        return True
    pa = root_a if root_a.endswith("/") else root_a + "/"
    pb = root_b if root_b.endswith("/") else root_b + "/"
    return root_a.startswith(pb) or root_b.startswith(pa)


def _clean_identities(*values) -> tuple[str, ...]:
    cleaned: list[str] = []
    for value in values:
        if not isinstance(value, str):
            raise ClaimConflictError("invalid_claim_identity")
        text = value.strip()
        if not text or text == "unknown":
            raise ClaimConflictError("invalid_claim_identity")
        cleaned.append(text)
    return tuple(cleaned)


def _check_pool_limits(pool_limits, pool_id: str) -> None:
    if pool_limits is None:
        return
    if not isinstance(pool_limits, Mapping):
        raise ValueError("invalid_pool_limits")
    if pool_id in pool_limits and (type(pool_limits[pool_id]) is not int or pool_limits[pool_id] < 0):
        raise ValueError("invalid_pool_limits")


class DisjointWriteSetClaimManager:
    """Thread-safe registry of disjoint write claims and audit seats."""

    def __init__(self, *, global_max_parallel: int = 4):
        if type(global_max_parallel) is not int or global_max_parallel < 1:
            raise ValueError("invalid_global_max_parallel")
        self.global_max_parallel = global_max_parallel
        self._lock = threading.RLock()
        self._active: dict[str, dict] = {}
        self._max_epoch: dict[str, int] = {}
        self._prev_max_by_claim: dict[str, int] = {}
        self._seq = 0
        self._manager_id = secrets.token_hex(6)

    def can_claim_write(self, work_ref: str, *, write_set, worktree_id: str, backend_pool_id: str, profile_id: str, pool_limits: Mapping[str, int] | None = None, worktree_root: str | None = None) -> tuple[bool, str]:
        try:
            ref, wt, pool, prof = _clean_identities(work_ref, worktree_id, backend_pool_id, profile_id)
        except ClaimConflictError:
            return False, "invalid_claim_identity"
        try:
            norm_ws = normalize_writeset(write_set)
            canon_root = canonical_worktree_root(worktree_root)
        except ClaimConflictError as err:
            return False, err.code
        _check_pool_limits(pool_limits, pool)
        with self._lock:
            code = self._write_admission_code(ref, prof, wt, norm_ws, pool, pool_limits, canon_root)
        if code is None:
            return True, "ok"
        return False, code

    def _write_admission_code(self, ref, prof, worktree, norm_ws, pool, limits, canon_root: str):
        held = [claim for claim in self._active.values() if claim["occupancy"] == "held"]
        for claim in held:
            if claim["work_ref"] == ref:
                return "work_ref_already_held"
            if claim["profile_id"] == prof:
                return "profile_busy"
        writes = [claim for claim in held if claim["mode"] == "write"]
        for claim in writes:
            if claim["worktree_id"] == worktree:
                return "worktree_conflict"
            if roots_overlap(canon_root, claim["canonical_worktree_root"]):
                return "worktree_conflict"
            if writesets_overlap(norm_ws, claim["write_set"]):
                return "writeset_conflict"
        if len(writes) >= self.global_max_parallel:
            return "global_parallel_exceeded"
        if limits is not None and pool in limits:
            used = sum(1 for claim in held if claim["backend_pool_id"] == pool)
            if used >= limits[pool]:
                return "pool_concurrency_exceeded"
        return None

    def _store_claim(self, mode, ref, write_set, pool_id, profile_id, min_epoch: int = 1, **extra):
        if type(min_epoch) is not int or min_epoch < 1:
            raise ClaimConflictError("invalid_min_epoch")
        self._seq += 1
        claim_id = f"claim-{self._manager_id}-{self._seq}"
        prev = self._max_epoch.get(ref, 0)
        epoch = max(min_epoch, prev + 1)
        self._max_epoch[ref] = epoch
        self._prev_max_by_claim[claim_id] = prev
        claim = {
            "claim_id": claim_id,
            "mode": mode,
            "work_ref": ref,
            "epoch": epoch,
            "write_set": write_set,
            "backend_pool_id": pool_id,
            "profile_id": profile_id,
            "occupancy": "held",
        }
        claim.update(extra)
        self._active[claim["claim_id"]] = claim
        return claim

    def acquire_write_claim(self, work_ref: str, *, write_set, worktree_id: str, backend_pool_id: str, profile_id: str, pool_limits: Mapping[str, int] | None = None, worktree_root: str | None = None, min_epoch: int = 1) -> dict:
        with self._lock:
            ok, code = self.can_claim_write(work_ref, write_set=write_set, worktree_id=worktree_id, backend_pool_id=backend_pool_id, profile_id=profile_id, pool_limits=pool_limits, worktree_root=worktree_root)
            if not ok:
                raise ClaimConflictError(code)
            ref, wt, pool, prof = _clean_identities(work_ref, worktree_id, backend_pool_id, profile_id)
            canon_root = canonical_worktree_root(worktree_root)
            claim = self._store_claim("write", ref, normalize_writeset(write_set), pool, prof, min_epoch=min_epoch, worktree_id=wt, canonical_worktree_root=canon_root)
            return copy.deepcopy(claim)

    def _audit_admission_code(self, ref, parent, seat, prof, pool, limits):
        held = [claim for claim in self._active.values() if claim["occupancy"] == "held"]
        for claim in held:
            if claim["work_ref"] == ref:
                return "work_ref_already_held"
            if claim["profile_id"] == prof:
                return "profile_busy"
            if claim["mode"] == "readonly_audit" and (claim["review_parent_ref"], claim["seat"]) == (parent, seat):
                return "seat_already_held"
        if limits is not None and pool in limits:
            used = sum(1 for claim in held if claim["backend_pool_id"] == pool)
            if used >= limits[pool]:
                return "pool_concurrency_exceeded"
        return None

    def acquire_readonly_audit_claim(self, work_ref: str, *, review_parent_ref: str, seat: str, backend_pool_id: str, profile_id: str, pool_limits: Mapping[str, int] | None = None) -> dict:
        with self._lock:
            ref, parent, seat_id, pool, prof = _clean_identities(work_ref, review_parent_ref, seat, backend_pool_id, profile_id)
            _check_pool_limits(pool_limits, pool)
            code = self._audit_admission_code(ref, parent, seat_id, prof, pool, pool_limits)
            if code is not None:
                raise ClaimConflictError(code)
            claim = self._store_claim("readonly_audit", ref, (), pool, prof, review_parent_ref=parent, seat=seat_id)
            return copy.deepcopy(claim)

    def release_claim(self, claim_id: str, *, qualified_stop_proven: bool) -> dict:
        with self._lock:
            if qualified_stop_proven is not True:
                raise ClaimConflictError("stop_unproven")
            claim = self._active.pop(claim_id, None)
            self._prev_max_by_claim.pop(claim_id, None)
            if claim is None:
                raise ClaimConflictError("unknown_or_released_claim")
            claim["occupancy"] = "released"
            return copy.deepcopy(claim)

    def sync_claim_epoch(self, claim_id: str, epoch: int) -> dict:
        with self._lock:
            if type(epoch) is not int or epoch < 1:
                raise ClaimConflictError("invalid_min_epoch")
            claim = self._active.get(claim_id)
            if claim is None:
                raise ClaimConflictError("unknown_or_released_claim")
            claim["epoch"] = epoch
            self._max_epoch[claim["work_ref"]] = max(self._max_epoch.get(claim["work_ref"], 0), epoch)
            return copy.deepcopy(claim)

    def rollback_claim(self, claim_id: str) -> None:
        with self._lock:
            claim = self._active.pop(claim_id, None)
            prev = self._prev_max_by_claim.pop(claim_id, None)
            if claim is not None and prev is not None:
                if prev == 0:
                    self._max_epoch.pop(claim["work_ref"], None)
                else:
                    self._max_epoch[claim["work_ref"]] = prev

    def active_claims(self) -> list[dict]:
        with self._lock:
            return [copy.deepcopy(claim) for claim in self._active.values()]

    def active_pool_counts(self) -> dict[str, int]:
        with self._lock:
            counts: dict[str, int] = {}
            for claim in self._active.values():
                pool = claim["backend_pool_id"]
                counts[pool] = counts.get(pool, 0) + 1
            return counts
