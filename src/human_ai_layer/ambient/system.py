"""Cross-platform host telemetry adapter (OS, architecture, Python runtime)."""

from __future__ import annotations

import platform
import time

from ..protocol import AmbientEvent, PrivacyTier
from .base import AmbientAdapter


class SystemTelemetryAdapter(AmbientAdapter):
    """Emits low-frequency host baseline context (useful for multi-device daemons)."""

    def __init__(self, interval_s: float = 60.0) -> None:
        self._interval_s = max(5.0, interval_s)
        self._last_emit = 0.0

    @property
    def name(self) -> str:
        return "system"

    def poll(self) -> list[AmbientEvent]:
        now = time.time()
        if self._last_emit and (now - self._last_emit) < self._interval_s:
            return []
        self._last_emit = now
        sys_name = platform.system()
        arch = platform.machine()
        node = platform.node() or "host"
        return [
            AmbientEvent(
                source=self.name,
                kind="host",
                summary=f"{sys_name} {arch} ({node})",
                payload={
                    "os": sys_name,
                    "release": platform.release(),
                    "arch": arch,
                    "node": node,
                    "python": platform.python_version(),
                },
                privacy=PrivacyTier.CLOUD_REDACTED,
                timestamp=now,
            )
        ]
