"""AmbientHub orchestrating all Northbound adapters and pushing into CognitiveKernel."""

from __future__ import annotations

from ..config import AppConfig
from ..protocol import AmbientEvent
from .base import AmbientAdapter
from .filesystem import FilesystemWatchAdapter
from .system import SystemTelemetryAdapter
from .win_arm64 import WindowsArm64Adapter


class AmbientHub:
    """Polls registered AmbientAdapters and returns normalized events."""

    def __init__(self, adapters: list[AmbientAdapter]) -> None:
        self.adapters = adapters

    @classmethod
    def from_config(cls, cfg: AppConfig) -> AmbientHub:
        adapters: list[AmbientAdapter] = [
            SystemTelemetryAdapter(),
            WindowsArm64Adapter(
                enable_window=cfg.enable_window,
                enable_clipboard=cfg.enable_clipboard,
                enable_power=cfg.enable_power,
            ),
            FilesystemWatchAdapter(watch_dirs=cfg.watch_dirs),
        ]
        return cls(adapters=adapters)

    def describe(self) -> list[dict[str, object]]:
        return [
            {"name": adapter.name, "supported": adapter.is_supported()}
            for adapter in self.adapters
        ]

    def poll_all(self) -> list[AmbientEvent]:
        events: list[AmbientEvent] = []
        for adapter in self.adapters:
            if not adapter.is_supported():
                continue
            try:
                events.extend(adapter.poll())
            except Exception:
                continue
        return events
