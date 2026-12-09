'''Durable apply-transaction write-ahead journal for in-place recovery.'''
from __future__ import annotations

import contextlib
import json
import os
import pathlib

from .intent_journal_recovery import validate_intent_id
from .journal_fencing_primitives import (FencingError, _pin_and_ensure_parents,
    _read_nofollow_bytes, _reject_link, _sha256, verify_no_reparse_chain)
from .recovery_recreate_fencing import (atomic_recreate_deleted,
    inspect_interrupted_recreate, open_restore_handle,
    publish_verified_recreate_tmp, recreate_tmp_name, stream_file_id)

WAL_NAME = 'recovery_tx.json'


def is_interrupted_tx_overlay(cur: bytes, orig: bytes, post: bytes) -> bool:
    '''Return True iff cur is orig, post, or an interrupted forward/rollback prefix write.'''
    if cur == orig or cur == post:
        return True
    n, lo, hi = len(cur), min(len(orig), len(post)), max(len(orig), len(post))
    if not (lo <= n <= hi):
        return False
    m = 0
    while m < n and m < len(orig) and cur[m] == orig[m]:
        m += 1
    if m == n:
        return len(post) <= n <= len(orig)
    if n < len(orig) and n != len(post):
        return False
    end = n
    if n == len(orig):
        while end > m and cur[end - 1] == orig[end - 1]:
            end -= 1
    return end <= len(post) and cur[m:end] == post[m:end]


def _load_wal_unlocked(journal: pathlib.Path) -> dict:
    '''Load the WAL document without acquiring any external lock.'''
    wal_path = journal / WAL_NAME
    _reject_link(wal_path)
    raw = _read_nofollow_bytes(wal_path)
    if raw is None:
        return {}
    try:
        data = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise FencingError('corrupt_intent_journal') from None
    if not isinstance(data, dict):
        raise FencingError('corrupt_intent_journal')
    return data


def _save_wal_unlocked(journal: pathlib.Path, data: dict, write_temp_fn) -> None:
    '''Persist the WAL atomically, deleting it when empty.'''
    wal_path = journal / WAL_NAME
    _reject_link(wal_path)
    if not data:
        with contextlib.suppress(FileNotFoundError):
            wal_path.unlink()
        return
    payload = json.dumps(data, sort_keys=True).encode('utf-8')
    os.replace(write_temp_fn(wal_path, payload), wal_path)


def _sweep_wt_snapshots_unlocked(journal: pathlib.Path, wt_key: str) -> None:
    '''Unlink every snapshot file belonging to one worktree tag.'''
    wt_tag = _sha256(wt_key.encode('utf-8'))[:16]
    prefix = f'.txorig-{wt_tag}-'
    for p in journal.glob(f'{prefix}*.bin'):
        _reject_link(p)
        p.unlink(missing_ok=True)


def begin_apply_wal_unlocked(journal: pathlib.Path, wt_key: str, locked: list, write_temp_fn) -> bool:
    '''Snapshot pre-apply bytes and publish the apply transaction.'''
    entries = []
    wt_tag = _sha256(wt_key.encode('utf-8'))[:16]
    try:
        for rec, _st, _act, mode, payload, stream, orig_bytes in locked:
            if mode not in ('write', 'delete'):
                continue
            iid = validate_intent_id(rec['intent_id'])
            orig_name = f'.txorig-{wt_tag}-{iid}.bin'
            orig_path = journal / orig_name
            _reject_link(orig_path)
            os.replace(write_temp_fn(orig_path, orig_bytes), orig_path)
            entry = {
                'intent_id': iid,
                'rel_path': rec['rel_path'],
                'mode': mode,
                'file_id': stream_file_id(stream),
                'orig_file': orig_name,
                'pre_apply_sha256': _sha256(orig_bytes),
                'post_apply_sha256': None if mode == 'delete' else _sha256(payload),
                'backup_file': rec.get('backup_file'),
            }
            entries.append(entry)
        if not entries:
            return False
        wal = _load_wal_unlocked(journal)
        wal[wt_key] = {'schema': 'recovery-apply-tx/1', 'entries': entries}
        _save_wal_unlocked(journal, wal, write_temp_fn)
    except BaseException:
        _sweep_wt_snapshots_unlocked(journal, wt_key)
        raise
    return True


def clear_apply_wal_unlocked(journal: pathlib.Path, wt_key: str, write_temp_fn, *, fault_hook=None) -> None:
    '''Remove the transaction record, then sweep all its snapshot files.'''
    wal = _load_wal_unlocked(journal)
    if wt_key in wal:
        if fault_hook is not None:
            fault_hook('before_wal_remove')
        wal.pop(wt_key, None)
        _save_wal_unlocked(journal, wal, write_temp_fn)
    if fault_hook is not None:
        fault_hook('before_snapshot_unlink')
    _sweep_wt_snapshots_unlocked(journal, wt_key)


def _wal_entry_fields(entry: dict, wt_tag: str) -> tuple:
    '''Extract and validate the fixed WAL entry fields.'''
    if not isinstance(entry, dict):
        raise FencingError('corrupt_intent_journal')
    try:
        iid = validate_intent_id(entry.get('intent_id'))
    except (FencingError, TypeError, ValueError):
        raise FencingError('corrupt_intent_journal') from None
    rel_path, mode = entry.get('rel_path'), entry.get('mode')
    orig_file, pre_sha = entry.get('orig_file'), entry.get('pre_apply_sha256')
    file_id = entry.get('file_id')
    fid_ok = (isinstance(file_id, list) and len(file_id) == 3
              and all(type(v) is int and v >= 0 for v in file_id))
    bad_mode = mode not in ('write', 'delete') or orig_file != f'.txorig-{wt_tag}-{iid}.bin'
    if not isinstance(rel_path, str) or not rel_path or bad_mode:
        raise FencingError('corrupt_intent_journal')
    if not isinstance(pre_sha, str) or not fid_ok:
        raise FencingError('corrupt_intent_journal')
    rtmp = entry.get('recreate_tmp')
    rtmp_ok = rtmp is None or (mode == 'delete' and rtmp == recreate_tmp_name(wt_tag, iid))
    if not rtmp_ok:
        raise FencingError('corrupt_intent_journal')
    return iid, rel_path, mode, orig_file, pre_sha, file_id


def _prepare_wal_entry_restore(stack, worktree_root, journal: pathlib.Path, entry: dict, wt_tag: str) -> tuple:
    '''Validate one WAL entry and return the rollback action plan.'''
    iid, rel_path, mode, orig_file, pre_sha, file_id = _wal_entry_fields(entry, wt_tag)
    orig_path = journal / orig_file
    _reject_link(orig_path)
    orig = _read_nofollow_bytes(orig_path)
    if orig is None or _sha256(orig) != pre_sha:
        raise FencingError('corrupt_intent_journal')
    target = verify_no_reparse_chain(worktree_root, rel_path)
    pin = _pin_and_ensure_parents(worktree_root, rel_path.split('/'), create_missing=False)
    if not stack.enter_context(pin):
        raise FencingError('directory_disappeared_during_pin')
    if mode == 'delete':
        recreate_plan = inspect_interrupted_recreate(stack, target, orig, entry, wt_tag, iid)
        if recreate_plan is not None:
            return recreate_plan
    stream = stack.enter_context(open_restore_handle(target, False))
    if stream_file_id(stream) != file_id:
        raise FencingError('reconcile_conflict_unknown_target_state')
    cur = stream.read()
    if mode == 'delete':
        if cur != orig:
            raise FencingError('reconcile_conflict_unknown_target_state')
        return ('noop', None)
    bname = entry.get('backup_file')
    if not isinstance(bname, str) or bname != f'{iid}.backup':
        raise FencingError('corrupt_intent_journal')
    bpath = journal / bname
    _reject_link(bpath)
    post = _read_nofollow_bytes(bpath)
    if post is None or _sha256(post) != entry.get('post_apply_sha256'):
        raise FencingError('corrupt_backup')
    if not is_interrupted_tx_overlay(cur, orig, post):
        raise FencingError('reconcile_conflict_unknown_target_state')
    return ('overwrite', (stream, orig)) if cur != orig else ('noop', None)


def _apply_overwrite(args) -> None:
    '''Restore the original bytes over an interrupted apply in place.'''
    stream, orig = args
    stream.seek(0)
    stream.write(orig)
    stream.truncate()
    stream.flush()
    os.fsync(stream.fileno())


def recover_unfinished_tx_unlocked(worktree_root, journal: pathlib.Path, wt_key: str, intents: dict, write_temp_fn, *, fault_hook=None) -> bool:
    '''Apply rollback for a prepared transaction or clear settled WAL state.'''
    wal = _load_wal_unlocked(journal)
    tx = wal.get(wt_key)
    if tx is None:
        _sweep_wt_snapshots_unlocked(journal, wt_key)
        return False
    if not isinstance(tx, dict) or tx.get('schema') != 'recovery-apply-tx/1':
        raise FencingError('corrupt_intent_journal')
    entries = tx.get('entries')
    if not isinstance(entries, list) or not entries:
        raise FencingError('corrupt_intent_journal')
    if any(not isinstance(e, dict) or not isinstance(e.get('intent_id'), str)
           for e in entries):
        raise FencingError('corrupt_intent_journal')
    statuses = [intents.get(e['intent_id'], {}).get('status') for e in entries]
    if all(s in ('committed', 'aborted') for s in statuses):
        clear_apply_wal_unlocked(journal, wt_key, write_temp_fn)
        return False
    if not all(s == 'prepared' for s in statuses):
        raise FencingError('corrupt_intent_journal')
    wt_tag = _sha256(wt_key.encode('utf-8'))[:16]
    with contextlib.ExitStack() as stack:
        plans = [_prepare_wal_entry_restore(stack, worktree_root, journal, e, wt_tag) for e in entries]
        for action, args in plans:
            if action == 'recreate_delete':
                atomic_recreate_deleted(stack, *args, journal, wal, _save_wal_unlocked, write_temp_fn, fault_hook=fault_hook)
            elif action == 'resume_recreate_tmp':
                publish_verified_recreate_tmp(*args, fault_hook=fault_hook)
            elif action == 'overwrite':
                _apply_overwrite(args)
    clear_apply_wal_unlocked(journal, wt_key, write_temp_fn)
    return True
