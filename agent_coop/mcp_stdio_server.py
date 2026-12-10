"""Stdio JSON-RPC 2.0 MCP server for status, pool gates, config, onboarding, and doc audits."""
from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from functools import partial
from pathlib import Path

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "agent-coop", "version": "0.1.0"}
DASHBOARD_URI = "coop://project/dashboard-summary"
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32700, -32600, -32601, -32602
_RESOURCE = {"uri": DASHBOARD_URI, "name": "Project Status & Config Summary", "mimeType": "application/json"}


class McpToolError(ValueError):
    def __init__(self, code: str, message: str = ""):
        self.code = code
        super().__init__(message or code)


def _ok(req_id, result):
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _err(req_id, code, message):
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _parse_error():
    return _err(None, PARSE_ERROR, "Parse error")


def _is_parse_error(message):
    error = message.get("error") if isinstance(message, Mapping) else None
    return isinstance(error, dict) and error.get("code") == PARSE_ERROR and "method" not in message


def _loads(raw, framing):
    try:
        message = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _parse_error(), framing
    if not isinstance(message, dict):
        return _parse_error(), framing
    return message, framing


def _content_body(instream, header):
    try:
        length = int(header.split(b":", 1)[1].strip())
    except (IndexError, ValueError):
        return b"", False
    if length < 0:
        return b"", False
    while True:
        line = instream.readline()
        if line == b"":
            return b"", None
        if line in (b"\n", b"\r\n"):
            break
    body = instream.read(length)
    return (b"", None) if len(body) != length else (body, True)


def read_jsonrpc_message(instream):
    while True:
        line = instream.readline()
        if line == b"":
            return None, "eof"
        if line.strip(b"\r\n \t"):
            break
    head = line.lstrip(b" \t")
    if not head.lower().startswith(b"content-length:"):
        return _loads(line.strip(b"\r\n"), "line")
    body, state = _content_body(instream, head)
    if state is None:
        return None, "eof"
    if not state:
        return _parse_error(), "content-length"
    return _loads(body, "content-length")


def write_jsonrpc_message(outstream, payload, *, framing="line", use_content_length=False):
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    framed = use_content_length or framing == "content-length"
    blob = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw if framed else raw + b"\n"
    outstream.write(blob)
    outstream.flush()


def _read_obj(path):
    if path is None or not Path(path).is_file():
        return {}
    try:
        loaded = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _gate_policy(project_root, global_path, project_path):
    try:
        from .layered_config_manager import load_effective_config
        view = load_effective_config(
            project_root, global_config_path=global_path, project_config_path=project_path)
        layers = [view.get("effective") if isinstance(view, Mapping) else {}]
    except ImportError:
        root = Path(project_root)
        if project_path is not None:
            project_file = Path(project_path)
        else:
            coord = root / "coordination" / "project-config.json"
            observed = root / ".git" / "agent-coop" / "project-config.json"
            project_file = coord if coord.is_file() or not observed.is_file() else observed
        layers = [_read_obj(global_path), _read_obj(project_file)]
    merged = {"enforce_pool_gates": True, "default_pool_enabled": True, "pool_gates": {}}
    for raw in layers:
        if not isinstance(raw, Mapping):
            continue
        for key in ("enforce_pool_gates", "default_pool_enabled"):
            if key in raw:
                merged[key] = raw[key]
        if isinstance(raw.get("pool_gates"), dict):
            merged["pool_gates"].update(raw["pool_gates"])
    return merged


def _pool_rows(policy):
    from . import pool_gate_policy as gates
    evaluate_all = getattr(gates, "evaluate_all_pool_gates", None)
    if evaluate_all is not None:
        rows = evaluate_all(policy)
        return list(rows.values()) if isinstance(rows, Mapping) else list(rows)
    names = policy.get("pool_gates") if isinstance(policy.get("pool_gates"), Mapping) else {}
    return [gates.evaluate_pool_gate(name, policy) for name in sorted(names)]


def _doc_summary(project_root, run_audit):
    if not run_audit:
        marker = Path(project_root) / "coordination" / "doc-governance-policy.json"
        return {"available": marker.is_file(), "aligned": None}
    from .verification import run_repository_doc_audit
    audit = run_repository_doc_audit(project_root)
    return {"available": True, "aligned": bool(audit.get("aligned")), "audit": audit}


def _ensure_pool_gates(snap):
    if not isinstance(snap, Mapping) or "pool_gates" in snap:
        return snap
    from . import pool_gate_policy as gates
    view = snap.get("config_view") if isinstance(snap.get("config_view"), Mapping) else {}
    pool_ids = [p["backend_pool_id"] for p in snap.get("pools", ())]
    policy = view.get("selection_policy")
    evaluate_all = getattr(gates, "evaluate_all_pool_gates", None)
    rows = (evaluate_all(pool_ids, policy) if evaluate_all is not None else
            [gates.evaluate_pool_gate(pool_id, policy) for pool_id in pool_ids])
    return {**snap, "pool_gates": rows}


def _tool_status(project_root, global_path, project_path, args):
    run_audit = bool(args.get("run_doc_audit", False))
    try:
        from .dashboard_snapshot_service import build_dashboard_snapshot
    except ImportError:
        snap = {
            "project_root": str(Path(project_root).resolve()),
            "pool_gates": _pool_rows(_gate_policy(project_root, global_path, project_path)),
            "doc_audit": _doc_summary(project_root, run_audit),
        }
    else:
        snap = build_dashboard_snapshot(
            project_root, global_config_path=global_path, project_config_path=project_path,
            run_doc_audit=run_audit)
    return _ensure_pool_gates(snap)


def _tool_pool_gate(project_root, global_path, project_path, args):
    from .pool_gate_policy import apply_pool_gate_overrides, evaluate_pool_gate
    enforce = args.get("enforce_pool_gates") if "enforce_pool_gates" in args else None
    merged = apply_pool_gate_overrides(
        _gate_policy(project_root, global_path, project_path),
        enable_pools=list(args.get("enable_pools") or ()),
        disable_pools=list(args.get("disable_pools") or ()), enforce_pool_gates=enforce)
    pool_id = args.get("pool_id")
    if isinstance(pool_id, str) and pool_id.strip():
        return {"verdict": evaluate_pool_gate(pool_id, merged)}
    return {"enforce_pool_gates": merged.get("enforce_pool_gates", True), "pools": _pool_rows(merged)}


def _patch(args):
    patch = args.get("patch")
    if not isinstance(patch, Mapping):
        raise McpToolError("invalid_patch", "patch must be an object")
    return dict(patch)


def _tool_config(kind, project_root, global_path, project_path, args):
    try:
        from . import layered_config_manager as config
    except ImportError as err:
        raise McpToolError("dependency_unavailable", "layered config manager is not available") from err
    kw = {"global_config_path": global_path, "project_config_path": project_path}
    if kind == "get":
        return config.load_effective_config(project_root, **kw)
    kw["target_scope"] = args.get("target_scope", "project")
    if kind == "preview":
        return config.preview_config_patch(project_root, _patch(args), **kw)
    require_cas = True if "require_cas" not in args else bool(args.get("require_cas"))
    return config.apply_config_patch(
        project_root, _patch(args), expected_sha256=args.get("expected_sha256"),
        require_cas=require_cas, **kw)


def _tool_onboard(_root, _global_path, _project_path, args):
    target = args.get("target_root")
    if not isinstance(target, str) or not target.strip():
        raise McpToolError("invalid_target_root", "target_root is required")
    try:
        from . import project_external_onboarder as onboarder
    except ImportError as err:
        raise McpToolError("dependency_unavailable", "project onboarder is not available") from err
    if bool(args.get("inspect_only", False)):
        return onboarder.inspect_external_project(Path(target))
    return onboarder.onboard_external_project(
        Path(target), mode=args.get("mode", "observe"),
        force_update=bool(args.get("force_update", False)))


def _tool_docs(project_root, _g, _p, _a):
    from .verification import run_repository_doc_audit
    return run_repository_doc_audit(Path(project_root))


def _schema(props, required=()):
    body = {"type": "object", "properties": props, "additionalProperties": False}
    if required:
        body["required"] = list(required)
    return body


def _catalog():
    flag, text, obj = {"type": "boolean"}, {"type": "string"}, {"type": "object"}
    strings = {"type": "array", "items": text}
    scope = {"type": "string", "enum": ["project", "global"]}
    mode = {"type": "string", "enum": ["observe", "active"]}
    nullable = {"type": ["string", "null"]}
    get, preview, apply = (partial(_tool_config, k) for k in ("get", "preview", "apply"))
    return (
        ("coop_status_snapshot", "Return pool gates and an optional documentation audit.",
         _schema({"run_doc_audit": flag}), _tool_status),
        ("coop_pool_gate", "Evaluate backend pool gates after optional overrides.", _schema({
            "pool_id": text, "enable_pools": strings, "disable_pools": strings,
            "enforce_pool_gates": flag}), _tool_pool_gate),
        ("coop_config_get", "Load the effective layered configuration.", _schema({}), get),
        ("coop_config_preview", "Preview a configuration patch before it is written.",
         _schema({"patch": obj, "target_scope": scope}, ("patch",)), preview),
        ("coop_config_apply", "Apply a configuration patch with compare-and-swap.", _schema({
            "patch": obj, "target_scope": scope, "expected_sha256": nullable, "require_cas": flag,
        }, ("patch",)), apply),
        ("coop_onboard_project", "Inspect or onboard a project directory.", _schema({
            "target_root": text, "mode": mode, "inspect_only": flag, "force_update": flag,
        }, ("target_root",)), _tool_onboard),
        ("coop_docs_audit", "Run the governed repository documentation audit.", _schema({}), _tool_docs),
    )


def _invoke(fn, project_root, global_path, project_path, arguments):
    return fn(project_root, global_path, project_path, arguments if isinstance(arguments, Mapping) else {})


def build_default_mcp_tools(project_root, *, global_config_path=None, project_config_path=None):
    root, specs, handlers = Path(project_root), [], {}
    for name, description, schema, fn in _catalog():
        specs.append({"name": name, "description": description, "inputSchema": schema})
        handlers[name] = partial(_invoke, fn, root, global_config_path, project_config_path)
    return {"specs": specs, "handlers": handlers}


def _call_tool(params, req_id, handlers):
    name, arguments = params.get("name"), params.get("arguments") or {}
    if not isinstance(name, str) or name not in handlers:
        return _err(req_id, INVALID_PARAMS, "Unknown tool")
    if not isinstance(arguments, Mapping):
        return _err(req_id, INVALID_PARAMS, "Invalid params")
    try:
        payload = handlers[name](arguments)
        result = {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                  "structuredContent": payload, "isError": False}
    except Exception as err:
        body = {"error": getattr(err, "code", type(err).__name__), "message": str(err)}
        result = {"content": [{"type": "text", "text": json.dumps(body)}], "isError": True}
    return _ok(req_id, result)


def _dispatch(method, params, req_id, ctx):
    if method == "initialize":
        return _ok(req_id, {"protocolVersion": MCP_PROTOCOL_VERSION,
                            "capabilities": {"tools": {}, "resources": {}}, "serverInfo": dict(SERVER_INFO)})
    if method == "ping":
        return _ok(req_id, {})
    if method == "tools/list":
        return _ok(req_id, {"tools": ctx["specs"]})
    if method == "tools/call":
        return _call_tool(params, req_id, ctx["handlers"])
    if method == "resources/list":
        return _ok(req_id, {"resources": [dict(_RESOURCE)]})
    if method != "resources/read":
        return _err(req_id, METHOD_NOT_FOUND, "Method not found")
    if params.get("uri") != DASHBOARD_URI:
        return _err(req_id, INVALID_PARAMS, "Unknown resource")
    try:
        text = json.dumps(ctx["handlers"]["coop_status_snapshot"]({}), ensure_ascii=False)
    except Exception as err:
        return _err(req_id, -32603, str(err))
    return _ok(req_id, {"contents": [{**_RESOURCE, "text": text}]})


def handle_mcp_request(message, *, project_root, global_config_path=None,
                       project_config_path=None, tool_handlers=None):
    if not isinstance(message, Mapping):
        return _err(None, INVALID_REQUEST, "Invalid Request")
    if _is_parse_error(message):
        return {"jsonrpc": "2.0", "id": message.get("id"), "error": message["error"]}
    if "id" not in message:
        return None
    req_id = message.get("id")
    if message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return _err(req_id, INVALID_REQUEST, "Invalid Request")
    params = message.get("params") or {}
    if not isinstance(params, Mapping):
        return _err(req_id, INVALID_PARAMS, "Invalid params")
    bundle = build_default_mcp_tools(
        project_root, global_config_path=global_config_path, project_config_path=project_config_path)
    handlers = dict(bundle["handlers"])
    if tool_handlers:
        handlers.update(tool_handlers)
    ctx = {"specs": bundle["specs"], "handlers": handlers}
    return _dispatch(message["method"], params, req_id, ctx)


def serve_mcp_stdio(project_root, *, instream=None, outstream=None,
                    global_config_path=None, project_config_path=None):
    reader = sys.stdin.buffer if instream is None else instream
    writer = sys.stdout.buffer if outstream is None else outstream
    root = Path(project_root)
    while True:
        message, framing = read_jsonrpc_message(reader)
        if message is None:
            return 0
        if _is_parse_error(message):
            response = message
        else:
            response = handle_mcp_request(
                message, project_root=root, global_config_path=global_config_path,
                project_config_path=project_config_path)
        if response is not None:
            write_jsonrpc_message(writer, response, framing=framing)
