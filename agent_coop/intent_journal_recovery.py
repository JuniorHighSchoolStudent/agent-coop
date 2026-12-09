"""Crash-recovery intent validation, claim-authority disambiguation, and supersession ordering."""
from __future__ import annotations

import os
import pathlib
from collections.abc import Mapping

from .journal_fencing_primitives import (
    FencingError, _RESERVED_BASES, _SAFE_INTENT_ID, _pin_and_ensure_parents,
    _read_nofollow_bytes, _reject_link, _rel_key, _sha256,
    _verify_disjoint_journal, _wt_key, verify_no_reparse_chain,
)


def validate_intent_id(intent_id: object) -> str:
    if not isinstance(intent_id, str) or not bool(_SAFE_INTENT_ID.fullmatch(intent_id)):
        raise FencingError("invalid_intent_id")
    if ".." in intent_id or intent_id.split(".")[0].upper() in _RESERVED_BASES:
        raise FencingError("invalid_intent_id")
    return intent_id


def match_worktree(record: Mapping, wt_key: str) -> bool:
    raw = record.get("worktree_key")
    if not isinstance(raw, str) or not raw.strip():
        raise FencingError("missing_worktree_identity")
    return _wt_key(raw) == wt_key


def _record_work_ref(rec: Mapping) -> str | None:
    """Validate modern format (work_ref and journal_seq both mandatory) vs explicit
    legacy pre-work_ref format (both work_ref and journal_seq keys absent)."""
    has_w, has_s = "work_ref" in rec, "journal_seq" in rec
    if not has_w and not has_s:
        return None
    if not (has_w and has_s):
        raise FencingError("corrupt_intent_journal")
    w, s = rec["work_ref"], rec["journal_seq"]
    if not isinstance(w, str) or len(w) == 0 or type(s) is not int or s < 1:
        raise FencingError("corrupt_intent_journal")
    return w


def _is_hex64(val: object) -> bool:
    return isinstance(val, str) and len(val) == 64 and all(c in "0123456789abcdefABCDEF" for c in val)


def next_journal_seq(intents: Mapping) -> int:
    seen_seqs: set[int] = set()
    highest = 0
    for key, rec in intents.items():
        if not isinstance(key, str) or not key or not isinstance(rec, Mapping):
            raise FencingError("corrupt_intent_journal")
        st = rec.get("status")
        if st not in ("prepared", "committed", "aborted"):
            raise FencingError("corrupt_intent_journal")
        _record_work_ref(rec)
        ep = rec.get("epoch")
        if ep is not None and (type(ep) is not int or ep < 1):
            raise FencingError("corrupt_intent_journal")
        if st == "committed" and (not isinstance(rec.get("rel_path"), str) or not rec["rel_path"] or not _is_hex64(rec.get("target_sha256"))):
            raise FencingError("corrupt_intent_journal")
        if "journal_seq" in rec:
            seq = rec["journal_seq"]
            if seq in seen_seqs:
                raise FencingError("corrupt_intent_journal")
            seen_seqs.add(seq)
            highest = max(highest, seq)
    return highest + 1


def _collect_legacy_claim_state(intents: Mapping, epochs: Mapping) -> tuple[dict, dict, dict, set]:
    refs: dict[str, set[str]] = {}
    modern_pairs: set[tuple[str, object]] = set()
    legacy_wts: dict[str, set[str]] = {}
    legacy_prep: dict[str, int] = {}
    legacy_pairs: set[tuple[str, object]] = set()
    for rec in intents.values():
        cid = rec.get("claim_id")
        if not isinstance(cid, str) or not cid:
            continue
        wref = _record_work_ref(rec)
        if wref is not None:
            refs.setdefault(cid, set()).add(wref)
            modern_pairs.add((cid, rec.get("epoch")))
        else:
            wtk = rec.get("worktree_key")
            tag = _wt_key(wtk) if isinstance(wtk, str) and wtk.strip() else f"unkeyed:{id(rec)}"
            legacy_wts.setdefault(cid, set()).add(tag)
            legacy_pairs.add((cid, rec.get("epoch")))
            if rec.get("status") == "prepared":
                legacy_prep[cid] = legacy_prep.get(cid, 0) + 1
    for wref, entry in epochs.items():
        for cid in (entry.get("claim_id"), *(entry.get("seen_claims") or ())):
            if isinstance(cid, str) and cid:
                refs.setdefault(cid, set()).add(wref)
    colliding = {cid for cid, ep in legacy_pairs if (cid, ep) in modern_pairs}
    return refs, legacy_wts, legacy_prep, colliding


def analyze_claim_ambiguity(intents: Mapping, epochs: Mapping) -> tuple[set[str], set[str]]:
    next_journal_seq(intents)
    refs, legacy_wts, legacy_prep, colliding = _collect_legacy_claim_state(intents, epochs)
    ambig_legacy: set[str] = set(colliding)
    for cid, wts in legacy_wts.items():
        all_wts = set(wts) | {
            _wt_key(r["worktree_key"]) for r in intents.values()
            if r.get("claim_id") == cid and isinstance(r.get("worktree_key"), str) and r["worktree_key"].strip()
        }
        for entry in epochs.values():
            if cid == entry.get("claim_id") or cid in (entry.get("seen_claims") or ()):
                sc = entry.get("claim_scope") or entry.get("last_claim_scope")
                if isinstance(sc, dict) and isinstance(sc.get("canonical_worktree_root"), str):
                    all_wts.add(sc["canonical_worktree_root"])
        if len(all_wts) > 1 or legacy_prep.get(cid, 0) > 1 or len(epochs) > 1 or len(refs.get(cid, ())) > 1:
            ambig_legacy.add(cid)
    ambig_flat = {cid for cid, wrefs in refs.items() if len(wrefs) > 1} | ambig_legacy
    return ambig_flat, ambig_legacy


def lookup_committed_epoch(record: Mapping, committed_map: Mapping, ambiguous: set[str]):
    cid = record.get("claim_id")
    w = _record_work_ref(record)
    has_scoped = any(isinstance(k, tuple) or isinstance(v, Mapping) for k, v in committed_map.items())
    if w is not None:
        if (w, cid) in committed_map:
            return committed_map[(w, cid)]
        sub = committed_map.get(w)
        if isinstance(sub, Mapping):
            return sub.get(cid)
    if has_scoped:
        return None
    if cid in committed_map and cid in ambiguous:
        raise FencingError("ambiguous_claim_authority")
    return committed_map.get(cid)


def _validate_pending_record(rec: object) -> str:
    if not isinstance(rec, dict) or rec.get("status") != "prepared":
        raise FencingError("corrupt_intent_journal")
    iid, cid, ep, rel = rec.get("intent_id"), rec.get("claim_id"), rec.get("epoch"), rec.get("rel_path")
    if not (isinstance(iid, str) and iid and isinstance(cid, str) and cid
            and type(ep) is int and ep >= 1 and isinstance(rel, str) and rel):
        raise FencingError("corrupt_intent_journal")
    try:
        validate_intent_id(iid)
    except FencingError:
        raise FencingError("corrupt_intent_journal") from None
    if "pre_sha256" not in rec or "target_sha256" not in rec or "backup_file" not in rec:
        raise FencingError("corrupt_intent_journal")
    pre, tgt, bf = rec["pre_sha256"], rec["target_sha256"], rec["backup_file"]
    if (pre is not None and not _is_hex64(pre)) or not _is_hex64(tgt):
        raise FencingError("corrupt_intent_journal")
    if (pre is not None and bf is None) or (bf is not None and (not isinstance(bf, str) or not bf)):
        raise FencingError("corrupt_intent_journal")
    _record_work_ref(rec)
    return iid


def validate_pending_recovery(pending: list, committed_map: Mapping,
                              ambig_flat: set[str], ambig_legacy: set[str]) -> None:
    if not isinstance(committed_map, Mapping):
        raise FencingError("corrupt_intent_journal")
    seen_ids: set[str] = set()
    for rec in pending:
        ikey = _validate_pending_record(rec).casefold()
        if ikey in seen_ids:
            raise FencingError("corrupt_intent_journal")
        seen_ids.add(ikey)
    seen_paths: set[str] = set()
    for rec in pending:
        if _record_work_ref(rec) is None and rec["claim_id"] in ambig_legacy:
            raise FencingError("ambiguous_claim_authority")
        rkey = _rel_key(rec["rel_path"])
        if rkey in seen_paths:
            raise FencingError("conflicting_prepared_intent")
        seen_paths.add(rkey)
        lookup_committed_epoch(rec, committed_map, ambig_flat)


def _supersedes(candidate: Mapping, record: Mapping) -> bool:
    c_seq, r_seq = candidate.get("journal_seq"), record.get("journal_seq")
    if type(c_seq) is int and type(r_seq) is int:
        return c_seq > r_seq
    c_ref = _record_work_ref(candidate)
    r_ref = _record_work_ref(record)
    if type(r_seq) is int and c_seq is None:
        return False
    if c_ref is not None and r_ref is not None and c_ref != r_ref:
        return False
    if (c_ref is None) != (r_ref is None) and candidate.get("claim_id") != record.get("claim_id"):
        return False
    c_ep, r_ep = candidate.get("epoch"), record.get("epoch")
    return type(c_ep) is int and type(r_ep) is int and c_ep > r_ep


def is_superseded_by_newer_commit(intents: Mapping, wt_key: str, record: Mapping, cur_sha: str | None) -> bool:
    if cur_sha is None:
        return False
    key = _rel_key(record.get("rel_path", ""))
    cands = [c for c in intents.values()
             if c is not record and c.get("status") == "committed"
             and match_worktree(c, wt_key) and _rel_key(c.get("rel_path", "")) == key]
    if not cands:
        return False
    seq_cands = [c for c in cands if type(c.get("journal_seq")) is int]
    if seq_cands:
        newest = max(seq_cands, key=lambda c: c["journal_seq"])
        return _supersedes(newest, record) and newest.get("target_sha256") == cur_sha
    compat = [c for c in cands if _supersedes(c, record)]
    if not compat:
        return False
    newest = max(compat, key=lambda c: c["epoch"])
    return newest.get("target_sha256") == cur_sha


def _load_verified_backup(journal: pathlib.Path, iid: str, record: Mapping) -> tuple[bytes | None, bool]:
    if record.get("backup_file") != "{0}.backup".format(iid):
        raise FencingError("invalid_backup_file")
    backup = pathlib.Path(journal) / record["backup_file"]
    _reject_link(backup)
    if record.get("pre_sha256") is None:
        return (None, True)
    payload = _read_nofollow_bytes(backup)
    if payload is None or _sha256(payload) != record["pre_sha256"]:
        raise FencingError("corrupt_backup")
    return (payload, False)


def settle_intent_record(record: dict, status: str, action: str) -> dict:
    record["status"] = status
    return {
        "intent_id": record["intent_id"],
        "claim_id": record["claim_id"],
        "epoch": record["epoch"],
        "rel_path": record["rel_path"],
        "action": action,
    }


def plan_one_intent(worktree_root, journal: pathlib.Path, wt_key: str, intents: Mapping,
                    record: dict, committed_epochs_by_claim: Mapping,
                    ambiguous: set[str]) -> tuple:
    """Plan one intent with zero target or status mutation. committed_epochs_by_claim
    is the out-of-process Scheduler commit-confirmation ledger: post-replace 'prepared'
    settles as 'completed_committed' only when confirmed there, and rolls back to its
    pre-image ('rolled_back_unconfirmed') when unconfirmed."""
    _validate_pending_record(record)
    rel_path = record["rel_path"]
    iid = validate_intent_id(record["intent_id"])
    _verify_disjoint_journal(worktree_root, rel_path, journal)
    target = verify_no_reparse_chain(worktree_root, rel_path)
    epoch = record["epoch"]
    committed = lookup_committed_epoch(record, committed_epochs_by_claim, ambiguous)
    authorized = type(committed) is int and committed == epoch
    with _pin_and_ensure_parents(worktree_root, rel_path.split("/"), create_missing=False) as parents_pinned:
        if not parents_pinned:
            if record["pre_sha256"] is None and not authorized:
                return (record, "aborted", "not_replaced_aborted", target, None, "absent", None)
            raise FencingError("directory_disappeared_during_pin")
        _reject_link(target)
        data = _read_nofollow_bytes(target)
        cur_sha = None if data is None else _sha256(data)
        if authorized and cur_sha == record["target_sha256"]:
            return (record, "committed", "completed_committed", target, cur_sha, "read", None)
        if is_superseded_by_newer_commit(intents, wt_key, record, cur_sha):
            return (record, "aborted", "superseded_left_newer_intact", target, cur_sha, "read", None)
        if cur_sha == record["pre_sha256"]:
            mode = "absent" if cur_sha is None else "read"
            return (record, "aborted", "not_replaced_aborted", target, cur_sha, mode, None)
        if not authorized and cur_sha == record["target_sha256"]:
            payload, unlink = _load_verified_backup(journal, iid, record)
            mode = "delete" if unlink else "write"
            return (record, "aborted", "rolled_back_unconfirmed", target, cur_sha, mode, payload)
        raise FencingError("reconcile_conflict_unknown_target_state")
