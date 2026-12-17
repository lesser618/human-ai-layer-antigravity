"""AmbientHub orchestrating all Northbound adapters and pushing into CognitiveKernel."""

from __future__ import annotations

from ..config import AppConfig
from ..protocol import AmbientEvent
from .audio_ptt import PushToTalkAudioAdapter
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
            PushToTalkAudioAdapter(
                enabled=cfg.enable_audio_ptt,
                ambient_vad_poll=cfg.enable_ambient_vad,
            ),
        ]
        return cls(adapters=adapters)

    def get_adapter(self, name: str) -> AmbientAdapter | None:
        for adapter in self.adapters:
            if adapter.name == name:
                return adapter
        return None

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
