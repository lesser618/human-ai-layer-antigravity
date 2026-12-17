"""Southbound ModelRouter with privacy enforcement and ordered fallback."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from ..config import AppConfig
from ..privacy import redact_secrets, sanitize_payload
from ..protocol import ModelRequest, ModelResponse, ModelStreamChunk, PrivacyTier
from .anthropic import AnthropicDriver
from .base import ModelDriver, ModelError
from .gemini import GeminiDriver
from .mcp_bridge import McpBridgeDriver
from .ollama import OllamaDriver
from .openai_compat import OpenAICompatDriver


class ModelRouter:
    """Selects and invokes the best eligible ModelDriver for a ModelRequest."""

    def __init__(
        self,
        drivers: list[ModelDriver],
        order: tuple[str, ...] = ("ollama", "gemini", "anthropic", "openai_compat", "mcp"),
    ) -> None:
        self._drivers: dict[str, ModelDriver] = {
            d.capabilities().name: d for d in drivers
        }
        self._order = order

    @classmethod
    def from_config(cls, cfg: AppConfig) -> ModelRouter:
        drivers: list[ModelDriver] = [
            OllamaDriver(host=cfg.ollama_host, model=cfg.ollama_model),
            GeminiDriver(api_key=cfg.gemini_api_key, model=cfg.gemini_model),
            AnthropicDriver(
                api_key=cfg.anthropic_api_key,
                model=cfg.anthropic_model,
                base_url=cfg.anthropic_base_url,
            ),
            OpenAICompatDriver(
                base_url=cfg.openai_compat_base_url,
                api_key=cfg.openai_compat_api_key,
                model=cfg.openai_compat_model,
            ),
            McpBridgeDriver(
                http_url=cfg.mcp_http_url,
                api_key=cfg.mcp_api_key,
                stdio_cmd=cfg.mcp_stdio_cmd,
                default_tool=cfg.mcp_default_tool,
                allow_local_only=cfg.mcp_allow_local_only,
            ),
        ]
        return cls(drivers=drivers, order=cfg.model_order)

    def get_driver(self, name: str) -> ModelDriver | None:
        return self._drivers.get(name)

    def register(self, driver: ModelDriver) -> None:
        self._drivers[driver.capabilities().name] = driver

    def list_drivers(self) -> list[dict[str, Any]]:
        out = []
        for name, driver in self._drivers.items():
            caps = driver.capabilities().to_dict()
            caps["available"] = driver.is_available()
            caps["priority"] = self._order.index(name) if name in self._order else 999
            out.append(caps)
        out.sort(key=lambda item: item["priority"])
        return out

    def _candidate_names(self, request: ModelRequest) -> list[str]:
        ordered: list[str] = []
        if request.preferred_driver and request.preferred_driver in self._drivers:
            ordered.append(request.preferred_driver)
        for name in self._order:
            if name in self._drivers and name not in ordered:
                ordered.append(name)
        for name in self._drivers:
            if name not in ordered:
                ordered.append(name)
        return ordered

    @staticmethod
    def _prepare_request(request: ModelRequest, *, is_local: bool) -> ModelRequest:
        if is_local:
            return request
        return ModelRequest(
            prompt=redact_secrets(request.prompt),
            system=redact_secrets(request.system),
            privacy=request.privacy,
            preferred_driver=request.preferred_driver,
            max_tokens=request.max_tokens,
            temperature=request.temperature,
            timeout_s=request.timeout_s,
            metadata=sanitize_payload(request.metadata),
        )

    def generate(self, request: ModelRequest) -> ModelResponse:
        errors: list[str] = []
        for name in self._candidate_names(request):
            driver = self._drivers[name]
            caps = driver.capabilities()
            if request.privacy == PrivacyTier.LOCAL_ONLY and not caps.is_local:
                errors.append(f"{name}: skipped (cloud blocked for local_only)")
                continue
            if not driver.is_available():
                errors.append(f"{name}: unavailable")
                continue
            try:
                prepared = self._prepare_request(request, is_local=caps.is_local)
                return driver.generate(prepared)
            except ModelError as exc:
                errors.append(f"{name}: {exc}")
        joined = "; ".join(errors) if errors else "no drivers registered"
        raise ModelError(f"All eligible model drivers failed ({joined})")

    def generate_stream(self, request: ModelRequest) -> Iterator[ModelStreamChunk]:
        """Stream chunks from the first eligible driver, enforcing PrivacyTier eagerly."""
        errors: list[str] = []
        for name in self._candidate_names(request):
            driver = self._drivers[name]
            caps = driver.capabilities()
            if request.privacy == PrivacyTier.LOCAL_ONLY and not caps.is_local:
                errors.append(f"{name}: skipped (cloud blocked for local_only)")
                continue
            if not driver.is_available():
                errors.append(f"{name}: unavailable")
                continue
            try:
                prepared = self._prepare_request(request, is_local=caps.is_local)
                stream_it = iter(driver.generate_stream(prepared))
                first = next(stream_it)
            except StopIteration:
                errors.append(f"{name}: empty stream")
                continue
            except ModelError as exc:
                errors.append(f"{name}: {exc}")
                continue
            if request.privacy == PrivacyTier.LOCAL_ONLY and not first.is_local:
                raise ModelError(f"{name}: non-local chunk blocked for local_only")
            return self._guarded_stream(first, stream_it, name, request.privacy)
        joined = "; ".join(errors) if errors else "no drivers registered"
        raise ModelError(f"All eligible model drivers failed ({joined})")

    @staticmethod
    def _guarded_stream(
        first: ModelStreamChunk,
        rest: Iterator[ModelStreamChunk],
        driver_name: str,
        privacy: PrivacyTier,
    ) -> Iterator[ModelStreamChunk]:
        yield first
        for chunk in rest:
            if privacy == PrivacyTier.LOCAL_ONLY and not chunk.is_local:
                raise ModelError(f"{driver_name}: non-local chunk blocked for local_only")
            yield chunk
