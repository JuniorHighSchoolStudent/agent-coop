import hashlib
import os
import pathlib
from collections.abc import Mapping, Sequence


class WatchdogConfigError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class WatchdogTamperError(RuntimeError):
    def __init__(self, code: str, drifted_paths: tuple[str, ...], outcome: dict | None = None):
        super().__init__(code)
        self.code = code
        self.drifted_paths = drifted_paths
        self.outcome = outcome


DEFAULT_HEADLESS_ENV = {
    "CI": "1", "TERM": "dumb", "NO_COLOR": "1", "PYTHONUNBUFFERED": "1"
}


def _valid_key(key):
    return isinstance(key, str) and bool(key) and "=" not in key and "\x00" not in key


def _env_key(key):
    return key.upper() if os.name == "nt" else key


def _set_env(env, key, value):
    normalized = _env_key(key)
    for existing in tuple(env):
        if _env_key(existing) == normalized:
            del env[existing]
    env[key] = value


def build_headless_env(base_env=None, *, blocked_env_keys=(), forced_env=None) -> dict[str, str]:
    if (base_env is not None and not isinstance(base_env, Mapping)) or (
        forced_env is not None and not isinstance(forced_env, Mapping)
    ) or not isinstance(blocked_env_keys, Sequence) or isinstance(blocked_env_keys, (str, bytes)):
        raise WatchdogConfigError("invalid_env")
    base = os.environ if base_env is None else base_env
    forced = {} if forced_env is None else forced_env
    for mapping in (base, forced):
        for key, value in mapping.items():
            if not _valid_key(key) or not isinstance(value, str) or "\x00" in value:
                raise WatchdogConfigError("invalid_env")
    if any(not _valid_key(key) for key in blocked_env_keys):
        raise WatchdogConfigError("invalid_env")
    blocked = {_env_key(key) for key in blocked_env_keys}
    if blocked.intersection(_env_key(key) for key in forced):
        raise WatchdogConfigError("conflicting_env_policy")
    env = {key: value for key, value in base.items() if _env_key(key) not in blocked}
    for key, value in DEFAULT_HEADLESS_ENV.items():
        if _env_key(key) not in blocked:
            _set_env(env, key, value)
    for key, value in forced.items():
        _set_env(env, key, value)
    return env


def compile_headless_argv(argv, *, isolation_flags=()) -> tuple[str, ...]:
    if not isinstance(argv, Sequence) or isinstance(argv, (str, bytes)) or not argv:
        raise WatchdogConfigError("invalid_argv")
    if any(not isinstance(item, str) or "\x00" in item for item in argv) or not argv[0].strip():
        raise WatchdogConfigError("invalid_argv")
    if not isinstance(isolation_flags, Sequence) or isinstance(isolation_flags, (str, bytes)):
        raise WatchdogConfigError("invalid_isolation_flags")
    if any(not isinstance(item, str) or not item.strip() or "\x00" in item for item in isolation_flags):
        raise WatchdogConfigError("invalid_isolation_flags")
    return tuple(argv) + tuple(isolation_flags)


def is_link_or_reparse(path):
    return os.path.islink(path) or bool(getattr(os.lstat(path), "st_file_attributes", 0) & 0x400)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _directory_snapshot(root):
    files, dirs = [], []
    for current, names, filenames in os.walk(root, followlinks=False):
        for name in tuple(names):
            path = pathlib.Path(current) / name
            rel = path.relative_to(root).as_posix()
            if is_link_or_reparse(path):
                files.append((rel, ("link", os.readlink(path) if os.path.islink(path) else "reparse")))
                names.remove(name)
            else:
                dirs.append(rel)
        for name in filenames:
            path = pathlib.Path(current) / name
            rel = path.relative_to(root).as_posix()
            if is_link_or_reparse(path):
                value = ("link", os.readlink(path) if os.path.islink(path) else "reparse")
            else:
                value = sha256_file(path)
            files.append((rel, value))
    return ("dir", tuple(sorted(files)), tuple(sorted(dirs)))


def snapshot_protected_paths(paths, *, reject_root_links: bool = True) -> dict[str, tuple]:
    if not isinstance(paths, Sequence) or isinstance(paths, (str, bytes)):
        raise WatchdogConfigError("invalid_protected_paths")
    result = {}
    for item in paths:
        try:
            root = pathlib.Path(os.path.abspath(os.fspath(item)))
            if not os.path.lexists(root):
                value = ("absent",)
            elif is_link_or_reparse(root):
                if reject_root_links:
                    raise WatchdogConfigError("invalid_protected_paths")
                value = ("link", os.readlink(root) if os.path.islink(root) else "reparse")
            elif root.is_file():
                value = ("file", sha256_file(root))
            elif root.is_dir():
                value = _directory_snapshot(root)
            else:
                raise WatchdogConfigError("invalid_protected_paths")
            result[str(root)] = value
        except (TypeError, ValueError, OSError) as exc:
            raise WatchdogConfigError("invalid_protected_paths") from exc
    return result


def diff_protected_paths(before, after) -> tuple[str, ...]:
    drifted = set()
    for path in before.keys() | after.keys():
        old, new = before.get(path), after.get(path)
        if old == new:
            continue
        drifted.add(path)
        if old and new and old[0] == new[0] == "dir":
            old_files, new_files = dict(old[1]), dict(new[1])
            for rel in old_files.keys() | new_files.keys():
                if old_files.get(rel) != new_files.get(rel):
                    drifted.add(rel)
            drifted.update(set(old[2]) ^ set(new[2]))
    return tuple(sorted(drifted))
