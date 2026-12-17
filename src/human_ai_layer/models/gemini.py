"""Google Gemini REST API driver using Python stdlib only."""

from __future__ import annotations

from collections.abc import Iterator
import json
import time
import urllib.error
import urllib.request

from ..protocol import ModelRequest, ModelResponse, ModelStreamChunk
from .base import ModelCapabilities, ModelDriver, ModelError


class GeminiDriver(ModelDriver):
    """Zero-dependency Gemini API driver compatible with Windows ARM64."""

    BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"

    def __init__(self, api_key: str, model: str = "gemini-2.5-flash") -> None:
        self.api_key = api_key.strip()
        self.model = model.strip() or "gemini-2.5-flash"

    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(
            name="gemini",
            default_model=self.model,
            is_local=False,
            supports_streaming=True,
            supports_vision=True,
            supports_tools=True,
            endpoint=self.BASE_URL,
        )

    def is_available(self) -> bool:
        return bool(self.api_key)

    def _build_body(self, request: ModelRequest) -> dict[str, object]:
        body: dict[str, object] = {
            "contents": [{"role": "user", "parts": [{"text": request.prompt}]}],
            "generationConfig": {
                "maxOutputTokens": request.max_tokens,
                "temperature": request.temperature,
            },
        }
        if request.system:
            body["systemInstruction"] = {"parts": [{"text": request.system}]}
        return body

    def generate(self, request: ModelRequest) -> ModelResponse:
        if not self.api_key:
            raise ModelError("GEMINI_API_KEY is not configured.")

        url = f"{self.BASE_URL}/{self.model}:generateContent?key={self.api_key}"
        body = self._build_body(request)

        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=request.timeout_s) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="ignore")[:300]
            raise ModelError(f"Gemini HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise ModelError(f"Gemini request failed: {exc}") from exc

        latency_ms = (time.perf_counter() - t0) * 1000.0
        text = self._extract_text(raw)
        usage_meta = raw.get("usageMetadata") or {}
        usage = {
            "input_tokens": int(usage_meta.get("promptTokenCount", 0)),
            "output_tokens": int(usage_meta.get("candidatesTokenCount", 0)),
        }
        return ModelResponse(
            text=text,
            driver="gemini",
            model=self.model,
            latency_ms=latency_ms,
            is_local=False,
            confidence=0.80,
            usage=usage,
            raw=raw,
        )

    def generate_stream(self, request: ModelRequest) -> Iterator[ModelStreamChunk]:
        if not self.api_key:
            raise ModelError("GEMINI_API_KEY is not configured.")

        url = f"{self.BASE_URL}/{self.model}:streamGenerateContent?alt=sse&key={self.api_key}"
        req = urllib.request.Request(
            url,
            data=json.dumps(self._build_body(request)).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        t0 = time.perf_counter()
        last_usage: dict[str, int] = {}
        try:
            with urllib.request.urlopen(req, timeout=request.timeout_s) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="ignore").strip()
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if not payload or payload == "[DONE]":
                        continue
                    raw = json.loads(payload)
                    delta = self._extract_raw_parts(raw)
                    usage_meta = raw.get("usageMetadata") or {}
                    if usage_meta:
                        last_usage = {
                            "input_tokens": int(usage_meta.get("promptTokenCount", 0)),
                            "output_tokens": int(usage_meta.get("candidatesTokenCount", 0)),
                        }
                    if delta:
                        yield ModelStreamChunk(
                            delta=delta,
                            driver="gemini",
                            model=self.model,
                            is_local=False,
                            done=False,
                            confidence=0.80,
                        )
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="ignore")[:300]
            raise ModelError(f"Gemini HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise ModelError(f"Gemini stream failed: {exc}") from exc

        yield ModelStreamChunk(
            delta="",
            driver="gemini",
            model=self.model,
            is_local=False,
            done=True,
            confidence=0.80,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            usage=last_usage,
        )

    @staticmethod
    def _extract_raw_parts(raw: dict[str, object]) -> str:
        candidates = raw.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            return ""
        first = candidates[0] if isinstance(candidates[0], dict) else {}
        content = first.get("content") if isinstance(first.get("content"), dict) else {}
        parts = content.get("parts")
        if not isinstance(parts, list):
            return ""
        return "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))

    @staticmethod
    def _extract_text(raw: dict[str, object]) -> str:
        return GeminiDriver._extract_raw_parts(raw).strip()
