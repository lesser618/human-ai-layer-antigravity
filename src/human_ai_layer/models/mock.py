"""Deterministic offline model driver for tests and zero-network smoke runs."""

from __future__ import annotations

from ..protocol import ModelRequest, ModelResponse
from .base import ModelCapabilities, ModelDriver


class MockModelDriver(ModelDriver):
    def __init__(self, reply_text: str = "Mock response ready.", confidence: float = 0.78) -> None:
        self.reply_text = reply_text
        self.confidence = confidence
        self.last_request: ModelRequest | None = None

    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(
            name="mock",
            default_model="deterministic-v1",
            is_local=True,
            endpoint="in-process",
        )

    def is_available(self) -> bool:
        return True

    def generate(self, request: ModelRequest) -> ModelResponse:
        self.last_request = request
        return ModelResponse(
            text=self.reply_text,
            driver="mock",
            model="deterministic-v1",
            latency_ms=0.5,
            is_local=True,
            confidence=self.confidence,
            usage={"input_tokens": len(request.prompt.split()), "output_tokens": len(self.reply_text.split())},
        )
