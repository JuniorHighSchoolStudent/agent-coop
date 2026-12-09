r"""Fenced journal primitives: reparse-safe paths, handle pinning, and exclusive locking."""
from __future__ import annotations
import collections.abc, contextlib, ctypes, hashlib, hmac, json, os, pathlib, re, secrets, stat, sys, threading, time, types, weakref
if os.name == "nt":
    import msvcrt

REPARSE_FILE_ATTRIBUTE = 0x400
_RESERVED_BASES = frozenset(["CON", "PRN", "AUX", "NUL"] + ["{0}{1}".format(p, n) for p in ("COM", "LPT") for n in range(1, 10)])
_SAFE_INTENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_STARTUP_ANCHOR_SHA256 = sys.__dict__.setdefault("_agent_coop_anchor_sha256", os.environ.pop("AGENT_COOP_MIGRATION_ANCHOR_SHA256", "").strip().lower())
_SEALED_VERIFIERS = weakref.WeakKeyDictionary()
_JOURNAL_LOCK_STATE = threading.local()
_ANCHOR_LOCK = threading.RLock()
_ANCHORED_VERIFIER = None

class FencingError(RuntimeError):
    def __init__(self, code, message=""):
        super().__init__(message or code)
        self.code = code
def _sha256(payload):
    return hashlib.sha256(payload).hexdigest()
def _attestation_message(approver_id: str, journal_sha256: str, claim_ids, bound_wt_key: str) -> bytes:
    body = ["legacy-journal-worktree-attestation/1", "ADMINISTRATOR", approver_id.strip(), journal_sha256, sorted(str(c) for c in set(claim_ids)), bound_wt_key]
    return json.dumps(body, separators=(",", ":")).encode("utf-8")
def _reject_link(path):
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st.st_mode) or (getattr(st, "st_file_attributes", 0) & REPARSE_FILE_ATTRIBUTE):
        raise FencingError("reparse_or_symlink_detected")
def _rel_key(rel_path) -> str:
    return str(rel_path).replace("\\", "/").casefold()
def _wt_key(worktree_root) -> str:
    norm = os.path.realpath(os.path.abspath(os.fspath(worktree_root))).replace("\\", "/")
    if len(norm) > 1 and not (len(norm) == 3 and norm[1:] == ":/"):
        norm = norm.rstrip("/")
    return norm.casefold()
class MigrationAttestationVerifier:
    """Verify-only capability token; exposes no signing key or minting method."""
class TrustedMigrationSigner:
    def __init__(self, secret_key: bytes | None = None):
        key = secrets.token_bytes(32) if secret_key is None else bytes(secret_key)
        if len(key) < 32:
            raise ValueError("migration_key_too_short")
        self._sign = lambda msg: hmac.new(key, msg, hashlib.sha256).hexdigest()
        self._check = lambda msg, mac: isinstance(mac, str) and hmac.compare_digest(self._sign(msg), mac)
    def verifier(self) -> MigrationAttestationVerifier:
        token = MigrationAttestationVerifier()
        _SEALED_VERIFIERS[token] = self._check
        return token
    def issue_attestation(self, *, approver_id: str, journal_intents_sha256: str, claim_ids, original_worktree_root):
        if not isinstance(approver_id, str) or approver_id.strip() in ("", "unknown"):
            raise FencingError("missing_or_invalid_migration_attestation")
        bound = _wt_key(original_worktree_root)
        claims = tuple(sorted(str(c) for c in set(claim_ids)))
        sig = self._sign(_attestation_message(approver_id, journal_intents_sha256, claims, bound))
        return types.MappingProxyType({"schema": "legacy-journal-worktree-attestation/1", "authority_role": "ADMINISTRATOR", "approver_id": approver_id.strip(),
            "journal_intents_sha256": journal_intents_sha256, "claim_ids": claims, "bound_worktree_key": bound, "signature_hmac_sha256": sig})
def install_migration_trust_anchor(verifier: MigrationAttestationVerifier, *, provisioning_secret: str | None = None) -> None:
    if not _HEX64.fullmatch(_STARTUP_ANCHOR_SHA256):
        raise FencingError("untrusted_anchor_provisioning")
    supplied = _sha256(provisioning_secret.encode("utf-8")) if isinstance(provisioning_secret, str) and provisioning_secret else ""
    if not hmac.compare_digest(supplied, _STARTUP_ANCHOR_SHA256):
        raise FencingError("untrusted_anchor_provisioning")
    if type(verifier) is not MigrationAttestationVerifier or verifier not in _SEALED_VERIFIERS:
        raise FencingError("untrusted_migration_verifier")
    global _ANCHORED_VERIFIER
    with _ANCHOR_LOCK:
        if _ANCHORED_VERIFIER is not None:
            raise FencingError("migration_trust_anchor_already_locked")
        _ANCHORED_VERIFIER = verifier
def resolve_anchored_migration_verifier(caller_verifier=None) -> MigrationAttestationVerifier:
    with _ANCHOR_LOCK:
        anchor = _ANCHORED_VERIFIER
    if anchor is None:
        raise FencingError("migration_trust_anchor_unconfigured")
    if type(anchor) is not MigrationAttestationVerifier or anchor not in _SEALED_VERIFIERS:
        raise FencingError("untrusted_migration_verifier")
    if caller_verifier is not None and caller_verifier is not anchor:
        raise FencingError("untrusted_migration_verifier")
    return anchor
def verify_no_reparse_chain(worktree_root, rel_path):
    if not isinstance(rel_path, str) or not rel_path or os.path.isabs(rel_path) or "\\" in rel_path or ":" in rel_path or os.path.splitdrive(rel_path)[0] != "":
        raise FencingError("invalid_rel_path")
    parts = rel_path.split("/")
    for part in parts:
        if part in ("", ".", "..") or part != part.strip() or part.endswith(".") or "~" in part:
            raise FencingError("invalid_rel_path")
        if part.split(".")[0].strip().upper() in _RESERVED_BASES:
            raise FencingError("invalid_rel_path")
    current = os.fspath(worktree_root)
    _reject_link(current)
    for part in parts:
        current = os.path.join(current, part)
        _reject_link(current)
    return pathlib.Path(current) if os.name == "nt" else current
def _win_kernel32():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.GetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    return kernel32
def _close_win_handles(pinned: list):
    kernel32 = _win_kernel32()
    if any([kernel32.CloseHandle(ctypes.c_void_p(h)) == 0 for h in reversed(pinned)]):
        raise FencingError("handle_close_failed")
def _open_pinned_dir(path):
    kernel32 = _win_kernel32()
    h = kernel32.CreateFileW(str(path), 0x80000000, 0x01 | 0x02, None, 3, 0x02000000 | 0x00200000, None)
    if h is None or h in (0, -1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
        raise FencingError("directory_disappeared_during_pin" if ctypes.get_last_error() in (2, 3) else "reparse_or_symlink_detected")
    info = (ctypes.c_uint32 * 13)()
    if kernel32.GetFileInformationByHandle(ctypes.c_void_p(h), info) == 0 or (info[0] & REPARSE_FILE_ATTRIBUTE) or not (info[0] & 0x10):
        _close_win_handles([h])
        raise FencingError("reparse_or_symlink_detected")
    return h
def _read_nofollow_bytes(path):
    kernel32 = _win_kernel32()
    h = kernel32.CreateFileW(str(path), 0x80000000, 0x01, None, 3, 0x00200000, None)
    if h is None or h in (0, -1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
        if ctypes.get_last_error() == 2:
            return None
        raise FencingError("reparse_or_symlink_detected")
    info = (ctypes.c_uint32 * 13)()
    if not kernel32.GetFileInformationByHandle(ctypes.c_void_p(h), info) or (info[0] & (REPARSE_FILE_ATTRIBUTE | 0x10)):
        _close_win_handles([h])
        raise FencingError("reparse_or_symlink_detected")
    try:
        fd = msvcrt.open_osfhandle(h, os.O_RDONLY)
    except BaseException:
        _close_win_handles([h])
        raise
    try:
        stream = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with stream:
        return stream.read()
def _verify_disjoint_journal(worktree_root, rel_path, journal_dir):
    target_path = os.path.join(os.fspath(worktree_root), *rel_path.split("/"))
    journal_path = os.fspath(journal_dir)
    for resolve in (os.path.abspath, lambda p: os.path.realpath(os.path.abspath(p))):
        t = resolve(target_path).replace("\\", "/").casefold().rstrip("/")
        j = resolve(journal_path).replace("\\", "/").casefold().rstrip("/")
        if t == j or t.startswith(j + "/") or j.startswith(t + "/"):
            raise FencingError("target_overlaps_journal")
def _pin_chain(segments, create_missing, pinned):
    for cur in segments:
        _reject_link(cur)
        if not cur.exists():
            if not create_missing:
                raise FencingError("directory_disappeared_during_pin")
            os.mkdir(cur)
        pinned.append(_open_pinned_dir(cur))
@contextlib.contextmanager
def _pin_and_ensure_parents(worktree_root, rel_parts, *, create_missing=True):
    if os.name != "nt":
        raise FencingError("unsupported_platform_fencing")
    root = pathlib.Path(os.path.abspath(worktree_root))
    root_segments = [p for p in reversed(root.parents) if str(p) != p.anchor] + [root]
    rel_segments = [root.joinpath(*rel_parts[: i + 1]) for i in range(len(rel_parts) - 1)]
    pinned = []
    try:
        _pin_chain(root_segments, create_missing, pinned)
        for cur in rel_segments:
            _reject_link(cur)
            if not cur.exists():
                if not create_missing:
                    yield False
                    return
                os.mkdir(cur)
            pinned.append(_open_pinned_dir(cur))
        yield True
    finally:
        if pinned:
            _close_win_handles(pinned)
@contextlib.contextmanager
def _pin_reconcile_journal(journal_dir, *, expected_present, before_leaf_hook=None):
    if os.name != "nt":
        raise FencingError("unsupported_platform_fencing")
    leaf = pathlib.Path(os.path.abspath(journal_dir))
    segments = [p for p in reversed(leaf.parents) if str(p) != p.anchor] + [leaf]
    pinned = []
    try:
        _pin_chain(segments[:-1], False, pinned)
        if before_leaf_hook is not None:
            before_leaf_hook()
        _reject_link(leaf)
        if not os.path.lexists(leaf):
            if expected_present:
                raise FencingError("directory_disappeared_during_pin")
            yield False
            return
        pinned.append(_open_pinned_dir(leaf))
        yield True
    finally:
        if pinned:
            _close_win_handles(pinned)
@contextlib.contextmanager
def _lock_journal_file(journal_dir, timeout_sec: float = 10.0):
    if os.name != "nt":
        raise FencingError("unsupported_platform_fencing")
    jkey = _wt_key(journal_dir)
    depths = getattr(_JOURNAL_LOCK_STATE, "depths", None)
    if depths is None:
        depths = _JOURNAL_LOCK_STATE.depths = {}
    if depths.get(jkey, 0) > 0:
        depths[jkey] += 1
        try:
            yield True
        finally:
            depths[jkey] -= 1
        return
    lock_path, kernel32, deadline = pathlib.Path(journal_dir) / ".journal.lock", _win_kernel32(), time.monotonic() + max(0.0, timeout_sec)
    while True:
        h = kernel32.CreateFileW(str(lock_path), 0xC0000000, 0, None, 4, 0x00200000, None)
        if h not in (None, 0, -1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
            break
        if ctypes.get_last_error() != 32:
            raise FencingError("reparse_or_symlink_detected")
        if time.monotonic() >= deadline:
            raise FencingError("journal_lock_timeout")
        time.sleep(0.005)
    if kernel32.GetFileInformationByHandle(ctypes.c_void_p(h), info := (ctypes.c_uint32 * 13)()) == 0 or (info[0] & (REPARSE_FILE_ATTRIBUTE | 0x10)):
        _close_win_handles([h])
        raise FencingError("reparse_or_symlink_detected")
    try:
        depths[jkey] = 1
        yield True
    finally:
        depths.pop(jkey, None)
        _close_win_handles([h])
def _verify_migration_attestation(attestation, verifier, raw_bytes, wt_key, unkeyed_claims):
    trusted = resolve_anchored_migration_verifier(verifier)
    if not isinstance(attestation, collections.abc.Mapping):
        raise FencingError("missing_or_invalid_migration_attestation")
    approver, claims, bound = attestation.get("approver_id"), attestation.get("claim_ids"), attestation.get("bound_worktree_key")
    if not (attestation.get("schema") == "legacy-journal-worktree-attestation/1"
            and attestation.get("authority_role") == "ADMINISTRATOR"
            and isinstance(approver, str) and approver.strip() not in ("", "unknown")
            and attestation.get("journal_intents_sha256") == _sha256(raw_bytes)
            and isinstance(claims, (list, tuple, set, frozenset)) and set(claims) == unkeyed_claims
            and isinstance(bound, str) and bound.strip()):
        raise FencingError("missing_or_invalid_migration_attestation")
    if _wt_key(bound) != wt_key:
        raise FencingError("migration_attestation_worktree_mismatch")
    msg = _attestation_message(approver, _sha256(raw_bytes), unkeyed_claims, wt_key)
    if not _SEALED_VERIFIERS[trusted](msg, attestation.get("signature_hmac_sha256")):
        raise FencingError("invalid_migration_signature")
def _verify_legacy_record(original_worktree_root, journal, record):
    rel_path = record.get("rel_path")
    _verify_disjoint_journal(original_worktree_root, rel_path, journal)
    target = verify_no_reparse_chain(original_worktree_root, rel_path)
    with _pin_and_ensure_parents(original_worktree_root, rel_path.split("/"), create_missing=False) as ok:
        data = _read_nofollow_bytes(target) if ok else None
        cur_sha = None if data is None else _sha256(data)
    if cur_sha is None or cur_sha not in (record.get("target_sha256"), record.get("pre_sha256")):
        raise FencingError("legacy_worktree_verification_failed")
