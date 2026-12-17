"""MCP (Model Context Protocol) JSON-RPC 2.0 Southbound bridge (100% stdlib).

Supports both HTTP JSON-RPC endpoints and local subprocess stdio MCP servers.
Enforces PrivacyTier.LOCAL_ONLY blocking and secret redaction on non-local bridges.
"""

from __future__ import annotations

from collections.abc import Sequence
import json
import os
import shlex
import subprocess
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from ..privacy import redact_secrets
from ..protocol import ModelRequest, ModelResponse, PrivacyTier
from .base import ModelCapabilities, ModelDriver, ModelError

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _scrub_mcp_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        return {k: _scrub_mcp_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_mcp_value(v) for v in value[:40]]
    return value


def _parse_jsonrpc_body(raw_text: str) -> dict[str, Any]:
    stripped = raw_text.strip()
    if not stripped:
        return {}
    if stripped.startswith("{"):
        return json.loads(stripped)
    for line in stripped.splitlines():
        line_s = line.strip()
        if line_s.startswith("data:"):
            payload = line_s[5:].strip()
            if payload and payload != "[DONE]":
                return json.loads(payload)
    raise ModelError("Unrecognized MCP HTTP response payload.")


class McpBridgeDriver(ModelDriver):
    """Southbound MCP tool-bridge adapter (HTTP JSON-RPC + local stdio)."""

    def __init__(
        self,
        *,
        http_url: str = "",
        api_key: str = "",
        stdio_cmd: str | Sequence[str] = "",
        default_tool: str = "",
        allow_local_only: bool = True,
        timeout_s: float = 20.0,
        name: str = "mcp",
    ) -> None:
        self.http_url = http_url.strip()
        self.api_key = api_key.strip()
        if isinstance(stdio_cmd, str):
            self._stdio_argv = shlex.split(stdio_cmd, posix=(os.name != "nt")) if stdio_cmd.strip() else []
        else:
            self._stdio_argv = [str(part) for part in stdio_cmd if str(part)]
        self.default_tool = default_tool.strip()
        self.allow_local_only = bool(allow_local_only)
        self.timeout_s = max(1.0, float(timeout_s))
        self.name = name

    def _is_local_transport(self) -> bool:
        if self.http_url:
            host = (urllib.parse.urlparse(self.http_url).hostname or "").lower()
            return self.allow_local_only and host in _LOOPBACK_HOSTS
        if self._stdio_argv:
            return self.allow_local_only
        return False

    def capabilities(self) -> ModelCapabilities:
        endpoint = self.http_url or (" ".join(self._stdio_argv) if self._stdio_argv else "")
        return ModelCapabilities(
            name=self.name,
            default_model=self.default_tool or "mcp-jsonrpc-2.0",
            is_local=self._is_local_transport(),
            supports_streaming=False,
            supports_vision=False,
            supports_tools=True,
            endpoint=endpoint,
        )

    def is_available(self) -> bool:
        return bool(self.http_url or self._stdio_argv)

    def _enforce_privacy(self, privacy: PrivacyTier) -> None:
        if privacy == PrivacyTier.LOCAL_ONLY and not self._is_local_transport():
            raise ModelError(f"{self.name}: remote/untrusted MCP blocked for PrivacyTier.LOCAL_ONLY.")

    def _http_post_jsonrpc(
        self, payload: dict[str, Any], session_id: str | None, timeout_s: float
    ) -> tuple[dict[str, Any], str | None]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if session_id:
            headers["Mcp-Session-Id"] = session_id
        req = urllib.request.Request(
            self.http_url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                next_sid = resp.headers.get("Mcp-Session-Id") or session_id
                raw_text = resp.read().decode("utf-8", errors="ignore")
                return _parse_jsonrpc_body(raw_text), next_sid
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="ignore")[:300]
            raise ModelError(f"{self.name} HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise ModelError(f"{self.name} HTTP request failed: {exc}") from exc

    def _http_session_call(
        self, method: str, params: dict[str, Any] | None, timeout_s: float
    ) -> dict[str, Any]:
        init_req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "human-ai-layer", "version": "0.1.0"},
            },
        }
        _, sid = self._http_post_jsonrpc(init_req, None, timeout_s)
        self._http_post_jsonrpc(
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            sid,
            timeout_s,
        )
        call_req: dict[str, Any] = {"jsonrpc": "2.0", "id": 2, "method": method}
        if params is not None:
            call_req["params"] = params
        resp, _ = self._http_post_jsonrpc(call_req, sid, timeout_s)
        return self._unwrap_rpc_result(resp)

    def _stdio_session_call(
        self, method: str, params: dict[str, Any] | None, timeout_s: float
    ) -> dict[str, Any]:
        proc = subprocess.Popen(
            self._stdio_argv,
            shell=False,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            assert proc.stdin is not None and proc.stdout is not None
            messages = [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "human-ai-layer", "version": "0.1.0"},
                    },
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": method, "params": params or {}},
            ]
            for msg in messages:
                proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            proc.stdin.close()

            for line in proc.stdout:
                cleaned = line.strip()
                if not cleaned:
                    continue
                parsed = json.loads(cleaned)
                if parsed.get("id") == 2:
                    return self._unwrap_rpc_result(parsed)
            raise ModelError(f"{self.name}: stdio MCP server closed without responding.")
        except (OSError, json.JSONDecodeError) as exc:
            raise ModelError(f"{self.name} stdio MCP failed: {exc}") from exc
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=min(2.0, timeout_s))

    def _unwrap_rpc_result(self, resp: dict[str, Any]) -> dict[str, Any]:
        if "error" in resp and resp["error"] is not None:
            raise ModelError(f"{self.name} JSON-RPC error: {resp['error']}")
        result = resp.get("result")
        return result if isinstance(result, dict) else {"value": result}

    def _rpc_call(
        self, method: str, params: dict[str, Any] | None, timeout_s: float | None = None
    ) -> dict[str, Any]:
        if not self.is_available():
            raise ModelError(f"{self.name}: neither MCP HTTP URL nor stdio command is configured.")
        eff_timeout = self.timeout_s if timeout_s is None else max(1.0, float(timeout_s))
        if self.http_url:
            return self._http_session_call(method, params, eff_timeout)
        return self._stdio_session_call(method, params, eff_timeout)

    def list_tools(self, timeout_s: float | None = None) -> list[dict[str, Any]]:
        result = self._rpc_call("tools/list", {}, timeout_s=timeout_s)
        tools = result.get("tools")
        return tools if isinstance(tools, list) else []

    def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        privacy: PrivacyTier = PrivacyTier.CLOUD_REDACTED,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        self._enforce_privacy(privacy)
        args = dict(arguments or {})
        if not self._is_local_transport():
            args = _scrub_mcp_value(args)
        result = self._rpc_call(
            "tools/call",
            {"name": tool_name, "arguments": args},
            timeout_s=timeout_s,
        )
        if result.get("isError"):
            raise ModelError(f"{self.name} tool {tool_name!r} returned error: {result}")
        return result

    @staticmethod
    def _extract_tool_text(result: dict[str, Any]) -> str:
        content = result.get("content")
        if isinstance(content, list):
            texts = [
                str(item.get("text", ""))
                for item in content
                if isinstance(item, dict) and item.get("type") == "text"
            ]
            if texts:
                return "\n".join(texts).strip()
        return json.dumps(result, ensure_ascii=False)

    def _resolve_tool_target(self, request: ModelRequest) -> tuple[str, dict[str, Any]]:
        meta_tool = str(request.metadata.get("mcp_tool") or "").strip()
        raw_prompt = str(request.metadata.get("raw_prompt") or request.prompt).strip()
        if meta_tool:
            args = request.metadata.get("mcp_arguments")
            if isinstance(args, dict):
                return meta_tool, dict(args)
            return meta_tool, {"query": raw_prompt}
        if raw_prompt.startswith("@tool:"):
            head, _, rest = raw_prompt[6:].partition(" ")
            return head.strip(), {"query": rest.strip()}
        if self.default_tool:
            return self.default_tool, {"query": raw_prompt}
        raise ModelError(f"{self.name}: specify mcp_tool in metadata or HAL_MCP_DEFAULT_TOOL.")

    def generate(self, request: ModelRequest) -> ModelResponse:
        self._enforce_privacy(request.privacy)
        t0 = time.perf_counter()
        tool_name, args = self._resolve_tool_target(request)
        result = self.call_tool(
            tool_name,
            args,
            privacy=request.privacy,
            timeout_s=request.timeout_s,
        )
        return ModelResponse(
            text=self._extract_tool_text(result),
            driver=self.name,
            model=f"mcp:{tool_name}",
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            is_local=self._is_local_transport(),
            confidence=0.80,
            raw=result,
        )
