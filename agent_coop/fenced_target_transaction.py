"""Fenced target transactions for reconcile apply.

Protocol
--------
(a) Existing targets open exclusive with ``OPEN_EXISTING`` plus
    ``FILE_FLAG_OPEN_REPARSE_POINT`` and are hash-verified before mutation.
    Absent targets -- or their first missing relative ancestor directory --
    are reserved with ``CREATE_NEW | FILE_FLAG_DELETE_ON_CLOSE``.

(b) All handles stay open in one ``ExitStack`` until every mutation and the
    single atomic ``intents.json`` save finish.

(c) Any failure before ``save_fn`` rolls back mutated streams, cancels
    ``DeleteFile=0`` dispositions and restores in-memory statuses.

(d) The apply-WAL is written before any mutation. Once ``save_fn`` succeeds it
    is the irrevocable commit boundary: cleanup faults never roll back targets,
    and stale WAL / ``.txorig`` files are cleaned by the next reconcile pass.

(e) Hard-link isolation: every opened existing target handle enforces
    BY_HANDLE_FILE_INFORMATION.nNumberOfLinks == 1 (info[10] == 1) under
    dwShareMode=0, rejecting any substituted multi-link target with
    FencingError('hardlink_detected') before any WAL creation, target
    overwrite, or delete-marking so recovery can never mutate an external
    hard-linked file outside worktree_root.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import pathlib

if os.name == 'nt':
    import msvcrt

from .intent_journal_recovery import settle_intent_record
from .journal_fencing_primitives import (
    REPARSE_FILE_ATTRIBUTE,
    FencingError,
    _close_win_handles,
    _pin_and_ensure_parents,
    _reject_link,
    _sha256,
    _win_kernel32,
)
from .recovery_wal_journal import begin_apply_wal_unlocked, clear_apply_wal_unlocked


def _open_exclusive_target(target: pathlib.Path, mode: str):
    _reject_link(target)
    access = {'read': 0x80000000, 'write': 0xC0000000, 'delete': 0x80010000}[mode]
    k32 = _win_kernel32()
    h = k32.CreateFileW(str(target), access, 0, None, 3, 0x00200000, None)
    if h is None or h in (0, -1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
        _reject_link(target)
        raise FencingError('reconcile_conflict_unknown_target_state')
    info = (ctypes.c_uint32 * 13)()
    if not k32.GetFileInformationByHandle(ctypes.c_void_p(h), info) or (info[0] & REPARSE_FILE_ATTRIBUTE):
        _close_win_handles([h])
        raise FencingError('reparse_or_symlink_detected')
    if info[0] & 0x10:
        _close_win_handles([h])
        raise FencingError('reconcile_conflict_unknown_target_state')
    if info[10] != 1:
        _close_win_handles([h])
        raise FencingError('hardlink_detected')
    flags, fmode = (os.O_RDWR, 'r+b') if mode == 'write' else (os.O_RDONLY, 'rb')
    try:
        fd = msvcrt.open_osfhandle(h, flags)
    except BaseException:
        _close_win_handles([h])
        raise
    try:
        return os.fdopen(fd, fmode)
    except BaseException:
        os.close(fd)
        raise

def _reserve_absent_path(path: pathlib.Path):
    _reject_link(path)
    k32 = _win_kernel32()
    h = k32.CreateFileW(str(path), 0xC0010000, 0, None, 1, 0x04000000 | 0x00200000, None)
    if h is None or h in (0, -1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
        _reject_link(path)
        raise FencingError('reconcile_conflict_unknown_target_state')
    info = (ctypes.c_uint32 * 13)()
    if not k32.GetFileInformationByHandle(ctypes.c_void_p(h), info) or (info[0] & (REPARSE_FILE_ATTRIBUTE | 0x10)):
        _close_win_handles([h])
        raise FencingError('reparse_or_symlink_detected')
    return h

def _pin_plan_parents(stack: contextlib.ExitStack, worktree_root, rel_path: str):
    parts = rel_path.split('/')
    ok = stack.enter_context(_pin_and_ensure_parents(worktree_root, parts, create_missing=False))
    if ok:
        return True, None
    root = pathlib.Path(os.path.abspath(worktree_root))
    for i in range(len(parts) - 1):
        cur = root.joinpath(*parts[: i + 1])
        if not os.path.lexists(cur):
            return False, cur
    raise FencingError('reconcile_conflict_unknown_target_state')

def _lock_all_plans_in_stack(stack: contextlib.ExitStack, worktree_root, plans: list) -> list[tuple]:
    parent_states = [_pin_plan_parents(stack, worktree_root, p[0]['rel_path']) for p in plans]
    reserved_ancestors: set[str] = set()
    locked: list[tuple] = []
    for item, (ok, first_missing) in zip(plans, parent_states):
        record, status, action, target, expected_sha, mode, payload = item
        if not ok:
            if mode != 'absent':
                raise FencingError('directory_disappeared_during_pin')
            akey = str(first_missing).replace('\\', '/').casefold()
            if akey not in reserved_ancestors:
                h = _reserve_absent_path(first_missing)
                stack.callback(_close_win_handles, [h])
                reserved_ancestors.add(akey)
            locked.append((record, status, action, 'absent', None, None, None))
        elif mode == 'absent':
            h = _reserve_absent_path(target)
            stack.callback(_close_win_handles, [h])
            locked.append((record, status, action, 'absent', None, None, None))
        else:
            stream = stack.enter_context(_open_exclusive_target(target, mode))
            orig_bytes = stream.read()
            if _sha256(orig_bytes) != expected_sha:
                raise FencingError('reconcile_conflict_unknown_target_state')
            locked.append((record, status, action, mode, payload, stream, orig_bytes))
    return locked

def _set_delete_disposition(stream, delete_flag: int) -> None:
    k32 = _win_kernel32()
    k32.SetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    k32.SetFileInformationByHandle.restype = ctypes.c_int
    disp = ctypes.c_byte(1 if delete_flag else 0)
    raw_h = ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno()))
    if k32.SetFileInformationByHandle(raw_h, 4, ctypes.byref(disp), 1) == 0:
        raise FencingError('reconcile_conflict_unknown_target_state')

def _write_exclusive_stream(stream, data: bytes, fault_hook=None, idx: int = 0) -> None:
    stream.seek(0)
    if fault_hook is not None:
        fault_hook('before_write', idx)
    split = len(data) // 2
    if split > 0 and fault_hook is not None:
        stream.write(data[:split])
        stream.flush()
        fault_hook('mid_write_after_prefix', idx)
        stream.write(data[split:])
    else:
        stream.write(data)
    stream.truncate()
    stream.flush()
    if fault_hook is not None:
        fault_hook('before_fsync', idx)
    os.fsync(stream.fileno())

def _rollback_batch(prior_statuses: list, marked_delete: list, written: list,
                    rollback_fault_hook=None) -> BaseException | None:
    for rec, prev in prior_statuses:
        rec['status'] = prev
    err = None
    for stream in reversed(marked_delete):
        try:
            _set_delete_disposition(stream, 0)
        except BaseException as exc:
            err = err or exc
    for idx, (stream, orig_bytes) in enumerate(reversed(written)):
        try:
            _write_exclusive_stream(stream, orig_bytes, rollback_fault_hook, idx)
        except BaseException as exc:
            err = err or exc
    return err

def _commit_locked_batch(locked: list, save_fn, *, journal=None, wt_key: str = '',
                         write_temp_fn=None, fault_hook=None, rollback_fault_hook=None,
                         cleanup_fault_hook=None) -> list[dict]:
    written: list[tuple] = []
    marked_delete: list = []
    prior_statuses = [(item[0], item[0]['status']) for item in locked]
    has_wal = False
    if journal is not None and write_temp_fn is not None:
        has_wal = begin_apply_wal_unlocked(journal, wt_key, locked, write_temp_fn)
    try:
        for idx, item in enumerate(locked):
            rec, _st, _act, mode, payload, stream, orig_bytes = item
            if mode == 'write':
                written.append((stream, orig_bytes))
                _write_exclusive_stream(stream, payload, fault_hook, idx)
            elif mode == 'delete':
                if fault_hook is not None:
                    fault_hook('before_delete', idx)
                _set_delete_disposition(stream, 1)
                marked_delete.append(stream)
            if fault_hook is not None:
                fault_hook('after_target_step', idx)
        results = [settle_intent_record(rec, st, act) for rec, st, act, *_ in locked]
        if fault_hook is not None:
            fault_hook('before_journal_save', len(locked))
        save_fn()
    except BaseException:
        rb_err = _rollback_batch(prior_statuses, marked_delete, written, rollback_fault_hook)
        if rb_err is None and has_wal:
            clear_apply_wal_unlocked(journal, wt_key, write_temp_fn)
        if rb_err is not None:
            raise rb_err
        raise
    if has_wal:
        clear_apply_wal_unlocked(journal, wt_key, write_temp_fn, fault_hook=cleanup_fault_hook)
    return results

def apply_planned_intents(worktree_root, plans: list, save_fn, *, journal=None, wt_key: str = '',
                          write_temp_fn=None, fault_hook=None, rollback_fault_hook=None,
                          cleanup_fault_hook=None) -> list[dict]:
    if not plans:
        return []
    with contextlib.ExitStack() as stack:
        locked = _lock_all_plans_in_stack(stack, worktree_root, plans)
        return _commit_locked_batch(locked, save_fn, journal=journal, wt_key=wt_key,
                                    write_temp_fn=write_temp_fn, fault_hook=fault_hook,
                                    rollback_fault_hook=rollback_fault_hook,
                                    cleanup_fault_hook=cleanup_fault_hook)
