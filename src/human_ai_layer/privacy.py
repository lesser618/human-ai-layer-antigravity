"""Privacy guardrails: secret redaction, sensitive-window exclusion, volatile ring buffer."""

from __future__ import annotations

from collections import deque
import hashlib
import re
from typing import Any

from .protocol import AmbientEvent

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\bsk-[0-9A-Za-z\-_]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bghp_[0-9A-Za-z]{20,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/]+=*"), r"\1[REDACTED_TOKEN]"),
    (re.compile(r"(?i)(password|passwd|secret|api[_-]?key)(\s*[:=]\s*)\S+"), r"\1\2[REDACTED]"),
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "[REDACTED_NUMBER]"),
)

_BLOCKED_TITLE_KEYWORDS: tuple[str, ...] = (
    "1password",
    "bitwarden",
    "keepass",
    "lastpass",
    "inprivate",
    "incognito",
    "private browsing",
    "tor browser",
)


def redact_secrets(text: str) -> str:
    """Strip secret-like tokens without truncating length or collapsing newlines."""
    if not text:
        return ""
    cleaned = text
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def redact_text(text: str, max_chars: int = 400) -> str:
    """Strip secret-like tokens and clamp length before storage or cloud routing."""
    if not text:
        return ""
    cleaned = " ".join(redact_secrets(text).split())
    if len(cleaned) > max_chars:
        return cleaned[: max_chars - 3] + "..."
    return cleaned


def is_blocked_window(title: str) -> bool:
    """Return True if a window title indicates a password manager or private session."""
    lower = title.lower()
    return any(keyword in lower for keyword in _BLOCKED_TITLE_KEYWORDS)


def hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()[:16]


def sanitize_payload(payload: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in payload.items():
        if isinstance(value, str):
            out[key] = redact_text(value, max_chars=280)
        elif isinstance(value, dict):
            out[key] = sanitize_payload(value)
        elif isinstance(value, list):
            out[key] = [
                redact_text(item, max_chars=160) if isinstance(item, str) else item
                for item in value[:20]
            ]
        else:
            out[key] = value
    return out


def sanitize_event(event: AmbientEvent) -> AmbientEvent | None:
    """Sanitize an ambient event or drop it if it comes from a blocked private context."""
    summary_raw = event.summary
    if event.kind == "window" and is_blocked_window(summary_raw):
        return None
    title = str(event.payload.get("title", ""))
    if title and is_blocked_window(title):
        return None
    return AmbientEvent(
        source=event.source,
        kind=event.kind,
        summary=redact_text(summary_raw, max_chars=240),
        payload=sanitize_payload(event.payload),
        privacy=event.privacy,
        timestamp=event.timestamp,
        event_id=event.event_id,
    )


class VolatileRingBuffer:
    """In-memory bounded ring buffer that clears cleanly on shutdown."""

    def __init__(self, maxlen: int = 128) -> None:
        self._items: deque[AmbientEvent] = deque(maxlen=max(1, maxlen))

    def append(self, event: AmbientEvent) -> None:
        self._items.append(event)

    def recent(self, limit: int = 16) -> list[AmbientEvent]:
        if limit <= 0:
            return []
        return list(self._items)[-limit:]

    def clear(self) -> None:
        self._items.clear()
