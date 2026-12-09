"""Fenced workspace commit: out-of-process intent journal with strict worktree identity fencing."""
from __future__ import annotations

import contextlib
import json
import os
import pathlib
import tempfile
import threading

from agent_coop.epoch_authority_registry import (
    _EpochAuthorityBase, enforce_and_bind_journal_epoch_unlocked, is_journal_epoch_current_unlocked, load_epochs_unlocked)
from agent_coop.fenced_target_transaction import apply_planned_intents
from agent_coop.intent_journal_recovery import (
    analyze_claim_ambiguity, match_worktree as _match_wt, next_journal_seq, plan_one_intent,
    validate_intent_id as _validate_intent_id, validate_pending_recovery)
from agent_coop.journal_fencing_primitives import (
    FencingError, MigrationAttestationVerifier, REPARSE_FILE_ATTRIBUTE, TrustedMigrationSigner, _RESERVED_BASES, _SAFE_INTENT_ID,
    _lock_journal_file, _pin_and_ensure_parents, _pin_reconcile_journal, _read_nofollow_bytes,
    _reject_link, _rel_key, _sha256, _verify_disjoint_journal, _wt_key,
    _verify_legacy_record, _verify_migration_attestation, verify_no_reparse_chain,
    install_migration_trust_anchor, resolve_anchored_migration_verifier,
)
from agent_coop.recovery_wal_journal import recover_unfinished_tx_unlocked

__all__ = ["FencedEpochCoordinator", "FencingError", "MigrationAttestationVerifier", "REPARSE_FILE_ATTRIBUTE", "TrustedMigrationSigner", "_RESERVED_BASES", "_SAFE_INTENT_ID", "_lock_journal_file", "_pin_and_ensure_parents", "_pin_reconcile_journal", "_read_nofollow_bytes", "_reject_link", "_rel_key", "_sha256", "_verify_disjoint_journal", "_wt_key", "apply_planned_intents", "fenced_write_file", "install_migration_trust_anchor", "migrate_legacy_journal_worktree", "reconcile_write_intents", "resolve_anchored_migration_verifier", "verify_no_reparse_chain"]
INTENTS_NAME = "intents.json"
_DEFAULT_COMMIT_LOCK = threading.RLock()

def _write_temp(target, payload) -> str:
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

def _load_intents(journal_dir):
    raw = _read_nofollow_bytes(pathlib.Path(journal_dir) / INTENTS_NAME)
    if raw is None:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise FencingError("corrupt_intent_journal") from None
    if not isinstance(data, dict):
        raise FencingError("corrupt_intent_journal")
    return data

def _save_intents(journal_dir, intents):
    path = pathlib.Path(journal_dir) / INTENTS_NAME
    payload = json.dumps(intents, sort_keys=True).encode("utf-8")
    os.replace(_write_temp(path, payload), path)

def _next_intent_id(intents):
    taken = {str(k).casefold() for k in intents}
    seq = len(intents) + 1
    while "jseq-{0}".format(seq) in taken:
        seq += 1
    return "jseq-{0}".format(seq)

def _guard_conflict(intents, intent_id, wt_key, rel_path):
    if intent_id.casefold() in {str(k).casefold() for k in intents}:
        raise FencingError("duplicate_intent_id")
    for record in intents.values():
        if _match_wt(record, wt_key) and record.get("status") == "prepared" and _rel_key(record.get("rel_path", "")) == _rel_key(rel_path):
            raise FencingError("conflicting_prepared_intent")

def _prepare_record(intent_id, jseq, work_ref, claim_id, epoch, wt_key, rel_path, target, journal, content_bytes):
    prior = _read_nofollow_bytes(target)
    backup_name = "{0}.backup".format(intent_id)
    backup = pathlib.Path(journal) / backup_name
    if prior is not None:
        os.replace(_write_temp(backup, prior), backup)
    return {"intent_id": intent_id, "claim_id": claim_id, "epoch": epoch, "journal_seq": jseq,
            "worktree_key": wt_key, "work_ref": work_ref, "rel_path": str(rel_path),
            "pre_sha256": None if prior is None else _sha256(prior), "target_sha256": _sha256(content_bytes),
            "backup_file": backup_name, "status": "prepared"}

def _abort_prepared(journal, intents, intent_id, tmp_path):
    os.unlink(tmp_path)
    intents[intent_id]["status"] = "aborted"
    _save_intents(journal, intents)

def _precheck(worktree_root, rel_path, journal_dir, work_ref, claim_id, epoch, intent_id, active_token_getter):
    if not isinstance(work_ref, str) or not work_ref:
        raise FencingError("invalid_work_ref")
    if intent_id is not None:
        intent_id = _validate_intent_id(intent_id)
    if type(epoch) is not int or epoch < 1:
        raise FencingError("invalid_epoch")
    if active_token_getter(work_ref) != (claim_id, epoch):
        raise FencingError("late_output_rejected")
    target = verify_no_reparse_chain(worktree_root, rel_path)
    if os.name != "nt":
        raise FencingError("unsupported_platform_fencing")
    _verify_disjoint_journal(worktree_root, rel_path, journal_dir)
    return intent_id, target

def _authority_guard(bound_coord, journal_dir):
    auth_jdir = getattr(bound_coord, "_bound_journal", None)
    if auth_jdir is not None and os.name == "nt":
        _reject_link(journal_dir)
        if _wt_key(auth_jdir) != _wt_key(journal_dir):
            raise FencingError("journal_authority_mismatch")

def fenced_write_file(worktree_root, journal_dir, *, intent_id=None, work_ref, claim_id, epoch,
                      rel_path, content_bytes, active_token_getter, fault_hook=None, commit_lock=None,
                      owner_id=None, on_epoch_bound=None, before_getter_hook=None):
    lock = commit_lock or _DEFAULT_COMMIT_LOCK
    bound_coord = getattr(active_token_getter, "__self__", None)
    coord_lock = getattr(bound_coord, "lock", None)
    coord_guard = contextlib.nullcontext() if (coord_lock is None or coord_lock is lock) else coord_lock
    with lock, coord_guard:
        _authority_guard(bound_coord, journal_dir)
        intent_id, target = _precheck(worktree_root, rel_path, journal_dir, work_ref, claim_id, epoch, intent_id, active_token_getter)
        journal, wt_key = pathlib.Path(journal_dir), _wt_key(worktree_root)
        eff_owner = owner_id if owner_id is not None else (getattr(bound_coord, "_coordinator_id", None) or "direct-caller")
        local_scope = bound_coord._local_scope(work_ref) if hasattr(bound_coord, "_local_scope") else None
        with _pin_and_ensure_parents(journal, ["journal"]), _lock_journal_file(journal):
            if hasattr(bound_coord, "_bind_journal"): bound_coord._bind_journal(journal)
            enforce_and_bind_journal_epoch_unlocked(journal, work_ref=work_ref, claim_id=claim_id, epoch=epoch, owner_id=eff_owner, worktree_root=worktree_root, rel_path=rel_path, local_scope=local_scope)
            if on_epoch_bound is not None: on_epoch_bound(journal)
            with _pin_and_ensure_parents(worktree_root, rel_path.split("/")):
                intents = _load_intents(journal)
                jseq = next_journal_seq(intents)
                if intent_id is None: intent_id = _next_intent_id(intents)
                _guard_conflict(intents, intent_id, wt_key, rel_path)
                intents[intent_id] = _prepare_record(intent_id, jseq, work_ref, claim_id, epoch, wt_key, rel_path, target, journal, content_bytes)
                _save_intents(journal, intents)
                tmp_path = _write_temp(target, content_bytes)
                if before_getter_hook is not None: before_getter_hook("after_journal_lock_before_getter")
                if active_token_getter(work_ref) != (claim_id, epoch) or not is_journal_epoch_current_unlocked(journal, work_ref=work_ref, claim_id=claim_id, epoch=epoch, owner_id=eff_owner):
                    _abort_prepared(journal, intents, intent_id, tmp_path)
                    raise FencingError("late_output_rejected")
                os.replace(tmp_path, target)
                _reject_link(target)
                if fault_hook is not None: fault_hook("after_replace_before_commit")
                intents[intent_id]["status"] = "committed"
                _save_intents(journal, intents)
                return {"intent_id": intent_id, "sha256": intents[intent_id]["target_sha256"], "epoch": epoch}

def reconcile_write_intents(worktree_root, journal_dir, *, committed_epochs_by_claim, commit_lock=None,
                           _before_leaf_pin_hook=None, _before_apply_hook=None,
                           _apply_fault_hook=None, _rollback_fault_hook=None,
                           _cleanup_fault_hook=None, _wal_fault_hook=None):
    """Reconcile prepared writes against the authoritative Scheduler commit ledger.
    Unconfirmed 'prepared' writes roll back to their backup pre-image."""
    lock = commit_lock or _DEFAULT_COMMIT_LOCK
    with lock:
        if os.name != "nt":
            raise FencingError("unsupported_platform_fencing")
        journal = pathlib.Path(journal_dir)
        _reject_link(journal)
        expected_present = os.path.lexists(journal)
        with _pin_reconcile_journal(journal, expected_present=expected_present, before_leaf_hook=_before_leaf_pin_hook) as ready:
            if not ready:
                return []
            with _lock_journal_file(journal):
                wt_key = _wt_key(worktree_root)
                intents = _load_intents(journal)
                recover_unfinished_tx_unlocked(worktree_root, journal, wt_key, intents, _write_temp, fault_hook=_wal_fault_hook)
                ambig_flat, ambig_legacy = analyze_claim_ambiguity(intents, load_epochs_unlocked(journal))
                pending = [record for record in intents.values()
                           if _match_wt(record, wt_key) and record.get("status") == "prepared"]
                validate_pending_recovery(pending, committed_epochs_by_claim, ambig_flat, ambig_legacy)
                plans = [plan_one_intent(worktree_root, journal, wt_key, intents, record, committed_epochs_by_claim, ambig_flat) for record in pending]
                if _before_apply_hook is not None: _before_apply_hook()
                return apply_planned_intents(worktree_root, plans, lambda: _save_intents(journal, intents),
                                             journal=journal, wt_key=wt_key, write_temp_fn=_write_temp,
                                             fault_hook=_apply_fault_hook, rollback_fault_hook=_rollback_fault_hook,
                                             cleanup_fault_hook=_cleanup_fault_hook)

def migrate_legacy_journal_worktree(journal_dir, *, original_worktree_root, attestation=None, verifier=None) -> int:
    if os.name != "nt":
        raise FencingError("unsupported_platform_fencing")
    wt_key = _wt_key(original_worktree_root)
    journal = pathlib.Path(journal_dir)
    _reject_link(journal)
    resolve_anchored_migration_verifier(verifier)
    with _pin_reconcile_journal(journal, expected_present=True), _lock_journal_file(journal):
        raw_bytes = _read_nofollow_bytes(journal / INTENTS_NAME)
        if raw_bytes is None:
            return 0
        intents = _load_intents(journal)
        unkeyed = [r for r in intents.values() if not (isinstance(r.get("worktree_key"), str) and r["worktree_key"].strip())]
        if not unkeyed:
            return 0
        _verify_migration_attestation(attestation, verifier, raw_bytes, wt_key, {str(r.get("claim_id", "")) for r in unkeyed})
        for record in unkeyed:
            _verify_legacy_record(original_worktree_root, journal, record)
            record["worktree_key"] = wt_key
        _save_intents(journal, intents)
        return len(unkeyed)
class FencedEpochCoordinator(_EpochAuthorityBase):
    def migrate_legacy_journal(self, journal_dir, *, original_worktree_root, attestation=None, verifier=None) -> int:
        if self._migration_verifier is None:
            raise FencingError("migration_trust_anchor_unconfigured")
        resolve_anchored_migration_verifier(self._migration_verifier)
        resolve_anchored_migration_verifier(verifier)
        return migrate_legacy_journal_worktree(journal_dir, original_worktree_root=original_worktree_root,
                                               attestation=attestation, verifier=verifier)
    def write_file(self, worktree_root, journal_dir, **kwargs):
        with self.lock:
            return fenced_write_file(worktree_root, journal_dir, active_token_getter=self._local_active_token,
                                     commit_lock=self.lock, owner_id=self._coordinator_id, **kwargs)
