"""Local Ollama HTTP driver using Python stdlib only."""

from __future__ import annotations

from collections.abc import Iterator
import json
import time
import urllib.error
import urllib.request

from ..protocol import ModelRequest, ModelResponse, ModelStreamChunk
from .base import ModelCapabilities, ModelDriver, ModelError


class OllamaDriver(ModelDriver):
    """Zero-dependency local Ollama driver (default http://127.0.0.1:11434)."""

    def __init__(
        self,
        host: str = "http://127.0.0.1:11434",
        model: str = "llama3.2:3b",
    ) -> None:
        self.host = host.rstrip("/")
        self.model = model.strip() or "llama3.2:3b"

    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(
            name="ollama",
            default_model=self.model,
            is_local=True,
            supports_streaming=True,
            supports_vision=False,
            supports_tools=True,
            endpoint=self.host,
        )

    def is_available(self) -> bool:
        try:
            req = urllib.request.Request(f"{self.host}/api/tags", method="GET")
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                return resp.status == 200
        except (urllib.error.URLError, TimeoutError, OSError):
            return False

    def _build_chat_request(
        self, request: ModelRequest, *, stream: bool
    ) -> urllib.request.Request:
        messages = []
        if request.system:
            messages.append({"role": "system", "content": request.system})
        messages.append({"role": "user", "content": request.prompt})
        body = {
            "model": self.model,
            "messages": messages,
            "stream": stream,
            "options": {
                "temperature": request.temperature,
                "num_predict": request.max_tokens,
            },
        }
        return urllib.request.Request(
            f"{self.host}/api/chat",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )

    def generate(self, request: ModelRequest) -> ModelResponse:
        req = self._build_chat_request(request, stream=False)
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=request.timeout_s) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="ignore")[:300]
            raise ModelError(f"Ollama HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ModelError(f"Ollama request failed ({self.host}): {exc}") from exc

        latency_ms = (time.perf_counter() - t0) * 1000.0
        message = raw.get("message") if isinstance(raw.get("message"), dict) else {}
        text = str(message.get("content", "")).strip()
        usage = {
            "input_tokens": int(raw.get("prompt_eval_count", 0)),
            "output_tokens": int(raw.get("eval_count", 0)),
        }
        return ModelResponse(
            text=text,
            driver="ollama",
            model=str(raw.get("model") or self.model),
            latency_ms=latency_ms,
            is_local=True,
            confidence=0.72,
            usage=usage,
            raw=raw,
        )

    def generate_stream(self, request: ModelRequest) -> Iterator[ModelStreamChunk]:
        req = self._build_chat_request(request, stream=True)
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=request.timeout_s) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="ignore").strip()
                    if not line:
                        continue
                    item = json.loads(line)
                    msg = item.get("message") if isinstance(item.get("message"), dict) else {}
                    delta = str(msg.get("content", ""))
                    done = bool(item.get("done", False))
                    usage = (
                        {
                            "input_tokens": int(item.get("prompt_eval_count", 0)),
                            "output_tokens": int(item.get("eval_count", 0)),
                        }
                        if done
                        else {}
                    )
                    yield ModelStreamChunk(
                        delta=delta,
                        driver="ollama",
                        model=str(item.get("model") or self.model),
                        is_local=True,
                        done=done,
                        confidence=0.72,
                        latency_ms=(time.perf_counter() - t0) * 1000.0 if done else 0.0,
                        usage=usage,
                    )
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="ignore")[:300]
            raise ModelError(f"Ollama HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise ModelError(f"Ollama stream failed ({self.host}): {exc}") from exc
