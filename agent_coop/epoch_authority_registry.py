"""Authoritative cross-coordinator epoch registry persisted in epochs.json."""
import json
import os
import pathlib
import secrets
import tempfile
import threading
from .journal_fencing_primitives import (FencingError, _lock_journal_file, _pin_and_ensure_parents, _read_nofollow_bytes, _reject_link, resolve_anchored_migration_verifier, _wt_key)
from .shared_claim_scope import (check_shared_scope_conflicts, ensure_no_active_scoped_peers, extract_active_scopes, resolve_retained_scope, valid_entry_scopes, verify_write_against_stored_scope)
EPOCHS_NAME = "epochs.json"
def write_temp_atomic(target: pathlib.Path, payload: bytes) -> str:
    handle, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".fenced-")
    try:
        stream = os.fdopen(handle, "wb")
    except BaseException:
        os.close(handle)
        os.unlink(tmp_name)
        raise
    try:
        with stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        os.unlink(tmp_name)
        raise
    return tmp_name
def _entry(claim_id, epoch, max_epoch, owner_id, claim_scope=None, last_claim_scope=None, prev_entry=None) -> dict:
    payload = {"claim_id": claim_id, "epoch": epoch, "max_epoch": max_epoch, "owner_id": owner_id}
    if claim_scope is not None:
        payload["claim_scope"] = claim_scope
    if (eff_last := claim_scope if claim_scope is not None else last_claim_scope) is not None:
        payload["last_claim_scope"] = eff_last
    seen = list((prev_entry or {}).get("seen_claims") or ())
    for cid in ((prev_entry or {}).get("claim_id"), claim_id):
        if cid and isinstance(cid, str) and cid.strip() and cid not in seen:
            seen.append(cid)
    return payload if not seen else {**payload, "seen_claims": seen}
def _valid_entry(entry) -> bool:
    if not isinstance(entry, dict):
        return False
    max_ep, owner = entry.get("max_epoch"), entry.get("owner_id")
    if type(max_ep) is not int or max_ep < 1 or not isinstance(owner, str) or not owner.strip():
        return False
    if "seen_claims" in entry and not (isinstance(entry.get("seen_claims"), list)
            and all(isinstance(x, str) and bool(x.strip()) for x in entry.get("seen_claims"))):
        return False
    cur_ep, claim = entry.get("epoch"), entry.get("claim_id")
    if not valid_entry_scopes(entry, cur_ep): return False
    if cur_ep is None:
        return claim is None
    return type(cur_ep) is int and 1 <= cur_ep <= max_ep and isinstance(claim, str) and bool(claim.strip())
def load_epochs_unlocked(journal: pathlib.Path) -> dict:
    raw = _read_nofollow_bytes(journal / EPOCHS_NAME)
    if raw is None:
        return {}
    try:
        epochs = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise FencingError("corrupt_epoch_registry")
    if not isinstance(epochs, dict):
        raise FencingError("corrupt_epoch_registry")
    for key, value in epochs.items():
        if not isinstance(key, str) or not key or not _valid_entry(value):
            raise FencingError("corrupt_epoch_registry")
    return epochs
def save_epochs_unlocked(journal: pathlib.Path, epochs: dict) -> None:
    path = pathlib.Path(journal) / EPOCHS_NAME
    payload = json.dumps(epochs, sort_keys=True).encode("utf-8")
    os.replace(write_temp_atomic(path, payload), path)
def _check_work_ref(work_ref) -> None:
    if not isinstance(work_ref, str) or not work_ref:
        raise FencingError("invalid_work_ref")
def _validate_peer_isolation(epochs, work_ref, eff_scope, global_max_parallel=None, pool_limits=None) -> None:
    if eff_scope is not None:
        check_shared_scope_conflicts(epochs, target_ref=work_ref, norm_scope=eff_scope,
                                     global_max_parallel=global_max_parallel, pool_limits=pool_limits)
        return
    ensure_no_active_scoped_peers(epochs, target_ref=work_ref)
def enforce_and_bind_journal_epoch_unlocked(journal: pathlib.Path, *, work_ref: str, claim_id: str, epoch: int, owner_id: str, worktree_root=None, rel_path=None, local_scope=None) -> None:
    epochs = load_epochs_unlocked(journal)
    entry = epochs.get(work_ref)
    eff_scope = resolve_retained_scope(entry, None, local_scope)
    if entry is None:
        _validate_peer_isolation(epochs, work_ref, eff_scope)
        if eff_scope is not None and worktree_root is not None and rel_path is not None:
            verify_write_against_stored_scope({"claim_scope": eff_scope}, worktree_root, rel_path)
        epochs[work_ref] = _entry(claim_id, epoch, epoch, owner_id, eff_scope)
        save_epochs_unlocked(journal, epochs)
        return
    if entry["owner_id"] != owner_id:
        raise FencingError("late_output_rejected")
    if entry["epoch"] == epoch and entry["claim_id"] == claim_id:
        _validate_peer_isolation(epochs, work_ref, eff_scope)
        if worktree_root is not None and rel_path is not None:
            verify_write_against_stored_scope(entry, worktree_root, rel_path)
        return
    if epoch > entry["max_epoch"]:
        _validate_peer_isolation(epochs, work_ref, eff_scope)
        if eff_scope is not None and worktree_root is not None and rel_path is not None:
            verify_write_against_stored_scope({"claim_scope": eff_scope}, worktree_root, rel_path)
        epochs[work_ref] = _entry(claim_id, epoch, epoch, owner_id, eff_scope, prev_entry=entry)
        save_epochs_unlocked(journal, epochs)
        return
    raise FencingError("late_output_rejected")
def is_journal_epoch_current_unlocked(journal: pathlib.Path, *, work_ref: str, claim_id: str, epoch: int, owner_id: str) -> bool:
    entry = load_epochs_unlocked(journal).get(work_ref)
    return bool(entry and entry["owner_id"] == owner_id
                and entry["claim_id"] == claim_id and entry["epoch"] == epoch)
def _read_shared_epochs(journal_dir) -> dict:
    jdir = pathlib.Path(journal_dir)
    if not jdir.exists():
        return {}
    _reject_link(jdir)
    with _pin_and_ensure_parents(jdir, ["journal"]), _lock_journal_file(jdir):
        return load_epochs_unlocked(jdir)
def shared_is_initialized(journal_dir, work_ref: str) -> bool:
    return work_ref in _read_shared_epochs(journal_dir)
def shared_active_token(journal_dir, work_ref: str):
    entry = _read_shared_epochs(journal_dir).get(work_ref)
    return (entry["claim_id"], entry["epoch"]) if (entry and entry["epoch"] is not None) else None
def shared_max_epoch(journal_dir, work_ref: str) -> int:
    entry = _read_shared_epochs(journal_dir).get(work_ref)
    return entry["max_epoch"] if entry else 0
def shared_active_claim_scopes(journal_dir) -> list[dict]:
    return extract_active_scopes(_read_shared_epochs(journal_dir))
def shared_set_initial_token(journal_dir, work_ref: str, claim_id: str, epoch: int, owner_id: str, *, claim_scope=None) -> None:
    jdir = pathlib.Path(journal_dir)
    eff_scope = resolve_retained_scope(None, claim_scope)
    _reject_link(jdir) if jdir.exists() else None
    with _pin_and_ensure_parents(jdir, ["journal"]), _lock_journal_file(jdir):
        epochs = load_epochs_unlocked(jdir)
        if work_ref in epochs:
            raise FencingError("epoch_already_initialized")
        _validate_peer_isolation(epochs, work_ref, eff_scope)
        epochs[work_ref] = _entry(claim_id, epoch, epoch, owner_id, eff_scope)
        save_epochs_unlocked(jdir, epochs)
def shared_advance_epoch(journal_dir, work_ref: str, new_claim_id: str, owner_id: str, min_base_epoch: int = 0, *, require_owner_match: bool = False, claim_scope=None, local_scope=None, locally_initialized: bool = False) -> tuple[int, dict | None]:
    jdir = pathlib.Path(journal_dir)
    _reject_link(jdir) if jdir.exists() else None
    with _pin_and_ensure_parents(jdir, ["journal"]), _lock_journal_file(jdir):
        epochs = load_epochs_unlocked(jdir)
        entry = epochs.get(work_ref)
        if require_owner_match and entry is not None and entry["owner_id"] != owner_id:
            return -1, None
        eff_scope = resolve_retained_scope(entry, claim_scope, local_scope, locally_initialized=locally_initialized)
        _validate_peer_isolation(epochs, work_ref, eff_scope)
        new_epoch = max(min_base_epoch, entry["max_epoch"] if entry else 0) + 1
        epochs[work_ref] = _entry(new_claim_id, new_epoch, new_epoch, owner_id, eff_scope, prev_entry=entry)
        save_epochs_unlocked(jdir, epochs)
        return new_epoch, eff_scope
def shared_revoke_token(journal_dir, work_ref: str, owner_id: str, expected_token, min_max_epoch: int = 0) -> int:
    jdir = pathlib.Path(journal_dir)
    _reject_link(jdir) if jdir.exists() else None
    with _pin_and_ensure_parents(jdir, ["journal"]), _lock_journal_file(jdir):
        epochs = load_epochs_unlocked(jdir)
        entry = epochs.get(work_ref)
        if entry is None:
            if min_max_epoch > 0:
                epochs[work_ref] = _entry(None, None, min_max_epoch, owner_id)
                save_epochs_unlocked(jdir, epochs)
            return min_max_epoch
        if entry["owner_id"] != owner_id:
            raise FencingError("epoch_owner_mismatch")
        if entry["epoch"] is not None and expected_token != (entry["claim_id"], entry["epoch"]):
            raise FencingError("epoch_owner_mismatch")
        prev_last = entry.get("claim_scope") or entry.get("last_claim_scope")
        max_ep = max(min_max_epoch, entry["max_epoch"])
        if entry["epoch"] is not None or max_ep > entry["max_epoch"]:
            epochs[work_ref] = _entry(None, None, max_ep, owner_id, None, prev_last, prev_entry=entry)
            save_epochs_unlocked(jdir, epochs)
        return max_ep
def shared_reserve_inactive_epoch(journal_dir, work_ref: str, claim_id: str, owner_id: str, min_base_epoch: int = 0, *, claim_scope=None, local_scope=None, locally_initialized: bool = False, global_max_parallel=None, pool_limits=None) -> tuple[int, dict | None]:
    jdir = pathlib.Path(journal_dir)
    _reject_link(jdir) if jdir.exists() else None
    with _pin_and_ensure_parents(jdir, ["journal"]), _lock_journal_file(jdir):
        epochs = load_epochs_unlocked(jdir)
        entry = epochs.get(work_ref)
        eff_scope = resolve_retained_scope(entry, claim_scope, local_scope, locally_initialized=locally_initialized)
        if entry is not None and entry["epoch"] is not None:
            raise FencingError("active_epoch_unrevoked")
        _validate_peer_isolation(epochs, work_ref, eff_scope, global_max_parallel, pool_limits)
        new_epoch = max(min_base_epoch, entry["max_epoch"] if entry else 0) + 1
        epochs[work_ref] = _entry(claim_id, new_epoch, new_epoch, owner_id, eff_scope, prev_entry=entry)
        save_epochs_unlocked(jdir, epochs)
        return new_epoch, eff_scope
class _EpochAuthorityBase:
    """Local epoch authority mirroring the shared registry on Windows."""
    def __init__(self, *, journal_dir=None, migration_verifier=None):
        self.lock = threading.RLock()
        self._coordinator_id = secrets.token_hex(16)
        self._journal_dir = None if journal_dir is None else pathlib.Path(journal_dir)
        self._bound_journal = self._journal_dir
        self._active_tokens: dict = {}
        self._max_epochs: dict = {}
        self._local_scopes: dict = {}
        if migration_verifier is not None:
            resolve_anchored_migration_verifier(migration_verifier)
        self._migration_verifier = migration_verifier
    def _shared(self) -> bool:
        return self._journal_dir is not None and os.name == "nt"
    def _bind_journal(self, journal) -> None:
        if self._bound_journal is not None and _wt_key(self._bound_journal) != _wt_key(journal):
            raise FencingError("journal_authority_mismatch")
        self._bound_journal = pathlib.Path(journal)
    def _peer_journals(self) -> list:
        if self._shared():
            return [self._journal_dir]
        return [self._bound_journal] if (self._bound_journal is not None and os.name == "nt" and self._bound_journal.exists()) else []
    def _local_scope(self, work_ref):
        with self.lock:
            return self._local_scopes.get(work_ref)
    def _loc_init(self, work_ref) -> bool:
        return work_ref in self._local_scopes
    def _floor(self, work_ref) -> int:
        cur = self._active_tokens.get(work_ref)
        return max(self._max_epochs.get(work_ref, 0), cur[1] if cur else 0)
    def max_epoch(self, work_ref) -> int:
        with self.lock:
            local = self._floor(work_ref)
            shared = shared_max_epoch(self._journal_dir, work_ref) if self._shared() else 0
            return max(local, shared)
    def is_initialized(self, work_ref) -> bool:
        with self.lock:
            local = work_ref in self._active_tokens or work_ref in self._max_epochs
            return local or (self._shared() and shared_is_initialized(self._journal_dir, work_ref))
    def _local_active_token(self, work_ref):
        with self.lock:
            return self._active_tokens.get(work_ref)
    def active_token(self, work_ref):
        with self.lock:
            return shared_active_token(self._journal_dir, work_ref) if self._shared() else self._active_tokens.get(work_ref)
    def active_claim_scopes(self) -> list[dict]:
        with self.lock:
            return shared_active_claim_scopes(self._journal_dir) if self._shared() else []
    def _remember(self, work_ref, claim_id, epoch, eff_scope) -> None:
        self._local_scopes[work_ref] = eff_scope
        self._active_tokens[work_ref] = (claim_id, epoch)
        self._max_epochs[work_ref] = max(self._max_epochs.get(work_ref, 0), epoch)
    def set_initial_token(self, work_ref, claim_id, epoch, *, claim_scope=None):
        _check_work_ref(work_ref)
        if type(epoch) is not int or epoch < 1:
            raise FencingError("invalid_epoch")
        with self.lock:
            if work_ref in self._active_tokens or work_ref in self._max_epochs:
                raise FencingError("epoch_already_initialized")
            eff = resolve_retained_scope(None, claim_scope, self._local_scopes.get(work_ref))
            if self._shared():
                shared_set_initial_token(self._journal_dir, work_ref, claim_id, epoch,
                                         self._coordinator_id, claim_scope=eff)
            self._remember(work_ref, claim_id, epoch, eff)
    def revoke_token(self, work_ref, *, qualified_stop_proven):
        _check_work_ref(work_ref)
        if qualified_stop_proven is not True:
            raise FencingError("stop_unproven")
        with self.lock:
            expected = self._active_tokens.get(work_ref)
            high = self._floor(work_ref)
            for jdir in self._peer_journals():
                high = max(high, shared_revoke_token(jdir, work_ref, self._coordinator_id, expected, high))
            self._active_tokens.pop(work_ref, None)
            if high > 0:
                self._max_epochs[work_ref] = max(self._max_epochs.get(work_ref, 0), high)
            return high
    def advance_epoch(self, work_ref, new_claim_id, *, qualified_stop_proven, claim_scope=None):
        _check_work_ref(work_ref)
        if qualified_stop_proven is not True:
            raise FencingError("stop_unproven")
        with self.lock:
            base, local, loc_init = self._floor(work_ref), self._local_scopes.get(work_ref), self._loc_init(work_ref)
            eff = resolve_retained_scope(None, claim_scope, local, locally_initialized=loc_init)
            new_epoch = base + 1
            for jdir in self._peer_journals():
                got, eff = shared_advance_epoch(jdir, work_ref, new_claim_id, self._coordinator_id,
                    min_base_epoch=base, require_owner_match=not self._shared(),
                    claim_scope=claim_scope, local_scope=local, locally_initialized=loc_init)
                if got < 0:
                    raise FencingError("epoch_owner_mismatch")
                new_epoch = max(new_epoch, got)
            self._remember(work_ref, new_claim_id, new_epoch, eff)
            return new_epoch
    def reserve_next_inactive_epoch(self, work_ref, claim_id, *, claim_scope=None, global_max_parallel=None, pool_limits=None):
        _check_work_ref(work_ref)
        with self.lock:
            base, local, loc_init = self._floor(work_ref), self._local_scopes.get(work_ref), self._loc_init(work_ref)
            eff = resolve_retained_scope(None, claim_scope, local, locally_initialized=loc_init)
            new_epoch = base + 1
            if peers := self._peer_journals():
                for jdir in peers:
                    got, eff = shared_reserve_inactive_epoch(
                        jdir, work_ref, claim_id, self._coordinator_id, min_base_epoch=base,
                        claim_scope=claim_scope, local_scope=local, locally_initialized=loc_init,
                        global_max_parallel=global_max_parallel, pool_limits=pool_limits)
                    new_epoch = max(new_epoch, got)
            elif work_ref in self._active_tokens:
                raise FencingError("active_epoch_unrevoked")
            self._remember(work_ref, claim_id, new_epoch, eff)
            return new_epoch
