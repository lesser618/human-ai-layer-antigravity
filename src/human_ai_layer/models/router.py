"""Southbound ModelRouter with privacy enforcement and ordered fallback."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from ..config import AppConfig
from ..protocol import ModelRequest, ModelResponse, ModelStreamChunk, PrivacyTier
from .base import ModelDriver, ModelError
from .gemini import GeminiDriver
from .ollama import OllamaDriver
from .openai_compat import OpenAICompatDriver


class ModelRouter:
    """Selects and invokes the best eligible ModelDriver for a ModelRequest."""

    def __init__(
        self,
        drivers: list[ModelDriver],
        order: tuple[str, ...] = ("ollama", "gemini", "openai_compat"),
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
            OpenAICompatDriver(
                base_url=cfg.openai_compat_base_url,
                api_key=cfg.openai_compat_api_key,
                model=cfg.openai_compat_model,
            ),
        ]
        return cls(drivers=drivers, order=cfg.model_order)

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
                return driver.generate(request)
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
                stream_it = iter(driver.generate_stream(request))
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
