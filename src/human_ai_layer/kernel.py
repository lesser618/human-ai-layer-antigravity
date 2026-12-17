"""Core Human-AI abstraction kernel: CommonGround, IntentCodec, AttentionScheduler, AgencyGate."""

from __future__ import annotations

import threading
import time
from typing import Any

from .models.router import ModelRouter
from .privacy import VolatileRingBuffer, sanitize_event
from .protocol import (
    AgencyLevel,
    AmbientEvent,
    CognitiveDelta,
    CommonGroundSnapshot,
    DeliveryChannel,
    IntentSignal,
    ModelRequest,
    ModelResponse,
    PrivacyTier,
)
from .store import CommonGroundStore

_AGENCY_ORDER: tuple[AgencyLevel, ...] = (
    AgencyLevel.INFORM,
    AgencyLevel.PROPOSE,
    AgencyLevel.ACT_WITH_ROLLBACK,
    AgencyLevel.AUTONOMOUS,
)


def _clamp_agency(desired: AgencyLevel, ceiling: AgencyLevel) -> AgencyLevel:
    return (
        desired
        if _AGENCY_ORDER.index(desired) <= _AGENCY_ORDER.index(ceiling)
        else ceiling
    )


class AttentionScheduler:
    """Decides when and how to surface AI output based on human cognitive load & urgency."""

    def select_channel(
        self, urgency: float, cognitive_load: float, idle_ms: int
    ) -> tuple[DeliveryChannel, str]:
        if urgency >= 0.85:
            return DeliveryChannel.INTERRUPT, "high urgency bypasses load gating"
        if cognitive_load >= 0.80 and idle_ms < 15_000 and urgency < 0.70:
            return DeliveryChannel.QUEUE, "active high load; deferred to queue"
        if urgency >= 0.45:
            return DeliveryChannel.INLINE, "balanced urgency and cognitive headroom"
        if urgency >= 0.20:
            return DeliveryChannel.AMBIENT, "low urgency routed to ambient surface"
        return DeliveryChannel.SILENT, "below interruption threshold"


class IntentCodec:
    """Translates bidirectionally between sparse human intent and verbose model output."""

    SYSTEM_PREAMBLE = (
        "You are operating behind a Human-AI abstraction layer. "
        "Be concise, calibrated, and directly actionable. "
        "Use the provided ambient CommonGround only where relevant."
    )

    def encode(self, signal: IntentSignal, snapshot: CommonGroundSnapshot) -> ModelRequest:
        context_block = snapshot.to_context_block(max_events=8)
        expanded = (
            f"### Ambient CommonGround\n{context_block}\n\n"
            f"### Human Intent ({signal.surface})\n{signal.prompt.strip()}"
        )
        return ModelRequest(
            prompt=expanded,
            system=self.SYSTEM_PREAMBLE,
            privacy=signal.privacy,
            preferred_driver=signal.preferred_model,
            metadata={"surface": signal.surface, "urgency": signal.urgency},
        )

    def decode_summary(self, text: str, max_chars: int = 240) -> str:
        """Compress verbose model output to its minimum viable cognitive delta."""
        cleaned = " ".join(text.strip().split())
        if len(cleaned) <= max_chars:
            return cleaned
        # Prefer first complete sentence boundary inside the budget
        cutoff = cleaned[:max_chars]
        for sep in (". ", "! ", "? "):
            idx = cutoff.rfind(sep)
            if idx >= 40:
                return cutoff[: idx + 1]
        return cutoff.rstrip() + "..."


class AgencyGate:
    """Enforces clean, domain-agnostic delegation ceilings."""

    def resolve(
        self, response: ModelResponse, signal: IntentSignal
    ) -> AgencyLevel:
        if response.confidence >= 0.85 and signal.urgency >= 0.7:
            desired = AgencyLevel.ACT_WITH_ROLLBACK
        elif response.confidence >= 0.55:
            desired = AgencyLevel.PROPOSE
        else:
            desired = AgencyLevel.INFORM
        return _clamp_agency(desired, signal.agency_ceiling)


class CognitiveKernel:
    """Orchestrates ambient CommonGround, privacy gating, routing, and attention scheduling."""

    def __init__(
        self,
        router: ModelRouter,
        store: CommonGroundStore | None = None,
        ring_size: int = 128,
    ) -> None:
        self.router = router
        self.store = store
        self.ring = VolatileRingBuffer(maxlen=ring_size)
        self.scheduler = AttentionScheduler()
        self.codec = IntentCodec()
        self.agency_gate = AgencyGate()
        self._lock = threading.Lock()
        self._active_window = ""
        self._active_pid: int | None = None
        self._idle_ms = 0
        self._power_source = "unknown"
        self._battery_pct: int | None = None
        self._recent_files: list[str] = []
        self._clipboard_hash = ""
        self._clipboard_preview = ""
        self._updated_at = time.time()

    def ingest(self, raw_event: AmbientEvent) -> AmbientEvent | None:
        """Sanitize and merge an ambient event into CommonGround."""
        event = sanitize_event(raw_event)
        if event is None:
            return None

        with self._lock:
            self.ring.append(event)
            self._updated_at = event.timestamp
            self._apply_event_locked(event)
            snap = self._snapshot_locked()

        if self.store is not None and event.privacy != PrivacyTier.LOCAL_ONLY:
            self.store.record_event(event)
            self.store.save_snapshot(snap)
        return event

    def _apply_event_locked(self, event: AmbientEvent) -> None:
        payload: dict[str, Any] = event.payload
        if event.kind == "window":
            self._active_window = str(payload.get("title") or event.summary)
            pid = payload.get("pid")
            self._active_pid = int(pid) if isinstance(pid, int) else None
        elif event.kind == "idle":
            ms = payload.get("idle_ms")
            if isinstance(ms, (int, float)):
                self._idle_ms = max(0, int(ms))
        elif event.kind == "power":
            self._power_source = str(payload.get("source", self._power_source))
            pct = payload.get("battery_pct")
            self._battery_pct = int(pct) if isinstance(pct, (int, float)) else None
        elif event.kind == "file_change":
            path = str(payload.get("path") or event.summary)
            if path in self._recent_files:
                self._recent_files.remove(path)
            self._recent_files.insert(0, path)
            self._recent_files = self._recent_files[:12]
        elif event.kind == "clipboard":
            self._clipboard_hash = str(payload.get("sha256", ""))
            self._clipboard_preview = str(payload.get("preview", event.summary))[:160]

    def _estimate_load_locked(self) -> float:
        # Simple domain-agnostic proxy: active input + bursty recent events => higher load
        base = 0.72 if self._idle_ms < 5_000 else (0.45 if self._idle_ms < 30_000 else 0.18)
        now = time.time()
        burst = sum(1 for ev in self.ring.recent(24) if now - ev.timestamp < 20.0)
        return min(1.0, base + min(0.28, burst * 0.03))

    def _snapshot_locked(self) -> CommonGroundSnapshot:
        recent = [ev.to_dict() for ev in self.ring.recent(16)]
        return CommonGroundSnapshot(
            active_window=self._active_window,
            active_pid=self._active_pid,
            idle_ms=self._idle_ms,
            power_source=self._power_source,
            battery_pct=self._battery_pct,
            recent_files=tuple(self._recent_files),
            clipboard_hash=self._clipboard_hash,
            clipboard_preview=self._clipboard_preview,
            cognitive_load=self._estimate_load_locked(),
            recent_events=tuple(recent),
            updated_at=self._updated_at,
        )

    def snapshot(self) -> CommonGroundSnapshot:
        with self._lock:
            return self._snapshot_locked()

    def handle_intent(self, signal: IntentSignal) -> CognitiveDelta:
        snap = self.snapshot()
        request = self.codec.encode(signal, snap)
        response = self.router.generate(request)
        channel, rationale = self.scheduler.select_channel(
            urgency=signal.urgency,
            cognitive_load=snap.cognitive_load,
            idle_ms=snap.idle_ms,
        )
        agency = self.agency_gate.resolve(response, signal)
        summary = self.codec.decode_summary(response.text)
        return CognitiveDelta(
            summary=summary,
            full_text=response.text,
            channel=channel,
            agency_level=agency,
            confidence=response.confidence,
            driver=response.driver,
            model=response.model,
            latency_ms=response.latency_ms,
            is_local=response.is_local,
            privacy=signal.privacy,
            rationale=rationale,
        )
