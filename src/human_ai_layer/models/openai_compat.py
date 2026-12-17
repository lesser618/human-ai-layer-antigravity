"""Generic OpenAI-compatible HTTP driver (LM Studio, vLLM, OpenAI, Groq, etc.)."""

from __future__ import annotations

from collections.abc import Iterator
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from ..protocol import ModelRequest, ModelResponse, ModelStreamChunk
from .base import ModelCapabilities, ModelDriver, ModelError


def _looks_local(base_url: str) -> bool:
    host = (urllib.parse.urlparse(base_url).hostname or "").lower()
    return host in {"localhost", "127.0.0.1", "::1"}


class OpenAICompatDriver(ModelDriver):
    """Interoperable driver for any OpenAI `/chat/completions` compatible server."""

    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        model: str = "",
        name: str = "openai_compat",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key.strip()
        self.model = model.strip()
        self.name = name

    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(
            name=self.name,
            default_model=self.model or "default",
            is_local=_looks_local(self.base_url),
            supports_streaming=True,
            supports_vision=False,
            supports_tools=True,
            endpoint=self.base_url,
        )

    def is_available(self) -> bool:
        return bool(self.base_url and self.model)

    def _build_chat_request(
        self, request: ModelRequest, *, stream: bool
    ) -> urllib.request.Request:
        messages = []
        if request.system:
            messages.append({"role": "system", "content": request.system})
        messages.append({"role": "user", "content": request.prompt})

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        body: dict[str, object] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": request.max_tokens,
            "temperature": request.temperature,
        }
        if stream:
            body["stream"] = True
        return urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )

    def generate(self, request: ModelRequest) -> ModelResponse:
        if not self.is_available():
            raise ModelError("OPENAI_COMPAT_BASE_URL and OPENAI_COMPAT_MODEL are required.")

        req = self._build_chat_request(request, stream=False)
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=request.timeout_s) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="ignore")[:300]
            raise ModelError(f"{self.name} HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ModelError(f"{self.name} request failed: {exc}") from exc

        latency_ms = (time.perf_counter() - t0) * 1000.0
        choices = raw.get("choices") or []
        msg = choices[0].get("message", {}) if choices and isinstance(choices[0], dict) else {}
        text = str(msg.get("content", "")).strip()
        usage_raw = raw.get("usage") or {}
        usage = {
            "input_tokens": int(usage_raw.get("prompt_tokens", 0)),
            "output_tokens": int(usage_raw.get("completion_tokens", 0)),
        }
        return ModelResponse(
            text=text,
            driver=self.name,
            model=str(raw.get("model") or self.model),
            latency_ms=latency_ms,
            is_local=_looks_local(self.base_url),
            confidence=0.76,
            usage=usage,
            raw=raw,
        )

    def generate_stream(self, request: ModelRequest) -> Iterator[ModelStreamChunk]:
        if not self.is_available():
            raise ModelError("OPENAI_COMPAT_BASE_URL and OPENAI_COMPAT_MODEL are required.")

        req = self._build_chat_request(request, stream=True)
        is_local = _looks_local(self.base_url)
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=request.timeout_s) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="ignore").strip()
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if not payload:
                        continue
                    if payload == "[DONE]":
                        break
                    item = json.loads(payload)
                    choices = item.get("choices") or []
                    delta_obj = (
                        choices[0].get("delta", {})
                        if choices and isinstance(choices[0], dict)
                        else {}
                    )
                    delta = str(delta_obj.get("content", ""))
                    if delta:
                        yield ModelStreamChunk(
                            delta=delta,
                            driver=self.name,
                            model=str(item.get("model") or self.model),
                            is_local=is_local,
                            done=False,
                            confidence=0.76,
                        )
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="ignore")[:300]
            raise ModelError(f"{self.name} HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise ModelError(f"{self.name} stream failed: {exc}") from exc

        yield ModelStreamChunk(
            delta="",
            driver=self.name,
            model=self.model,
            is_local=is_local,
            done=True,
            confidence=0.76,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )
