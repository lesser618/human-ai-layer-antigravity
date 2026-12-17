"""Deterministic offline model driver for tests and zero-network smoke runs."""

from __future__ import annotations

from collections.abc import Iterator
import re

from ..protocol import ModelRequest, ModelResponse, ModelStreamChunk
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
            supports_streaming=True,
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

    def generate_stream(self, request: ModelRequest) -> Iterator[ModelStreamChunk]:
        self.last_request = request
        tokens = re.findall(r"\S+\s*", self.reply_text)
        if not tokens and self.reply_text:
            tokens = [self.reply_text]
        for tok in tokens:
            yield ModelStreamChunk(
                delta=tok,
                driver="mock",
                model="deterministic-v1",
                is_local=True,
                done=False,
                confidence=self.confidence,
            )
        yield ModelStreamChunk(
            delta="",
            driver="mock",
            model="deterministic-v1",
            is_local=True,
            done=True,
            confidence=self.confidence,
            latency_ms=0.5,
            usage={
                "input_tokens": len(request.prompt.split()),
                "output_tokens": len(self.reply_text.split()),
            },
        )
