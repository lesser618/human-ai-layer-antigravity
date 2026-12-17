"""Domain-agnostic data contracts shared across Northbound, Kernel, and Southbound layers."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
import time
from typing import Any
import uuid


class PrivacyTier(str, Enum):
    """Controls where ambient context and prompts are permitted to travel."""

    LOCAL_ONLY = "local_only"
    CLOUD_REDACTED = "cloud_redacted"
    PUBLIC = "public"


class DeliveryChannel(str, Enum):
    """Attention-scheduled output channels independent of any physical surface."""

    SILENT = "silent"
    AMBIENT = "ambient"
    INLINE = "inline"
    QUEUE = "queue"
    INTERRUPT = "interrupt"


class AgencyLevel(str, Enum):
    """Domain-agnostic delegation boundary for AI outputs."""

    INFORM = "inform"
    PROPOSE = "propose"
    ACT_WITH_ROLLBACK = "act_with_rollback"
    AUTONOMOUS = "autonomous"


@dataclass(frozen=True)
class AmbientEvent:
    """Normalized signal emitted by any Northbound surface or sensor adapter."""

    source: str
    kind: str
    summary: str
    payload: dict[str, Any] = field(default_factory=dict)
    privacy: PrivacyTier = PrivacyTier.CLOUD_REDACTED
    timestamp: float = field(default_factory=time.time)
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["privacy"] = self.privacy.value
        return data

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AmbientEvent:
        privacy_raw = raw.get("privacy", PrivacyTier.CLOUD_REDACTED.value)
        try:
            privacy = PrivacyTier(privacy_raw)
        except ValueError:
            privacy = PrivacyTier.LOCAL_ONLY
        return cls(
            source=str(raw.get("source", "external")),
            kind=str(raw.get("kind", "generic")),
            summary=str(raw.get("summary", "")),
            payload=dict(raw.get("payload") or {}),
            privacy=privacy,
            timestamp=float(raw.get("timestamp", time.time())),
            event_id=str(raw.get("event_id") or uuid.uuid4().hex[:12]),
        )


@dataclass(frozen=True)
class IntentSignal:
    """Sparse or explicit human intent entering the abstraction kernel."""

    prompt: str
    surface: str = "cli"
    urgency: float = 0.5
    privacy: PrivacyTier = PrivacyTier.CLOUD_REDACTED
    preferred_model: str | None = None
    max_latency_ms: int | None = None
    agency_ceiling: AgencyLevel = AgencyLevel.PROPOSE
    metadata: dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)


@dataclass(frozen=True)
class CommonGroundSnapshot:
    """Live distilled state shared between the human and any attached AI model."""

    active_window: str = ""
    active_pid: int | None = None
    idle_ms: int = 0
    power_source: str = "unknown"
    battery_pct: int | None = None
    recent_files: tuple[str, ...] = ()
    clipboard_hash: str = ""
    clipboard_preview: str = ""
    cognitive_load: float = 0.5
    recent_events: tuple[dict[str, Any], ...] = ()
    updated_at: float = field(default_factory=time.time)
    rolling_summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_context_block(self, max_events: int = 8) -> str:
        """Compact, model-agnostic context summary for prompt expansion."""
        lines = [
            f"active_window={self.active_window or 'unknown'}",
            f"idle_ms={self.idle_ms}",
            f"power={self.power_source}"
            + (f" ({self.battery_pct}%)" if self.battery_pct is not None else ""),
            f"cognitive_load={self.cognitive_load:.2f}",
        ]
        if self.recent_files:
            lines.append("recent_files=" + ", ".join(self.recent_files[:6]))
        if self.clipboard_preview:
            lines.append(f"clipboard={self.clipboard_preview}")
        if self.rolling_summary:
            lines.append(f"rolling_summary={self.rolling_summary}")
        if self.recent_events:
            lines.append("recent_events:")
            for ev in self.recent_events[-max_events:]:
                lines.append(f"- [{ev.get('source')}/{ev.get('kind')}] {ev.get('summary')}")
        return "\n".join(lines)


@dataclass(frozen=True)
class ModelRequest:
    """Uniform Southbound request routed to any ModelDriver."""

    prompt: str
    system: str = ""
    privacy: PrivacyTier = PrivacyTier.CLOUD_REDACTED
    preferred_driver: str | None = None
    max_tokens: int = 512
    temperature: float = 0.2
    timeout_s: float = 30.0
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ModelResponse:
    """Uniform Southbound response returned by any ModelDriver."""

    text: str
    driver: str
    model: str
    latency_ms: float
    is_local: bool
    confidence: float = 0.7
    usage: dict[str, int] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ModelStreamChunk:
    """Incremental token/delta chunk yielded by a streaming ModelDriver."""

    delta: str
    driver: str
    model: str
    is_local: bool
    done: bool = False
    confidence: float = 0.7
    latency_ms: float = 0.0
    usage: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CognitiveDelta:
    """Compressed, attention-scheduled output delivered back to a human surface."""

    summary: str
    full_text: str
    channel: DeliveryChannel
    agency_level: AgencyLevel
    confidence: float
    driver: str
    model: str
    latency_ms: float
    is_local: bool
    privacy: PrivacyTier
    rationale: str = ""
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["channel"] = self.channel.value
        data["agency_level"] = self.agency_level.value
        data["privacy"] = self.privacy.value
        return data
