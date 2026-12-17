"""Volatile-RAM Push-to-Talk & VAD audio Northbound adapter (100% stdlib).

Security & privacy invariants (Issue #3 / FW-T3):
  - Volatile RAM audio frames only (bytearray + ctypes buffer zeroed in-place in finally:).
  - Zero raw audio bytes persisted to disk, SQLite, logs, or AmbientEvent payloads.
  - All emitted audio/PTT AmbientEvents use PrivacyTier.LOCAL_ONLY.
  - Python 3.11+ stdlib only (no audioop; uses array.array('h') + math + winmm.dll ctypes).
"""

from __future__ import annotations

import array
import contextlib
import ctypes
from dataclasses import asdict, dataclass
import math
import platform
import sys
import threading
import time
from typing import Any, Callable

from ..privacy import redact_text
from ..protocol import AmbientEvent, PrivacyTier
from .base import AmbientAdapter

PcmSource = Callable[[int, int], bytes | bytearray]
LocalTranscriber = Callable[[bytes | bytearray, int], str]

_WINMM_LOCK = threading.Lock()
_WINMM_API: Any | None = None


@dataclass(frozen=True)
class VadMetrics:
    """Voice-activity detection telemetry computed over volatile PCM16 frames."""

    rms: float
    peak: float
    speech_ratio: float
    voice_active: bool
    sample_count: int
    duration_ms: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def analyze_pcm16_vad(
    pcm_bytes: bytes | bytearray,
    sample_rate_hz: int = 16_000,
    *,
    energy_threshold: float = 0.02,
    min_speech_ratio: float = 0.20,
) -> VadMetrics:
    """Compute normalized RMS, peak, and speech-frame ratio without audioop."""
    even_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if even_len <= 0 or sample_rate_hz <= 0:
        return VadMetrics(0.0, 0.0, 0.0, False, 0, 0.0)

    samples = array.array("h")
    samples.frombytes(memoryview(pcm_bytes)[:even_len])
    if sys.byteorder != "little":
        samples.byteswap()

    total = len(samples)
    if total == 0:
        return VadMetrics(0.0, 0.0, 0.0, False, 0, 0.0)

    frame_samples = max(1, int(sample_rate_hz * 0.02))
    sum_sq = 0.0
    peak_abs = 0
    active_frames = 0
    frame_count = 0

    for offset in range(0, total, frame_samples):
        chunk = samples[offset : offset + frame_samples]
        f_sq = 0.0
        for val in chunk:
            abs_val = abs(val)
            if abs_val > peak_abs:
                peak_abs = abs_val
            norm = val / 32768.0
            f_sq += norm * norm
        sum_sq += f_sq
        frame_rms = math.sqrt(f_sq / len(chunk))
        if frame_rms >= energy_threshold:
            active_frames += 1
        frame_count += 1

    rms = round(math.sqrt(sum_sq / total), 4)
    peak = round(peak_abs / 32768.0, 4)
    speech_ratio = round(active_frames / max(1, frame_count), 4)
    duration_ms = round((total / sample_rate_hz) * 1000.0, 1)
    voice_active = rms >= energy_threshold and speech_ratio >= min_speech_ratio
    return VadMetrics(
        rms=rms,
        peak=peak,
        speech_ratio=speech_ratio,
        voice_active=voice_active,
        sample_count=total,
        duration_ms=duration_ms,
    )


def _zero_bytearray(buf: bytearray) -> int:
    """Overwrite a bytearray in-place with 0x00 and clear it."""
    size = len(buf)
    if size > 0:
        buf[:] = b"\x00" * size
        buf.clear()
    return size


class VolatileAudioBuffer:
    """Thread-safe bounded RAM-only PCM16 ring buffer with explicit zeroization."""

    def __init__(self, sample_rate_hz: int = 16_000, max_seconds: float = 15.0) -> None:
        self.sample_rate_hz = max(8_000, int(sample_rate_hz))
        self.max_bytes = max(320, int(self.sample_rate_hz * 2 * max(0.5, float(max_seconds))))
        self._lock = threading.Lock()
        self._buf = bytearray()

    @property
    def byte_length(self) -> int:
        with self._lock:
            return len(self._buf)

    def append(self, pcm_bytes: bytes | bytearray) -> int:
        if not pcm_bytes:
            return 0
        with self._lock:
            self._buf.extend(pcm_bytes)
            overflow = len(self._buf) - self.max_bytes
            if overflow > 0:
                self._buf[:overflow] = b"\x00" * overflow
                del self._buf[:overflow]
            return len(self._buf)

    def snapshot_and_wipe(self) -> tuple[bytearray, int]:
        with self._lock:
            copy = bytearray(self._buf)
            wiped = _zero_bytearray(self._buf)
            return copy, wiped

    def wipe(self) -> int:
        with self._lock:
            return _zero_bytearray(self._buf)


class _WaveFormatEx(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("wFormatTag", ctypes.c_uint16),
        ("nChannels", ctypes.c_uint16),
        ("nSamplesPerSec", ctypes.c_uint32),
        ("nAvgBytesPerSec", ctypes.c_uint32),
        ("nBlockAlign", ctypes.c_uint16),
        ("wBitsPerSample", ctypes.c_uint16),
        ("cbSize", ctypes.c_uint16),
    ]


class _WaveHdr(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", ctypes.c_uint32),
        ("dwBytesRecorded", ctypes.c_uint32),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", ctypes.c_uint32),
        ("dwLoops", ctypes.c_uint32),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


def _get_winmm() -> Any:
    global _WINMM_API
    if _WINMM_API is not None:
        return _WINMM_API
    with _WINMM_LOCK:
        if _WINMM_API is None:
            winmm = ctypes.WinDLL("winmm", use_last_error=True)  # type: ignore[attr-defined]
            winmm.waveInGetNumDevs.argtypes = []
            winmm.waveInGetNumDevs.restype = ctypes.c_uint
            winmm.waveInOpen.argtypes = [
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.c_uint,
                ctypes.POINTER(_WaveFormatEx),
                ctypes.c_size_t,
                ctypes.c_size_t,
                ctypes.c_uint32,
            ]
            winmm.waveInOpen.restype = ctypes.c_uint
            winmm.waveInPrepareHeader.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(_WaveHdr),
                ctypes.c_uint,
            ]
            winmm.waveInPrepareHeader.restype = ctypes.c_uint
            winmm.waveInAddBuffer.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(_WaveHdr),
                ctypes.c_uint,
            ]
            winmm.waveInAddBuffer.restype = ctypes.c_uint
            winmm.waveInStart.argtypes = [ctypes.c_void_p]
            winmm.waveInStart.restype = ctypes.c_uint
            winmm.waveInStop.argtypes = [ctypes.c_void_p]
            winmm.waveInStop.restype = ctypes.c_uint
            winmm.waveInReset.argtypes = [ctypes.c_void_p]
            winmm.waveInReset.restype = ctypes.c_uint
            winmm.waveInUnprepareHeader.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(_WaveHdr),
                ctypes.c_uint,
            ]
            winmm.waveInUnprepareHeader.restype = ctypes.c_uint
            winmm.waveInClose.argtypes = [ctypes.c_void_p]
            winmm.waveInClose.restype = ctypes.c_uint
            _WINMM_API = winmm
        return _WINMM_API


def _has_winmm_input_device() -> bool:
    if platform.system().lower() != "windows":
        return False
    with contextlib.suppress(OSError, AttributeError):
        return int(_get_winmm().waveInGetNumDevs()) > 0
    return False


def capture_winmm_pcm16(duration_ms: int = 200, sample_rate_hz: int = 16_000) -> bytes:
    """Capture a short PCM16 mono frame into volatile RAM via winmm.dll."""
    if not _has_winmm_input_device():
        return b""
    winmm = _get_winmm()
    byte_count = max(320, int(sample_rate_hz * 2 * max(20, duration_ms) / 1000))
    wfx = _WaveFormatEx(1, 1, sample_rate_hz, sample_rate_hz * 2, 2, 16, 0)
    h_wave = ctypes.c_void_p()
    if winmm.waveInOpen(ctypes.byref(h_wave), 0xFFFFFFFF, ctypes.byref(wfx), 0, 0, 0) != 0:
        return b""

    raw_buf = ctypes.create_string_buffer(byte_count)
    hdr = _WaveHdr()
    hdr.lpData = ctypes.addressof(raw_buf)
    hdr.dwBufferLength = byte_count
    prepared = False
    try:
        if winmm.waveInPrepareHeader(h_wave, ctypes.byref(hdr), ctypes.sizeof(hdr)) != 0:
            return b""
        prepared = True
        if winmm.waveInAddBuffer(h_wave, ctypes.byref(hdr), ctypes.sizeof(hdr)) != 0:
            return b""
        if winmm.waveInStart(h_wave) != 0:
            return b""
        deadline = time.monotonic() + (max(20, duration_ms) / 1000.0) + 0.5
        while (hdr.dwFlags & 0x00000001) == 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        winmm.waveInStop(h_wave)
        recorded = int(hdr.dwBytesRecorded)
        return bytes(raw_buf.raw[:recorded]) if recorded > 0 else b""
    finally:
        with contextlib.suppress(OSError, AttributeError):
            winmm.waveInReset(h_wave)
            if prepared:
                winmm.waveInUnprepareHeader(h_wave, ctypes.byref(hdr), ctypes.sizeof(hdr))
            winmm.waveInClose(h_wave)
        ctypes.memset(ctypes.addressof(raw_buf), 0, byte_count)


class PushToTalkAudioAdapter(AmbientAdapter):
    """Volatile-RAM Push-to-Talk & VAD Northbound audio adapter."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        ambient_vad_poll: bool = False,
        sample_rate_hz: int = 16_000,
        frame_ms: int = 200,
        max_buffer_seconds: float = 15.0,
        energy_threshold: float = 0.02,
        pcm_source: PcmSource | None = None,
        transcriber: LocalTranscriber | None = None,
        os_name: str | None = None,
    ) -> None:
        self.enabled = enabled
        self.ambient_vad_poll = ambient_vad_poll
        self.sample_rate_hz = max(8_000, int(sample_rate_hz))
        self.frame_ms = max(20, int(frame_ms))
        self.energy_threshold = float(energy_threshold)
        self._pcm_source = pcm_source if pcm_source is not None else capture_winmm_pcm16
        self._transcriber = transcriber
        self._os_name = os_name
        self._buffer = VolatileAudioBuffer(self.sample_rate_hz, max_buffer_seconds)
        self._ptt_active = False
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return "audio_ptt"

    @property
    def is_ptt_active(self) -> bool:
        with self._lock:
            return self._ptt_active

    @property
    def buffer_bytes(self) -> int:
        return self._buffer.byte_length

    def is_supported(self) -> bool:
        if not self.enabled:
            return False
        if self._pcm_source is not capture_winmm_pcm16:
            return True
        name = self._os_name if self._os_name is not None else platform.system()
        return name.strip().lower() == "windows" and _has_winmm_input_device()

    def status_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "supported": self.is_supported(),
            "ptt_active": self.is_ptt_active,
            "buffer_bytes": self.buffer_bytes,
            "sample_rate_hz": self.sample_rate_hz,
            "ambient_vad_poll": self.ambient_vad_poll,
        }

    def start_ptt(self) -> dict[str, Any]:
        with self._lock:
            self._ptt_active = True
        self._buffer.wipe()
        return self.status_dict()

    def push_pcm_frame(self, pcm_bytes: bytes | bytearray) -> int:
        return self._buffer.append(pcm_bytes)

    def stop_ptt(self, *, transcript_hint: str = "") -> AmbientEvent:
        with self._lock:
            self._ptt_active = False
        pcm_copy, wiped_ram = self._buffer.snapshot_and_wipe()
        try:
            vad = analyze_pcm16_vad(
                pcm_copy,
                self.sample_rate_hz,
                energy_threshold=self.energy_threshold,
            )
            transcript = transcript_hint.strip()
            if not transcript and self._transcriber is not None and len(pcm_copy) > 0:
                transcript = str(self._transcriber(pcm_copy, self.sample_rate_hz)).strip()
            redacted = redact_text(transcript, max_chars=240) if transcript else ""
            summary = (
                f"ptt: {redacted}"
                if redacted
                else f"ptt captured {vad.duration_ms:.0f}ms (voice_active={vad.voice_active})"
            )
            return AmbientEvent(
                source=self.name,
                kind="push_to_talk",
                summary=summary,
                payload={
                    "voice_active": vad.voice_active,
                    "rms": vad.rms,
                    "peak": vad.peak,
                    "speech_ratio": vad.speech_ratio,
                    "duration_ms": vad.duration_ms,
                    "wiped_ram_bytes": wiped_ram + len(pcm_copy),
                    "transcript": redacted,
                },
                privacy=PrivacyTier.LOCAL_ONLY,
            )
        finally:
            _zero_bytearray(pcm_copy)

    def poll(self) -> list[AmbientEvent]:
        if not self.is_supported():
            return []
        if not self.is_ptt_active and not self.ambient_vad_poll:
            return []
        with contextlib.suppress(OSError, RuntimeError):
            frame = self._pcm_source(self.frame_ms, self.sample_rate_hz)
            if frame:
                self._buffer.append(frame)
                if not self.is_ptt_active:
                    vad = analyze_pcm16_vad(
                        frame,
                        self.sample_rate_hz,
                        energy_threshold=self.energy_threshold,
                    )
                    self._buffer.wipe()
                    if vad.voice_active:
                        return [
                            AmbientEvent(
                                source=self.name,
                                kind="voice_activity",
                                summary=f"voice activity detected (rms={vad.rms:.3f})",
                                payload=vad.to_dict(),
                                privacy=PrivacyTier.LOCAL_ONLY,
                            )
                        ]
        return []
