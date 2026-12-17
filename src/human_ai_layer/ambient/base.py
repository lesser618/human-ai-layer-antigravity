"""Abstract AmbientAdapter interface for any Northbound sensor or surface."""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..protocol import AmbientEvent


class AmbientAdapter(ABC):
    """Emits normalized AmbientEvent packets when polled."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Unique adapter identifier."""

    def is_supported(self) -> bool:
        return True

    @abstractmethod
    def poll(self) -> list[AmbientEvent]:
        """Collect newly observed ambient signals (must be non-blocking & fast)."""
