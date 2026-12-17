"""Abstract ModelDriver contract for universal model interoperability."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from typing import Any

from ..protocol import ModelRequest, ModelResponse, ModelStreamChunk


class ModelError(RuntimeError):
    """Raised when a Southbound model driver cannot fulfill a request."""


@dataclass(frozen=True)
class ModelCapabilities:
    name: str
    default_model: str
    is_local: bool
    supports_streaming: bool = False
    supports_vision: bool = False
    supports_tools: bool = False
    endpoint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ModelDriver(ABC):
    """Uniform interface implemented by every model backend (Ollama, Gemini, etc.)."""

    @abstractmethod
    def capabilities(self) -> ModelCapabilities:
        """Static metadata describing driver capabilities and locality."""

    @abstractmethod
    def is_available(self) -> bool:
        """Fast health/config check indicating whether this driver can accept traffic."""

    @abstractmethod
    def generate(self, request: ModelRequest) -> ModelResponse:
        """Execute a single ModelRequest and return a normalized ModelResponse."""

    def generate_stream(self, request: ModelRequest) -> Iterator[ModelStreamChunk]:
        """Yield incremental ModelStreamChunk items (defaults to single-shot fallback)."""
        resp = self.generate(request)
        yield ModelStreamChunk(
            delta=resp.text,
            driver=resp.driver,
            model=resp.model,
            is_local=resp.is_local,
            done=True,
            confidence=resp.confidence,
            latency_ms=resp.latency_ms,
            usage=dict(resp.usage),
        )
