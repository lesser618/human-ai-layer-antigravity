"""Core Human-AI abstraction kernel: CommonGround, IntentCodec, AttentionScheduler, AgencyGate."""

from __future__ import annotations

from collections.abc import Callable, Iterator
import logging
import threading
import time
from typing import Any

from .models.base import ModelError
from .models.router import ModelRouter
from .privacy import VolatileRingBuffer, redact_text, sanitize_event
from .protocol import (
    AgencyLevel,
    AmbientEvent,
    CognitiveDelta,
    CommonGroundSnapshot,
    DeliveryChannel,
    IntentSignal,
    ModelRequest,
    ModelResponse,
    ModelStreamChunk,
    PrivacyTier,
)
from .store import CommonGroundStore

_LOG = logging.getLogger(__name__)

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
            metadata={
                **signal.metadata,
                "surface": signal.surface,
                "urgency": signal.urgency,
                "raw_prompt": signal.prompt.strip(),
            },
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
        self._rolling_summary = ""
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
            rolling_summary=self._rolling_summary,
        )

    def snapshot(self) -> CommonGroundSnapshot:
        with self._lock:
            return self._snapshot_locked()

    def recent_ring_events(self, limit: int = 24) -> list[AmbientEvent]:
        """Return a thread-safe snapshot of recent volatile ring events."""
        with self._lock:
            return self.ring.recent(limit)

    def update_rolling_summary(self, summary: str) -> CommonGroundSnapshot:
        """Persist a redacted, length-bounded local rolling summary into CommonGround."""
        cleaned = self.codec.decode_summary(redact_text(summary, max_chars=320), max_chars=240)
        with self._lock:
            self._rolling_summary = cleaned
            self._updated_at = time.time()
            snap = self._snapshot_locked()
        if self.store is not None:
            self.store.save_snapshot(snap)
        return snap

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

    def stream_intent(
        self,
        signal: IntentSignal,
        on_complete: Callable[[CognitiveDelta], dict[str, Any] | None] | None = None,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        """Eagerly validate & stream an IntentSignal as (event_name, payload) pairs."""
        snap = self.snapshot()
        request = self.codec.encode(signal, snap)
        channel, rationale = self.scheduler.select_channel(
            urgency=signal.urgency,
            cognitive_load=snap.cognitive_load,
            idle_ms=snap.idle_ms,
        )
        chunk_iter = self.router.generate_stream(request)
        return self._iter_intent_events(
            signal=signal,
            channel=channel,
            rationale=rationale,
            chunk_iter=chunk_iter,
            on_complete=on_complete,
        )

    def _iter_intent_events(
        self,
        *,
        signal: IntentSignal,
        channel: DeliveryChannel,
        rationale: str,
        chunk_iter: Iterator[ModelStreamChunk],
        on_complete: Callable[[CognitiveDelta], dict[str, Any] | None] | None,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        t0 = time.perf_counter()
        yield (
            "meta",
            {
                "channel": channel.value,
                "privacy": signal.privacy.value,
                "rationale": rationale,
            },
        )
        parts: list[str] = []
        last_chunk: ModelStreamChunk | None = None
        for chunk in chunk_iter:
            last_chunk = chunk
            if chunk.delta:
                parts.append(chunk.delta)
                yield (
                    "token",
                    {
                        "delta": chunk.delta,
                        "driver": chunk.driver,
                        "model": chunk.model,
                        "is_local": chunk.is_local,
                    },
                )
        full_text = "".join(parts).strip()
        latency_ms = (
            last_chunk.latency_ms
            if last_chunk and last_chunk.latency_ms > 0.0
            else (time.perf_counter() - t0) * 1000.0
        )
        synth = ModelResponse(
            text=full_text,
            driver=last_chunk.driver if last_chunk else "unknown",
            model=last_chunk.model if last_chunk else "unknown",
            latency_ms=latency_ms,
            is_local=last_chunk.is_local if last_chunk else (signal.privacy == PrivacyTier.LOCAL_ONLY),
            confidence=last_chunk.confidence if last_chunk else 0.7,
            usage=dict(last_chunk.usage) if last_chunk else {},
        )
        delta = CognitiveDelta(
            summary=self.codec.decode_summary(full_text),
            full_text=full_text,
            channel=channel,
            agency_level=self.agency_gate.resolve(synth, signal),
            confidence=synth.confidence,
            driver=synth.driver,
            model=synth.model,
            latency_ms=synth.latency_ms,
            is_local=synth.is_local,
            privacy=signal.privacy,
            rationale=rationale,
        )
        payload = delta.to_dict()
        if on_complete is not None:
            extra = on_complete(delta)
            if extra:
                payload.update(extra)
        yield ("delta", payload)


class CommonGroundCompactor:
    """Background local-only worker condensing VolatileRingBuffer events into rolling_summary."""

    SYSTEM_PROMPT = (
        "Condense recent ambient events into a concise, factual CommonGround "
        "rolling summary (at most 2 short sentences). Capture active workspace focus "
        "and recent activity; omit noise and raw secrets."
    )

    def __init__(
        self,
        kernel: CognitiveKernel,
        router: ModelRouter | None = None,
        *,
        interval_s: float = 15.0,
        max_events: int = 24,
        max_tokens: int = 160,
        timeout_s: float = 15.0,
        preferred_driver: str = "ollama",
    ) -> None:
        self.kernel = kernel
        self.router = router if router is not None else kernel.router
        self.interval_s = max(0.01, float(interval_s))
        self.max_events = max(1, int(max_events))
        self.max_tokens = max(32, int(max_tokens))
        self.timeout_s = max(0.5, float(timeout_s))
        self.preferred_driver = preferred_driver
        self.compaction_count = 0
        self.last_error = ""
        self._last_signature: tuple[str, str, int] | None = None
        self._compact_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _build_prompt(self, events: list[AmbientEvent], previous_summary: str) -> str:
        lines: list[str] = []
        if previous_summary:
            lines.append(f"Previous summary: {redact_text(previous_summary, max_chars=240)}")
        lines.append("Recent ambient events:")
        for ev in events:
            cleaned = redact_text(ev.summary, max_chars=160)
            lines.append(f"- [{ev.source}/{ev.kind}] {cleaned}")
        return "\n".join(lines)

    def _generate_local_only(self, request: ModelRequest) -> ModelResponse:
        if request.privacy != PrivacyTier.LOCAL_ONLY:
            raise ModelError("CommonGroundCompactor requires PrivacyTier.LOCAL_ONLY")
        response = self.router.generate(request)
        if not response.is_local:
            raise ModelError(
                f"CommonGroundCompactor rejected non-local driver {response.driver!r}"
            )
        return response

    def compact_once(self, *, force: bool = False) -> str | None:
        """Condense recent volatile ring events via a local driver; never hits cloud."""
        with self._compact_lock:
            events = self.kernel.recent_ring_events(self.max_events)
            if not events:
                return None
            signature = (events[0].event_id, events[-1].event_id, len(events))
            current_snap = self.kernel.snapshot()
            if not force and signature == self._last_signature and current_snap.rolling_summary:
                return current_snap.rolling_summary

            request = ModelRequest(
                prompt=self._build_prompt(events, current_snap.rolling_summary),
                system=self.SYSTEM_PROMPT,
                privacy=PrivacyTier.LOCAL_ONLY,
                preferred_driver=self.preferred_driver,
                max_tokens=self.max_tokens,
                temperature=0.1,
                timeout_s=self.timeout_s,
                metadata={"worker": "common_ground_compactor", "event_count": len(events)},
            )
            try:
                response = self._generate_local_only(request)
            except ModelError as exc:
                self.last_error = str(exc)
                _LOG.debug("CommonGroundCompactor skipped compaction: %s", exc)
                return None

            if self._thread is not None and self._stop.is_set():
                return None
            cleaned = response.text.strip()
            if not cleaned:
                return None
            updated = self.kernel.update_rolling_summary(cleaned)
            self._last_signature = signature
            self.compaction_count += 1
            self.last_error = ""
            return updated.rolling_summary

    def _run_loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            try:
                self.compact_once()
            except Exception as exc:
                self.last_error = str(exc)
                _LOG.debug("CommonGroundCompactor loop error: %s", exc)

    def start(self) -> None:
        """Start periodic background compaction thread if not already running."""
        if self.is_running:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="hal-common-ground-compactor",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout_s: float = 2.0) -> None:
        """Signal background compaction thread to stop and wait for clean exit."""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout_s)
        self._thread = None
