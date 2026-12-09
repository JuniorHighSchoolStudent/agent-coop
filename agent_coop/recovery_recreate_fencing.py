'''Single-handle exclusive recovery-recreate protocol (SPEC-RECOVERY-RECREATE).

1. Every CreateFileW uses dwShareMode = 0, so at most one handle per file.
2. Staging opens a fresh .tmp with CREATE_NEW | FILE_FLAG_DELETE_ON_CLOSE and disarms via FileDispositionInfoEx (0x8) only after WAL save.
3. The WAL persists file_id and recreate_tmp before the disposition is disarmed.
4. The still-open exclusive handle is renamed onto target with ReplaceIfExists = 0.
5. nNumberOfLinks stays 1 at every instant: no hardlink pair ever exists.
6. tmp vanishes and target appears in one atomic NTFS rename.
7. box[0] stays pinned in stack until WAL recovery finishes.
8. Closed link probes run sequentially; two handles are never open at once.
'''

from __future__ import annotations

import ctypes
import os
import pathlib

if os.name == 'nt':
    import msvcrt

from .journal_fencing_primitives import (
    REPARSE_FILE_ATTRIBUTE,
    FencingError,
    _close_win_handles,
    _reject_link,
    _win_kernel32,
)

_FILE_RENAME_INFO = 3
_FILE_DISPOSITION_INFO_EX = 21
_DELETE_ON_CLOSE = 0x04000000
_DISPOSITION_FLAG_ON_CLOSE = 0x00000008
_INVALID_HANDLE = 0xFFFFFFFFFFFFFFFF
_GENERIC_READ = 0x80000000
_READ_DELETE = 0x80010000
_RDWR_DELETE = 0xC0010000
_OPEN_EXISTING = 3
_CREATE_NEW = 1
_OPEN_REPARSE_POINT = 0x00200000
_FILE_ATTRIBUTE_DIRECTORY = 0x10
_READ_CHUNK = 65536

def _valid_handle(h) -> bool:
    return h is not None and int(h) != 0 and (int(h) & _INVALID_HANDLE) != _INVALID_HANDLE

def _create_exclusive_handle(path, access: int, disposition: int, extra_flags: int = 0):
    return _win_kernel32().CreateFileW(str(path), access, 0, None, disposition, _OPEN_REPARSE_POINT | extra_flags, None)

def recreate_tmp_name(wt_tag: str, iid: str) -> str:
    return f'.txrecreate-{wt_tag}-{iid}.tmp'

def _disarm_delete_on_close(raw_h: int) -> None:
    k32 = _win_kernel32()
    k32.SetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    k32.SetFileInformationByHandle.restype = ctypes.c_int
    flags = ctypes.c_uint32(_DISPOSITION_FLAG_ON_CLOSE)
    ok = k32.SetFileInformationByHandle(
        ctypes.c_void_p(int(raw_h)), _FILE_DISPOSITION_INFO_EX, ctypes.byref(flags), ctypes.sizeof(flags))
    if ok == 0:
        raise FencingError('reconcile_conflict_unknown_target_state')

def _rename_handle_no_replace(raw_h: int, target: pathlib.Path) -> None:
    _reject_link(target)
    try:
        dst_utf16 = os.path.abspath(target).encode('utf-16-le')
    except UnicodeEncodeError:
        raise FencingError('invalid_rel_path') from None
    nw = len(dst_utf16) // 2
    class _RenameInfo(ctypes.Structure):
        _fields_ = [
            ('ReplaceIfExists', ctypes.c_byte),
            ('RootDirectory', ctypes.c_void_p),
            ('FileNameLength', ctypes.c_uint32),
            ('FileName', ctypes.c_uint16 * (nw + 1)),
        ]
    ri = _RenameInfo(0, None, len(dst_utf16))
    ctypes.memmove(ctypes.addressof(ri) + _RenameInfo.FileName.offset, dst_utf16, len(dst_utf16))
    k32 = _win_kernel32()
    k32.SetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    k32.SetFileInformationByHandle.restype = ctypes.c_int
    ok = k32.SetFileInformationByHandle(
        ctypes.c_void_p(int(raw_h)), _FILE_RENAME_INFO, ctypes.byref(ri), ctypes.sizeof(ri))
    if ok == 0:
        _reject_link(target)
        raise FencingError('reconcile_conflict_unknown_target_state')

def _win_read_all(raw_h: int) -> bytes:
    k32 = _win_kernel32()
    k32.SetFilePointerEx.argtypes = [ctypes.c_void_p, ctypes.c_longlong, ctypes.c_void_p, ctypes.c_uint32]
    k32.SetFilePointerEx.restype = ctypes.c_int
    k32.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
    k32.ReadFile.restype = ctypes.c_int
    vp = ctypes.c_void_p(int(raw_h))
    if k32.SetFilePointerEx(vp, ctypes.c_longlong(0), None, 0) == 0:
        raise FencingError('reconcile_conflict_unknown_target_state')
    chunks, buf, got = [], ctypes.create_string_buffer(_READ_CHUNK), ctypes.c_uint32(0)
    while True:
        ok = k32.ReadFile(vp, ctypes.cast(buf, ctypes.c_void_p), _READ_CHUNK, ctypes.byref(got), None)
        if ok == 0 or got.value > _READ_CHUNK:
            raise FencingError('reconcile_conflict_unknown_target_state')
        if got.value == 0:
            break
        chunks.append(buf.raw[:got.value])
    return b''.join(chunks)

def _win_write_all_and_flush(raw_h: int, data: bytes, write_fn=None) -> None:
    k32 = _win_kernel32()
    vp = ctypes.c_void_p(int(raw_h))
    k32.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
    k32.WriteFile.restype = ctypes.c_int
    k32.FlushFileBuffers.argtypes = [ctypes.c_void_p]
    k32.FlushFileBuffers.restype = ctypes.c_int
    wfn = k32.WriteFile if write_fn is None else write_fn
    wrote, off, total = ctypes.c_uint32(0), 0, len(data)
    while off < total:
        take = min(_READ_CHUNK, total - off)
        chunk = data[off:off + take]
        buf = ctypes.create_string_buffer(chunk, take)
        ok = wfn(vp, ctypes.cast(buf, ctypes.c_void_p), take, ctypes.byref(wrote), None)
        step = int(wrote.value)
        if ok == 0 or step <= 0 or step > take:
            raise FencingError('reconcile_conflict_unknown_target_state')
        off += step
    if k32.FlushFileBuffers(vp) == 0:
        raise FencingError('reconcile_conflict_unknown_target_state')

def _inspect_handle(raw_h: int, read_bytes: bool = False) -> tuple[list[int], int, bytes | None]:
    k32 = _win_kernel32()
    buf = (ctypes.c_uint32 * 13)()
    if k32.GetFileInformationByHandle(ctypes.c_void_p(int(raw_h)), buf) == 0:
        raise FencingError('reconcile_conflict_unknown_target_state')
    info = list(buf)
    attrs = info[0]
    if attrs & REPARSE_FILE_ATTRIBUTE:
        raise FencingError('reparse_or_symlink_detected')
    if attrs & _FILE_ATTRIBUTE_DIRECTORY:
        raise FencingError('reconcile_conflict_unknown_target_state')
    payload = _win_read_all(int(raw_h)) if read_bytes else None
    return [info[7], info[11], info[12]], info[10], payload

def stream_file_id(stream) -> list[int]:
    fid, links, _ = _inspect_handle(msvcrt.get_osfhandle(stream.fileno()), False)
    if links != 1:
        raise FencingError('hardlink_detected')
    return fid

def open_restore_handle(target: pathlib.Path, create_new: bool):
    _reject_link(target)
    h = _create_exclusive_handle(target, 0xC0000000, _CREATE_NEW if create_new else _OPEN_EXISTING)
    if not _valid_handle(h):
        _reject_link(target)
        raise FencingError('reconcile_conflict_unknown_target_state')
    try:
        _fid, links, _ = _inspect_handle(int(h), False)
        if links != 1:
            raise FencingError('hardlink_detected')
        fd = msvcrt.open_osfhandle(int(h), os.O_RDWR)
    except BaseException:
        _close_win_handles([h])
        raise
    try:
        return os.fdopen(fd, 'r+b')
    except BaseException:
        os.close(fd)
        raise

def _open_pinned_exclusive_box(stack, path: pathlib.Path, access: int, disposition: int, extra_flags: int = 0) -> list:
    _reject_link(path)
    h = _create_exclusive_handle(path, access, disposition, extra_flags)
    if not _valid_handle(h):
        _reject_link(path)
        raise FencingError('reconcile_conflict_unknown_target_state')
    box = [h]
    stack.callback(lambda b=box: _close_win_handles([b[0]]) if b[0] is not None else None)
    return box

def _probe_link_count_closed(path: pathlib.Path) -> int:
    _reject_link(path)
    h = _create_exclusive_handle(path, _GENERIC_READ, _OPEN_EXISTING)
    if not _valid_handle(h):
        _reject_link(path)
        raise FencingError('reconcile_conflict_unknown_target_state')
    try:
        _fid, links, _ = _inspect_handle(int(h), False)
    finally:
        _close_win_handles([h])
    return links

def inspect_interrupted_recreate(stack, target: pathlib.Path, orig: bytes, entry: dict, wt_tag: str, iid: str):
    tmp_name = recreate_tmp_name(wt_tag, iid)
    if target.name.casefold() == tmp_name.casefold():
        raise FencingError('corrupt_intent_journal')
    tmp_path = target.parent / tmp_name
    has_rtmp = entry.get('recreate_tmp') == tmp_name
    file_id = entry['file_id']
    tgt_exists = os.path.lexists(str(target))
    tmp_exists = os.path.lexists(str(tmp_path))
    if not tgt_exists:
        if not tmp_exists:
            return ('recreate_delete', (target, orig, entry, wt_tag, iid))
        box_tmp = _open_pinned_exclusive_box(stack, tmp_path, _READ_DELETE, _OPEN_EXISTING)
        tmp_fid, tmp_links, tmp_bytes = _inspect_handle(int(box_tmp[0]), True)
        if tmp_links != 1:
            raise FencingError('hardlink_detected')
        if not has_rtmp or tmp_fid != file_id or tmp_bytes != orig:
            raise FencingError('reconcile_conflict_unknown_target_state')
        return ('resume_recreate_tmp', (target, box_tmp, file_id, orig))
    if not tmp_exists:
        return None
    if _probe_link_count_closed(tmp_path) != 1 or _probe_link_count_closed(target) != 1:
        raise FencingError('hardlink_detected')
    raise FencingError('reconcile_conflict_unknown_target_state')

def publish_verified_recreate_tmp(target: pathlib.Path, box_tmp: list, file_id: list[int], orig: bytes, fault_hook=None) -> None:
    cur_fid, cur_links, cur_bytes = _inspect_handle(int(box_tmp[0]), True)
    if cur_links != 1:
        raise FencingError('hardlink_detected')
    if cur_fid != file_id or cur_bytes != orig:
        raise FencingError('reconcile_conflict_unknown_target_state')
    if fault_hook is not None:
        fault_hook('before_recreate_rename')
    _rename_handle_no_replace(int(box_tmp[0]), target)
    if fault_hook is not None:
        fault_hook('after_recreate_rename')
    after_fid, after_links, after_bytes = _inspect_handle(int(box_tmp[0]), True)
    if after_links != 1:
        raise FencingError('hardlink_detected')
    if after_fid != file_id or after_bytes != orig:
        raise FencingError('reconcile_conflict_unknown_target_state')

def _stage_durable_recreate_tmp(stack, tmp: pathlib.Path, orig: bytes, entry: dict, tmp_name: str,
                                journal: pathlib.Path, wal: dict, save_wal_fn, write_temp_fn, fault_hook=None):
    box = _open_pinned_exclusive_box(stack, tmp, _RDWR_DELETE, _CREATE_NEW, _DELETE_ON_CLOSE)
    if fault_hook is not None:
        fault_hook('after_recreate_tmp_create')
        fault_hook('before_recreate_inspect')
    fid, links, _ = _inspect_handle(int(box[0]), False)
    if links != 1:
        raise FencingError('hardlink_detected')
    _win_write_all_and_flush(int(box[0]), orig)
    if fault_hook is not None:
        fault_hook('before_recreate_wal_save')
    entry['file_id'] = fid
    entry['recreate_tmp'] = tmp_name
    save_wal_fn(journal, wal, write_temp_fn)
    if fault_hook is not None:
        fault_hook('before_recreate_disarm')
    _disarm_delete_on_close(int(box[0]))
    return box, fid

def atomic_recreate_deleted(stack, target: pathlib.Path, orig: bytes, entry: dict, wt_tag: str, iid: str, journal: pathlib.Path, wal: dict, save_wal_fn, write_temp_fn, fault_hook=None) -> None:
    tmp_name = recreate_tmp_name(wt_tag, iid)
    if target.name.casefold() == tmp_name.casefold():
        raise FencingError('corrupt_intent_journal')
    tmp = target.parent / tmp_name
    box_tmp, fid = _stage_durable_recreate_tmp(
        stack, tmp, orig, entry, tmp_name, journal, wal, save_wal_fn, write_temp_fn, fault_hook=fault_hook)
    publish_verified_recreate_tmp(target, box_tmp, fid, orig, fault_hook=fault_hook)
