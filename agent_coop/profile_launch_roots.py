"""PCP-1：execution root 的纯词法边界，以及 binding 允许的 workspace 集合。

不读文件系统、进程 cwd、环境或 Store。允许集合只来自 binding，
不把被校验路径写回集合，也不恢复原始 ExecutionRootRef。
"""

from pathlib import PureWindowsPath


def _lexical(text):
    """绝对路径的纯词法键：(drive, root, 折叠后的部件)。非绝对路径返回 None。"""
    if not isinstance(text, str) or text == "":
        return None
    path = PureWindowsPath(text)
    if not path.is_absolute():
        return None
    parts = []
    for part in path.parts[1:]:
        if part == ".":
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
            continue
        parts.append(part.casefold())
    return (path.drive.casefold(), path.root, tuple(parts))


def _strict_descendant(child, parent):
    if child is None or parent is None or child[:2] != parent[:2]:
        return False
    base, extra = parent[2], child[2]
    return len(extra) > len(base) and extra[: len(base)] == base


def _ancestor_or_same(path, other):
    if path is None or other is None or path[:2] != other[:2]:
        return False
    left, right = path[2], other[2]
    return left == right or (len(right) > len(left) and right[: len(left)] == left)


def _registered_code(root, body, workspace):
    refs = body.get("registered_read_roots")
    if not isinstance(refs, list):
        return "execution_root_ref_unknown"
    for item in refs:
        if not isinstance(item, dict) or item.get("root_ref") != root.get("root_ref"):
            continue
        if _lexical(item.get("path")) == workspace:
            return None
    return "execution_root_ref_unknown"


def execution_path_code(kind, root, body):
    """沿用 candidate/compile 的根路径码。body 只读 binding，不访问执行环境。"""
    workspace = _lexical(root.get("workspace_root"))
    if workspace is None:
        return "execution_root_forbidden"
    if not isinstance(body, dict):
        return None if kind == "project-workspace" else "execution_root_ref_unknown"
    if kind == "project-workspace":
        project = _lexical(body.get("project_root"))
        if project is not None and not _strict_descendant(workspace, project):
            return "execution_root_out_of_bound"
    coordination = _lexical(body.get("coordination_root"))
    if _ancestor_or_same(workspace, coordination):
        return "execution_root_forbidden"
    if kind == "registered-read-root":
        return _registered_code(root, body, workspace)
    return None


def _registered_paths(body):
    refs = body.get("registered_read_roots") if isinstance(body, dict) else None
    if not isinstance(refs, list):
        return ()
    found = []
    for item in refs:
        if not isinstance(item, dict):
            continue
        key = _lexical(item.get("path"))
        if key is not None:
            found.append(key)
    return tuple(found)


def workspace_allowed(workspace, binding):
    """workspace 是否属于 binding 允许集合。

    允许 project_root 的严格后代，或精确命中 frozen registered_read_roots.path。
    仍拒绝 coordination_root 及其祖先、相对/非法路径和集合外路径。
    """
    if not isinstance(binding, dict):
        return False
    current = _lexical(workspace)
    if current is None:
        return False
    coordination = _lexical(binding.get("coordination_root"))
    if _ancestor_or_same(current, coordination):
        return False
    project = _lexical(binding.get("project_root"))
    if _strict_descendant(current, project):
        return True
    return current in _registered_paths(binding)
