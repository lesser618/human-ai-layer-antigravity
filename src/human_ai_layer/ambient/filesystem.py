"""Lightweight polling filesystem watcher for configured workspace directories."""

from __future__ import annotations

from pathlib import Path
import time

from ..protocol import AmbientEvent, PrivacyTier
from .base import AmbientAdapter

_IGNORED_PARTS = {".git", ".venv", "__pycache__", "node_modules", ".hal_data"}


class FilesystemWatchAdapter(AmbientAdapter):
    """Detects modified files across configured folders without extra dependencies."""

    def __init__(self, watch_dirs: tuple[Path, ...], max_files: int = 500) -> None:
        self._watch_dirs = tuple(d for d in watch_dirs if d.exists())
        self._max_files = max_files
        self._mtimes: dict[str, float] = {}
        self._initialized = False

    @property
    def name(self) -> str:
        return "filesystem"

    def is_supported(self) -> bool:
        return bool(self._watch_dirs)

    def poll(self) -> list[AmbientEvent]:
        if not self._watch_dirs:
            return []
        events: list[AmbientEvent] = []
        now = time.time()
        scanned = 0
        for root in self._watch_dirs:
            for path in root.rglob("*"):
                if scanned >= self._max_files:
                    break
                if any(part in _IGNORED_PARTS for part in path.parts):
                    continue
                if not path.is_file():
                    continue
                scanned += 1
                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                key = str(path)
                prev = self._mtimes.get(key)
                self._mtimes[key] = mtime
                if self._initialized and (prev is None or mtime > prev + 0.001):
                    events.append(
                        AmbientEvent(
                            source=self.name,
                            kind="file_change",
                            summary=path.name,
                            payload={"path": key, "mtime": mtime},
                            privacy=PrivacyTier.CLOUD_REDACTED,
                            timestamp=now,
                        )
                    )
        self._initialized = True
        return events[:16]
