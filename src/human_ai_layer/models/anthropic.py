"""Anthropic Messages API driver using Python stdlib only."""

from __future__ import annotations

from collections.abc import Iterator
import json
import time
from typing import Any
import urllib.error
import urllib.request

from ..privacy import redact_secrets, sanitize_payload
from ..protocol import ModelRequest, ModelResponse, ModelStreamChunk, PrivacyTier
from .base import ModelCapabilities, ModelDriver, ModelError


class AnthropicDriver(ModelDriver):
    """Zero-dependency Anthropic Messages API driver with strict FW-T2 egress redaction."""

    DEFAULT_URL = "https://api.anthropic.com/v1/messages"
    API_VERSION = "2023-06-01"

    def __init__(
        self,
        api_key: str,
        model: str = "claude-sonnet-4-20250514",
        base_url: str = DEFAULT_URL,
        anthropic_version: str = API_VERSION,
    ) -> None:
        self.api_key = api_key.strip()
        self.model = model.strip() or "claude-sonnet-4-20250514"
        self.base_url = base_url.strip() or self.DEFAULT_URL
        self.anthropic_version = anthropic_version.strip() or self.API_VERSION

    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(
            name="anthropic",
            default_model=self.model,
            is_local=False,
            supports_streaming=True,
            supports_vision=True,
            supports_tools=True,
            endpoint=self.base_url,
        )

    def is_available(self) -> bool:
        return bool(self.api_key)

    def _build_http_request(
        self, request: ModelRequest, *, stream: bool
    ) -> urllib.request.Request:
        if request.privacy == PrivacyTier.LOCAL_ONLY:
            raise ModelError("AnthropicDriver blocked for PrivacyTier.LOCAL_ONLY.")
        if not self.api_key:
            raise ModelError("ANTHROPIC_API_KEY is not configured.")

        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max(1, int(request.max_tokens)),
            "temperature": request.temperature,
            "messages": [{"role": "user", "content": redact_secrets(request.prompt)}],
        }
        if request.system:
            body["system"] = redact_secrets(request.system)
        tools = request.metadata.get("tools")
        if isinstance(tools, list) and tools:
            body["tools"] = [
                sanitize_payload(t) if isinstance(t, dict) else t for t in tools[:20]
            ]
        if stream:
            body["stream"] = True

        return urllib.request.Request(
            self.base_url,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-api-key": self.api_key,
                "anthropic-version": self.anthropic_version,
            },
            method="POST",
        )

    @staticmethod
    def _extract_text(raw: dict[str, Any]) -> str:
        blocks = raw.get("content")
        if not isinstance(blocks, list):
            return ""
        parts: list[str] = []
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                parts.append(str(block.get("text", "")))
            elif block.get("type") == "tool_use":
                parts.append(
                    f"[tool_use:{block.get('name', 'tool')}] "
                    + json.dumps(block.get("input", {}), ensure_ascii=False)
                )
        return "".join(parts).strip()

    def generate(self, request: ModelRequest) -> ModelResponse:
        req = self._build_http_request(request, stream=False)
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=request.timeout_s) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="ignore")[:300]
            raise ModelError(f"Anthropic HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise ModelError(f"Anthropic request failed: {exc}") from exc

        usage_raw = raw.get("usage") or {}
        usage = {
            "input_tokens": int(usage_raw.get("input_tokens", 0)),
            "output_tokens": int(usage_raw.get("output_tokens", 0)),
        }
        return ModelResponse(
            text=self._extract_text(raw),
            driver="anthropic",
            model=str(raw.get("model") or self.model),
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            is_local=False,
            confidence=0.82,
            usage=usage,
            raw=raw,
        )

    def generate_stream(self, request: ModelRequest) -> Iterator[ModelStreamChunk]:
        req = self._build_http_request(request, stream=True)
        t0 = time.perf_counter()
        usage: dict[str, int] = {"input_tokens": 0, "output_tokens": 0}
        try:
            with urllib.request.urlopen(req, timeout=request.timeout_s) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="ignore").strip()
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if not payload or payload == "[DONE]":
                        continue
                    chunk = self._parse_sse_event(json.loads(payload), usage)
                    if chunk is not None:
                        yield chunk
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="ignore")[:300]
            raise ModelError(f"Anthropic HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise ModelError(f"Anthropic stream failed: {exc}") from exc

        yield ModelStreamChunk(
            delta="",
            driver="anthropic",
            model=self.model,
            is_local=False,
            done=True,
            confidence=0.82,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            usage=usage,
        )

    def _parse_sse_event(
        self, event: dict[str, Any], usage: dict[str, int]
    ) -> ModelStreamChunk | None:
        ev_type = str(event.get("type", ""))
        if ev_type == "error":
            err = event.get("error") or {}
            raise ModelError(f"Anthropic stream error: {err.get('message', err)}")
        if ev_type == "message_start":
            msg = event.get("message") or {}
            msg_usage = msg.get("usage") or {}
            if "input_tokens" in msg_usage:
                usage["input_tokens"] = int(msg_usage["input_tokens"])
            return None
        if ev_type == "message_delta":
            delta_usage = event.get("usage") or {}
            if "output_tokens" in delta_usage:
                usage["output_tokens"] = int(delta_usage["output_tokens"])
            return None
        if ev_type == "content_block_delta":
            delta = event.get("delta") or {}
            if delta.get("type") == "text_delta":
                text = str(delta.get("text", ""))
                if text:
                    return ModelStreamChunk(
                        delta=text,
                        driver="anthropic",
                        model=self.model,
                        is_local=False,
                        done=False,
                        confidence=0.82,
                    )
        return None
