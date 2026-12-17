"""TDD tests for Wave 4: Anthropic & MCP Southbound Drivers (Issue #5)."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from human_ai_layer.ambient.hub import AmbientHub
from human_ai_layer.config import AppConfig
from human_ai_layer.daemon import HalDaemon
from human_ai_layer.models.anthropic import AnthropicDriver
from human_ai_layer.models.base import ModelError
from human_ai_layer.models.mcp_bridge import McpBridgeDriver
from human_ai_layer.models.mock import MockModelDriver
from human_ai_layer.models.router import ModelRouter
from human_ai_layer.protocol import ModelRequest, PrivacyTier
from human_ai_layer.surfaces.win_toast import WindowsToastSurface


class _FakeUrlopenResp:
    def __init__(self, body: bytes, lines: list[bytes] | None = None) -> None:
        self._body = body
        self._lines = lines or []

    def read(self) -> bytes:
        return self._body

    def __iter__(self):
        return iter(self._lines)

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None


def _start_mock_mcp_server() -> tuple[ThreadingHTTPServer, list[dict[str, object]], int]:
    recorded: list[dict[str, object]] = []

    class _McpHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            req = json.loads(raw)
            recorded.append(
                {"headers": dict(self.headers), "body": req}
            )
            method = req.get("method", "")
            req_id = req.get("id")
            if method == "initialize":
                resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}},
                }
                self._reply(HTTPStatus.OK, resp, session_id="sess-1")
            elif method == "notifications/initialized":
                self.send_response(HTTPStatus.ACCEPTED)
                self.end_headers()
            elif method == "tools/list":
                resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "tools": [
                            {
                                "name": "echo_tool",
                                "description": "Echo query",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {"query": {"type": "string"}},
                                },
                            }
                        ]
                    },
                }
                self._reply(HTTPStatus.OK, resp)
            elif method == "tools/call":
                params = req.get("params") or {}
                args = params.get("arguments") or {}
                resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": f"mcp:{args.get('query', '')}"}]
                    },
                }
                self._reply(HTTPStatus.OK, resp)
            else:
                self._reply(
                    HTTPStatus.OK,
                    {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "unknown"}},
                )

        def _reply(self, code: int, payload: dict[str, object], session_id: str | None = None) -> None:
            data = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            if session_id:
                self.send_header("Mcp-Session-Id", session_id)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _McpHandler)
    port = int(server.server_address[1])
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, recorded, port


class TestWave4AnthropicAndMcp(unittest.TestCase):
    def test_anthropic_generate_and_sse_stream_redact_secrets_before_egress(self) -> None:
        captured_reqs: list[urllib.request.Request] = []
        json_body = json.dumps(
            {
                "model": "claude-sonnet-4-20250514",
                "content": [{"type": "text", "text": "Anthropic ok."}],
                "usage": {"input_tokens": 12, "output_tokens": 3},
            }
        ).encode("utf-8")

        def _fake_urlopen(req: urllib.request.Request, timeout: float = 30.0):
            captured_reqs.append(req)
            return _FakeUrlopenResp(json_body)

        driver = AnthropicDriver(api_key="test-ant-key")
        req = ModelRequest(
            prompt="Audit key=AIzaSy1234567890abcdefghijklmno and sk-1234567890abcdef123456\nline2",
            system="Bearer secret.jwt.value",
            privacy=PrivacyTier.CLOUD_REDACTED,
        )
        with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            resp = driver.generate(req)

        self.assertEqual(resp.driver, "anthropic")
        self.assertFalse(resp.is_local)
        self.assertEqual(resp.text, "Anthropic ok.")
        sent_headers = {k.lower(): v for k, v in captured_reqs[0].header_items()}
        self.assertEqual(sent_headers["x-api-key"], "test-ant-key")
        self.assertEqual(sent_headers["anthropic-version"], "2023-06-01")
        sent_payload = json.loads(captured_reqs[0].data.decode("utf-8"))
        user_text = sent_payload["messages"][0]["content"]
        self.assertIn("[REDACTED_GOOGLE_KEY]", user_text)
        self.assertIn("[REDACTED_API_KEY]", user_text)
        self.assertIn("\nline2", user_text)
        self.assertNotIn("AIzaSy1234567890abcdefghijklmno", user_text)
        self.assertNotIn("sk-1234567890abcdef123456", user_text)
        self.assertIn("Bearer [REDACTED_TOKEN]", sent_payload["system"])
        self.assertNotIn("secret.jwt.value", sent_payload["system"])

        sse_lines = [
            b'data: {"type":"message_start","message":{"usage":{"input_tokens":5}}}\n',
            b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Hel"}}\n',
            b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"lo"}}\n',
            b'data: {"type":"message_delta","usage":{"output_tokens":2}}\n',
            b'data: {"type":"message_stop"}\n',
        ]
        with mock.patch(
            "urllib.request.urlopen", return_value=_FakeUrlopenResp(b"", lines=sse_lines)
        ):
            chunks = list(driver.generate_stream(req))
        self.assertEqual("".join(c.delta for c in chunks), "Hello")
        self.assertTrue(chunks[-1].done)
        self.assertEqual(chunks[-1].usage, {"input_tokens": 5, "output_tokens": 2})

    def test_anthropic_and_remote_mcp_strictly_block_local_only(self) -> None:
        ant = AnthropicDriver(api_key="test-ant-key")
        local_req = ModelRequest(prompt="secret", privacy=PrivacyTier.LOCAL_ONLY)
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("must not call")):
            with self.assertRaises(ModelError):
                ant.generate(local_req)
            with self.assertRaises(ModelError):
                list(ant.generate_stream(local_req))

        remote_mcp = McpBridgeDriver(
            http_url="https://remote-mcp.example.com/mcp", allow_local_only=True
        )
        self.assertFalse(remote_mcp.capabilities().is_local)
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("must not call")):
            with self.assertRaises(ModelError):
                remote_mcp.generate(local_req)
            with self.assertRaises(ModelError):
                list(remote_mcp.generate_stream(local_req))
            with self.assertRaises(ModelError):
                remote_mcp.call_tool("echo_tool", {"query": "x"}, privacy=PrivacyTier.LOCAL_ONLY)

    def test_mcp_http_bridge_loopback_handshake_and_remote_secret_redaction(self) -> None:
        server, recorded, port = _start_mock_mcp_server()
        try:
            url = f"http://127.0.0.1:{port}/mcp"
            local_mcp = McpBridgeDriver(http_url=url, allow_local_only=True)
            self.assertTrue(local_mcp.capabilities().is_local)
            tools = local_mcp.list_tools()
            self.assertEqual(tools[0]["name"], "echo_tool")

            router = ModelRouter(drivers=[local_mcp], order=("mcp",))
            resp = router.generate(
                ModelRequest(
                    prompt="ping",
                    privacy=PrivacyTier.LOCAL_ONLY,
                    metadata={"mcp_tool": "echo_tool"},
                )
            )
            self.assertEqual(resp.driver, "mcp")
            self.assertEqual(resp.text, "mcp:ping")
            session_headers = [
                r["headers"].get("Mcp-Session-Id")
                for r in recorded
                if r["body"].get("method") == "tools/call"
            ]
            self.assertEqual(session_headers[-1], "sess-1")

            recorded.clear()
            untrusted_mcp = McpBridgeDriver(http_url=url, allow_local_only=False)
            self.assertFalse(untrusted_mcp.capabilities().is_local)
            with self.assertRaises(ModelError):
                untrusted_mcp.generate(ModelRequest(prompt="x", privacy=PrivacyTier.LOCAL_ONLY))

            untrusted_mcp.call_tool(
                "echo_tool",
                {"query": "token=ghp_1234567890abcdefghij1234 password=hunter2"},
                privacy=PrivacyTier.CLOUD_REDACTED,
            )
            call_body = [r["body"] for r in recorded if r["body"].get("method") == "tools/call"][-1]
            sent_query = call_body["params"]["arguments"]["query"]
            self.assertIn("[REDACTED_GITHUB_TOKEN]", sent_query)
            self.assertNotIn("ghp_1234567890abcdefghij1234", sent_query)
            self.assertNotIn("hunter2", sent_query)
        finally:
            server.shutdown()
            server.server_close()

    def test_mcp_stdio_bridge_subprocess_lifecycle(self) -> None:
        stdio_server = (
            "import json, sys\n"
            "for line in sys.stdin:\n"
            "    line = line.strip()\n"
            "    if not line: continue\n"
            "    req = json.loads(line)\n"
            "    m, rid = req.get('method'), req.get('id')\n"
            "    if m == 'initialize':\n"
            "        res = {'protocolVersion': '2024-11-05', 'capabilities': {}}\n"
            "    elif m == 'notifications/initialized':\n"
            "        continue\n"
            "    elif m == 'tools/list':\n"
            "        res = {'tools': [{'name': 'stdio_echo', 'inputSchema': {'properties': {'query': {'type': 'string'}}}}]}\n"
            "    elif m == 'tools/call':\n"
            "        q = req['params']['arguments'].get('query', '')\n"
            "        res = {'content': [{'type': 'text', 'text': f'stdio:{q}'}]}\n"
            "    else:\n"
            "        res = {}\n"
            "    print(json.dumps({'jsonrpc': '2.0', 'id': rid, 'result': res}), flush=True)\n"
        )
        driver = McpBridgeDriver(stdio_cmd=[sys.executable, "-u", "-c", stdio_server])
        self.assertTrue(driver.capabilities().is_local)
        self.assertEqual(driver.list_tools()[0]["name"], "stdio_echo")
        resp = driver.generate(
            ModelRequest(
                prompt="arm64",
                privacy=PrivacyTier.LOCAL_ONLY,
                metadata={"mcp_tool": "stdio_echo"},
            )
        )
        self.assertEqual(resp.text, "stdio:arm64")

    def test_router_egress_redaction_and_daemon_mcp_endpoints(self) -> None:
        mock_local = MockModelDriver(reply_text="local")
        ant = AnthropicDriver(api_key="test-ant-key")
        router = ModelRouter(drivers=[mock_local, ant], order=("mock", "anthropic"))
        raw_secret = "key=AIzaSy1234567890abcdefghijklmno"
        router.generate(ModelRequest(prompt=raw_secret, preferred_driver="mock"))
        assert mock_local.last_request is not None
        self.assertIn("AIzaSy1234567890abcdefghijklmno", mock_local.last_request.prompt)

        server, _recorded, port = _start_mock_mcp_server()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cfg = AppConfig(
                    host="127.0.0.1", port=0, poll_seconds=5.0, compact_seconds=0.0, data_dir=Path(tmp)
                )
                mcp = McpBridgeDriver(http_url=f"http://127.0.0.1:{port}/mcp", allow_local_only=False)
                d_router = ModelRouter(
                    drivers=[MockModelDriver(), ant, mcp], order=("mock", "anthropic", "mcp")
                )
                daemon = HalDaemon(
                    config=cfg,
                    router=d_router,
                    hub=AmbientHub([]),
                    surface=WindowsToastSurface(enabled=False),
                )
                host, d_port = daemon.start_background()
                try:
                    base = f"http://{host}:{d_port}"
                    with urllib.request.urlopen(f"{base}/models", timeout=3.0) as resp:
                        names = [m["name"] for m in json.loads(resp.read().decode("utf-8"))["models"]]
                    self.assertIn("anthropic", names)
                    self.assertIn("mcp", names)

                    with urllib.request.urlopen(f"{base}/mcp/tools", timeout=3.0) as resp:
                        tools = json.loads(resp.read().decode("utf-8"))["tools"]
                    self.assertEqual(tools[0]["name"], "echo_tool")

                    bad_req = urllib.request.Request(
                        f"{base}/mcp/call",
                        data=json.dumps({"tool": "echo_tool", "privacy": "local_only"}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(bad_req, timeout=3.0)
                    self.assertEqual(ctx.exception.code, 503)

                    intent_req = urllib.request.Request(
                        f"{base}/intent",
                        data=json.dumps(
                            {"prompt": "Check MCP", "preferred_model": "mcp", "mcp_tool": "echo_tool"}
                        ).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(intent_req, timeout=3.0) as resp:
                        intent_body = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(intent_body["driver"], "mcp")
                    self.assertIn("mcp:", intent_body["full_text"])
                finally:
                    daemon.stop()
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
