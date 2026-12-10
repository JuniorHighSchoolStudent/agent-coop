"""End-to-end tests for the stdio MCP JSON-RPC server."""

import io
import json
import unittest
from pathlib import Path

from agent_coop.mcp_stdio_server import (
    MCP_PROTOCOL_VERSION, DASHBOARD_URI, handle_mcp_request, read_jsonrpc_message,
    serve_mcp_stdio, write_jsonrpc_message,
)

ROOT = Path(__file__).resolve().parents[1]
TOOL_NAMES = (
    "coop_status_snapshot", "coop_pool_gate", "coop_config_get", "coop_config_preview",
    "coop_config_apply", "coop_onboard_project", "coop_docs_audit",
)


def _pack(items, framing: str) -> bytes:
    chunks = []
    for kind, value in items:
        raw = value if kind == "raw" else json.dumps(value).encode("utf-8")
        if framing == "content-length":
            header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
            chunks.append(header + raw + b"\n")
        else:
            chunks.append(raw + b"\n\n")
    return b"".join(chunks)


def _dialogue():
    def call(req_id, name, arguments):
        return {"jsonrpc": "2.0", "id": req_id, "method": "tools/call",
                "params": {"name": name, "arguments": arguments}}

    return [
        ("json", {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": MCP_PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": {"name": "sample-host", "version": "0.1.0"},
        }}),
        ("json", {"jsonrpc": "2.0", "method": "notifications/initialized"}),
        ("raw", b"{not-json"),
        ("json", {"jsonrpc": "2.0", "id": 2, "method": "ping"}),
        ("json", {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
        ("json", call(4, "coop_pool_gate", {"pool_id": "pool-alpha", "enable_pools": ["pool-alpha"]})),
        ("json", call(5, "coop_docs_audit", {})),
        ("json", call(6, "coop_pool_gate", {
            "enable_pools": ["pool-beta"], "disable_pools": ["pool-beta"],
        })),
        ("json", call(7, "missing-tool", {})),
        ("json", {"jsonrpc": "2.0", "id": 8, "method": "resources/list"}),
        ("json", {"jsonrpc": "2.0", "id": 9, "method": "resources/read",
                  "params": {"uri": DASHBOARD_URI}}),
    ]


def _serve(framing: str) -> list[dict]:
    outgoing = io.BytesIO()
    code = serve_mcp_stdio(ROOT, instream=io.BytesIO(_pack(_dialogue(), framing)), outstream=outgoing)
    if code != 0:
        raise AssertionError(code)
    outgoing.seek(0)
    messages = []
    while True:
        message, seen = read_jsonrpc_message(outgoing)
        if message is None:
            break
        if seen != framing:
            raise AssertionError(seen)
        messages.append(message)
    return messages


def _index(messages):
    found, errors = {}, []
    for message in messages:
        error = message.get("error")
        if isinstance(error, dict) and error.get("code") == -32700 and message.get("id") is None:
            errors.append(message)
        else:
            found[message.get("id")] = message
    return found, errors


class FramingTests(unittest.TestCase):
    def test_line_and_content_length_roundtrip(self):
        payload = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        line_buf = io.BytesIO()
        write_jsonrpc_message(line_buf, payload)
        line_buf.seek(0)
        message, framing = read_jsonrpc_message(line_buf)
        self.assertEqual((framing, message["method"]), ("line", "ping"))
        raw = json.dumps(payload).encode("utf-8")
        header = f"content-length: {len(raw)}\r\nContent-Type: application/json\r\n\r\n".encode("ascii")
        parsed, seen = read_jsonrpc_message(io.BytesIO(b"\r\n" + header + raw))
        self.assertEqual((seen, parsed["id"]), ("content-length", 1))
        flagged = io.BytesIO()
        write_jsonrpc_message(flagged, payload, use_content_length=True)
        self.assertTrue(flagged.getvalue().startswith(b"Content-Length:"))

    def test_eof_and_direct_parse_error(self):
        message, framing = read_jsonrpc_message(io.BytesIO(b""))
        self.assertEqual((message, framing), (None, "eof"))
        bad, seen = read_jsonrpc_message(io.BytesIO(b"\n{not-json}\n"))
        self.assertEqual((seen, bad["error"]["code"]), ("line", -32700))

    def test_empty_and_notification_write_nothing(self):
        silent = io.BytesIO()
        note = _pack([("json", {"jsonrpc": "2.0", "method": "notifications/initialized"})], "line")
        self.assertEqual(serve_mcp_stdio(ROOT, instream=io.BytesIO(b""), outstream=silent), 0)
        self.assertEqual(silent.getvalue(), b"")
        self.assertEqual(serve_mcp_stdio(ROOT, instream=io.BytesIO(note), outstream=silent), 0)
        self.assertEqual(silent.getvalue(), b"")


class SessionTests(unittest.TestCase):
    def test_line_and_content_length_sessions(self):
        for framing in ("line", "content-length"):
            self._assert_session(_serve(framing))

    def _assert_session(self, messages):
        self.assertEqual(len(messages), 10)
        found, errors = _index(messages)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["error"]["code"], -32700)
        self._assert_handshake(found)
        self._assert_tools(found)
        self._assert_resources(found)

    def _assert_handshake(self, found):
        init = found[1]["result"]
        self.assertEqual(init["protocolVersion"], MCP_PROTOCOL_VERSION)
        self.assertEqual(init["serverInfo"], {"name": "agent-coop", "version": "0.1.0"})
        self.assertEqual(set(init["capabilities"]), {"tools", "resources"})
        self.assertEqual(found[2]["result"], {})
        names = [item["name"] for item in found[3]["result"]["tools"]]
        self.assertEqual(tuple(names), TOOL_NAMES)
        for item in found[3]["result"]["tools"]:
            self.assertEqual(item["inputSchema"]["type"], "object")

    def _assert_tools(self, found):
        gate = found[4]["result"]
        self.assertFalse(gate["isError"])
        verdict = gate["structuredContent"]["verdict"]
        self.assertEqual(verdict["backend_pool_id"], "pool-alpha")
        self.assertTrue(verdict["allowed"])
        text = json.loads(gate["content"][0]["text"])
        self.assertEqual(text["verdict"]["backend_pool_id"], "pool-alpha")
        audit = found[5]["result"]
        self.assertFalse(audit["isError"])
        self.assertIn("aligned", audit["structuredContent"])
        failed = found[6]["result"]
        self.assertTrue(failed["isError"])
        body = json.loads(failed["content"][0]["text"])
        self.assertEqual(body["error"], "conflicting_pool_gate_override")
        self.assertEqual(found[7]["error"]["code"], -32602)
        self.assertNotIn("result", found[7])

    def _assert_resources(self, found):
        listed = found[8]["result"]["resources"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["uri"], DASHBOARD_URI)
        self.assertEqual(listed[0]["name"], "Project Status & Config Summary")
        self.assertEqual(listed[0]["mimeType"], "application/json")
        content = found[9]["result"]["contents"][0]
        self.assertEqual(content["uri"], DASHBOARD_URI)
        summary = json.loads(content["text"])
        self.assertIn("pool_gates", summary)
        self.assertIn("doc_audit", summary)

    def test_unknown_method_and_direct_notification(self):
        unknown = handle_mcp_request(
            {"jsonrpc": "2.0", "id": 3, "method": "no/such"}, project_root=ROOT,
        )
        self.assertEqual(unknown["error"]["code"], -32601)
        note = handle_mcp_request(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}, project_root=ROOT,
        )
        self.assertIsNone(note)
