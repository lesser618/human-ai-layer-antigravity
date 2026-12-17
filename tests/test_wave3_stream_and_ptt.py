"""TDD tests for Wave 3: Streaming SSE /intent (Issue #4) & Push-to-Talk Audio (Issue #3)."""

from __future__ import annotations

import array
import base64
import contextlib
import io
import json
import math
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from human_ai_layer import cli
from human_ai_layer.ambient.audio_ptt import (
    PushToTalkAudioAdapter,
    VolatileAudioBuffer,
    analyze_pcm16_vad,
)
from human_ai_layer.ambient.hub import AmbientHub
from human_ai_layer.config import AppConfig
from human_ai_layer.daemon import HalDaemon, is_loopback_host
from human_ai_layer.kernel import CognitiveKernel
from human_ai_layer.models.base import ModelCapabilities, ModelDriver, ModelError
from human_ai_layer.models.gemini import GeminiDriver
from human_ai_layer.models.mock import MockModelDriver
from human_ai_layer.models.ollama import OllamaDriver
from human_ai_layer.models.openai_compat import OpenAICompatDriver
from human_ai_layer.models.router import ModelRouter
from human_ai_layer.protocol import ModelRequest, ModelStreamChunk, PrivacyTier
from human_ai_layer.store import CommonGroundStore
from human_ai_layer.surfaces.win_toast import WindowsToastSurface


def _make_pcm16_silence(duration_ms: int = 200, sample_rate_hz: int = 16_000) -> bytes:
    n_samples = int(sample_rate_hz * duration_ms / 1000)
    return array.array("h", [0] * n_samples).tobytes()


def _make_pcm16_sine(
    duration_ms: int = 200, sample_rate_hz: int = 16_000, freq_hz: float = 440.0
) -> bytes:
    n_samples = int(sample_rate_hz * duration_ms / 1000)
    samples = array.array(
        "h",
        [
            int(16_000 * math.sin(2.0 * math.pi * freq_hz * idx / sample_rate_hz))
            for idx in range(n_samples)
        ],
    )
    return samples.tobytes()


def _parse_sse_events(raw_text: str) -> list[tuple[str, dict[str, object]]]:
    events: list[tuple[str, dict[str, object]]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        ev_name = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())
        payload = json.loads("\n".join(data_lines)) if data_lines else {}
        events.append((ev_name, payload))
    return events


class _FakeCloudOnlyDriver(ModelDriver):
    def __init__(self) -> None:
        self.called = False

    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(
            name="cloud_only", default_model="cloud-v1", is_local=False, supports_streaming=True
        )

    def is_available(self) -> bool:
        return True

    def generate(self, request: ModelRequest):
        self.called = True
        raise AssertionError("Cloud driver must not be called")

    def generate_stream(self, request: ModelRequest):
        self.called = True
        raise AssertionError("Cloud stream must not be called")


class _SpoofedLocalStreamDriver(ModelDriver):
    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(
            name="spoofed", default_model="spoof-v1", is_local=True, supports_streaming=True
        )

    def is_available(self) -> bool:
        return True

    def generate(self, request: ModelRequest):
        raise NotImplementedError

    def generate_stream(self, request: ModelRequest):
        yield ModelStreamChunk(
            delta="leaked ",
            driver="spoofed",
            model="spoof-v1",
            is_local=False,
            done=False,
        )


class _FakeLineResponse:
    def __init__(self, lines: list[bytes]) -> None:
        self._lines = lines

    def __iter__(self):
        return iter(self._lines)

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None


class TestWave3StreamingSSE(unittest.TestCase):
    def test_sse_intent_streams_incremental_tokens_and_terminal_cognitive_delta(self) -> None:
        calls: list[list[str]] = []
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                host="127.0.0.1", port=0, poll_seconds=5.0, compact_seconds=0.0, data_dir=Path(tmp)
            )
            mock_driver = MockModelDriver(reply_text="Alpha beta gamma delta.")
            router = ModelRouter(drivers=[mock_driver], order=("mock",))
            surface = WindowsToastSurface(
                runner=lambda argv, _t: calls.append(argv) or (0, ""),
                os_name="Windows",
                enabled=True,
            )
            daemon = HalDaemon(config=cfg, router=router, hub=AmbientHub([]), surface=surface)
            host, port = daemon.start_background()
            try:
                base = f"http://{host}:{port}"
                for route, payload in (
                    ("/intent/stream", {"prompt": "Stream test", "urgency": 0.92}),
                    ("/intent", {"prompt": "Stream test", "urgency": 0.92, "stream": True}),
                ):
                    req = urllib.request.Request(
                        f"{base}{route}",
                        data=json.dumps(payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=5.0) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertTrue(
                            resp.headers.get("Content-Type", "").startswith("text/event-stream")
                        )
                        events = _parse_sse_events(resp.read().decode("utf-8"))

                    self.assertEqual(events[0][0], "meta")
                    self.assertEqual(events[0][1]["channel"], "interrupt")
                    tokens = [p["delta"] for name, p in events if name == "token"]
                    self.assertGreaterEqual(len(tokens), 3)
                    self.assertEqual("".join(tokens).strip(), "Alpha beta gamma delta.")
                    deltas = [p for name, p in events if name == "delta"]
                    self.assertEqual(len(deltas), 1)
                    self.assertEqual(deltas[0]["driver"], "mock")
                    self.assertEqual(deltas[0]["surface_status"], "dispatched")
                    self.assertEqual(events[-1][0], "done")
            finally:
                daemon.stop()

    def test_sse_enforces_local_only_privacy_before_opening_stream(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                host="127.0.0.1", port=0, poll_seconds=5.0, compact_seconds=0.0, data_dir=Path(tmp)
            )
            cloud = _FakeCloudOnlyDriver()
            router = ModelRouter(drivers=[cloud], order=("cloud_only",))
            daemon = HalDaemon(config=cfg, router=router, hub=AmbientHub([]))
            host, port = daemon.start_background()
            try:
                req = urllib.request.Request(
                    f"http://{host}:{port}/intent/stream",
                    data=json.dumps({"prompt": "vault query", "privacy": "local_only"}).encode(
                        "utf-8"
                    ),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=5.0)
                self.assertEqual(ctx.exception.code, 503)
                self.assertFalse(cloud.called)
            finally:
                daemon.stop()

        spoof_router = ModelRouter(drivers=[_SpoofedLocalStreamDriver()], order=("spoofed",))
        with self.assertRaises(ModelError):
            list(
                spoof_router.generate_stream(
                    ModelRequest(prompt="secret", privacy=PrivacyTier.LOCAL_ONLY)
                )
            )

    def test_sse_enforces_loopback_only_guard(self) -> None:
        self.assertTrue(is_loopback_host("127.0.0.1"))
        self.assertTrue(is_loopback_host("localhost"))
        self.assertTrue(is_loopback_host("::1"))
        self.assertFalse(is_loopback_host("0.0.0.0"))
        self.assertFalse(is_loopback_host("192.168.1.20"))
        self.assertFalse(is_loopback_host("example.com"))

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(host="0.0.0.0", port=0, compact_seconds=0.0, data_dir=Path(tmp))
            daemon = HalDaemon(
                config=cfg,
                router=ModelRouter(drivers=[MockModelDriver()], order=("mock",)),
                hub=AmbientHub([]),
            )
            err = daemon._validate_sse_loopback("127.0.0.1")
            self.assertIsNotNone(err)
            assert err is not None
            self.assertEqual(err[0], 403)

    def test_ollama_gemini_and_openai_compat_stream_parsers(self) -> None:
        ollama_lines = [
            b'{"message":{"content":"Hel"},"done":false}\n',
            b'{"message":{"content":"lo"},"done":false}\n',
            b'{"message":{"content":""},"done":true,"prompt_eval_count":4,"eval_count":2}\n',
        ]
        with mock.patch("urllib.request.urlopen", return_value=_FakeLineResponse(ollama_lines)):
            chunks = list(OllamaDriver().generate_stream(ModelRequest(prompt="hi")))
        self.assertEqual("".join(c.delta for c in chunks), "Hello")
        self.assertTrue(chunks[-1].done)
        self.assertEqual(chunks[-1].usage["output_tokens"], 2)

        oai_lines = [
            b'data: {"choices":[{"delta":{"content":"Hi"}}]}\n',
            b'data: {"choices":[{"delta":{"content":" there"}}]}\n',
            b"data: [DONE]\n",
        ]
        with mock.patch("urllib.request.urlopen", return_value=_FakeLineResponse(oai_lines)):
            oai_chunks = list(
                OpenAICompatDriver(base_url="http://127.0.0.1:8000/v1", model="local").generate_stream(
                    ModelRequest(prompt="hi")
                )
            )
        self.assertEqual("".join(c.delta for c in oai_chunks), "Hi there")
        self.assertTrue(oai_chunks[-1].done)

        gem_lines = [
            b'data: {"candidates":[{"content":{"parts":[{"text":"Fast "}]}}]}\n',
            b'data: {"candidates":[{"content":{"parts":[{"text":"delta"}]}}],"usageMetadata":{"promptTokenCount":3,"candidatesTokenCount":2}}\n',
        ]
        with mock.patch("urllib.request.urlopen", return_value=_FakeLineResponse(gem_lines)):
            gem_chunks = list(
                GeminiDriver(api_key="test-key").generate_stream(ModelRequest(prompt="hi"))
            )
        self.assertEqual("".join(c.delta for c in gem_chunks), "Fast delta")
        self.assertTrue(gem_chunks[-1].done)
        self.assertEqual(gem_chunks[-1].usage["output_tokens"], 2)


class TestWave3PushToTalkAudio(unittest.TestCase):
    def test_vad_metrics_and_volatile_audio_buffer_zeroization(self) -> None:
        silence = _make_pcm16_silence(200)
        sine = _make_pcm16_sine(200)

        sil_vad = analyze_pcm16_vad(silence)
        sine_vad = analyze_pcm16_vad(sine)
        self.assertFalse(sil_vad.voice_active)
        self.assertTrue(sine_vad.voice_active)
        self.assertGreater(sine_vad.rms, 0.25)
        self.assertEqual(sine_vad.speech_ratio, 1.0)

        buf = VolatileAudioBuffer(sample_rate_hz=16_000, max_seconds=5.0)
        buf.append(sine)
        self.assertGreater(buf.byte_length, 0)
        raw_ref = buf._buf
        wiped = buf.wipe()
        self.assertGreater(wiped, 0)
        self.assertEqual(buf.byte_length, 0)
        self.assertEqual(len(raw_ref), 0)

    def test_ptt_adapter_local_only_redaction_and_zero_disk_persistence(self) -> None:
        sine = _make_pcm16_sine(200)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cg.db"
            store = CommonGroundStore(db_path)
            kernel = CognitiveKernel(
                router=ModelRouter(drivers=[MockModelDriver()], order=("mock",)),
                store=store,
            )
            adapter = PushToTalkAudioAdapter(
                pcm_source=lambda _ms, _sr: sine,
                transcriber=lambda pcm, _sr: f"Deploy secret sk-1234567890abcdef123456 frames={len(pcm)}",
                os_name="Windows",
            )
            adapter.start_ptt()
            adapter.poll()
            ev = adapter.stop_ptt()

            self.assertEqual(ev.privacy, PrivacyTier.LOCAL_ONLY)
            self.assertEqual(ev.kind, "push_to_talk")
            self.assertTrue(ev.payload["voice_active"])
            self.assertGreater(ev.payload["wiped_ram_bytes"], 0)
            self.assertEqual(adapter.buffer_bytes, 0)
            self.assertIn("[REDACTED_API_KEY]", ev.payload["transcript"])
            self.assertNotIn("sk-1234567890abcdef123456", ev.payload["transcript"])
            for val in ev.to_dict()["payload"].values():
                self.assertNotIsInstance(val, (bytes, bytearray))

            kernel.ingest(ev)
            self.assertTrue(any(e.kind == "push_to_talk" for e in kernel.recent_ring_events()))
            with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
                rows = conn.execute("SELECT COUNT(*) FROM ambient_events").fetchone()[0]
            self.assertEqual(rows, 0)
            audio_files = [
                p for p in Path(tmp).rglob("*") if p.suffix.lower() in {".wav", ".pcm", ".raw"}
            ]
            self.assertEqual(audio_files, [])

    def test_daemon_http_ptt_endpoints_and_cli_stream(self) -> None:
        sine = _make_pcm16_sine(200)
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                host="127.0.0.1", port=0, poll_seconds=5.0, compact_seconds=0.0, data_dir=Path(tmp)
            )
            ptt_adapter = PushToTalkAudioAdapter(pcm_source=lambda _ms, _sr: sine, os_name="Windows")
            hub = AmbientHub([ptt_adapter])
            mock_driver = MockModelDriver(reply_text="Voice reply ready.")
            daemon = HalDaemon(
                config=cfg,
                router=ModelRouter(drivers=[mock_driver], order=("mock",)),
                hub=hub,
                surface=WindowsToastSurface(enabled=False),
            )
            host, port = daemon.start_background()
            try:
                base = f"http://{host}:{port}"
                with urllib.request.urlopen(f"{base}/ptt", timeout=3.0) as resp:
                    status_body = json.loads(resp.read().decode("utf-8"))
                self.assertFalse(status_body["ptt_active"])

                for payload in (
                    {"action": "start"},
                    {"action": "frame", "pcm_base64": base64.b64encode(sine).decode("ascii")},
                ):
                    req = urllib.request.Request(
                        f"{base}/ptt",
                        data=json.dumps(payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=3.0) as resp:
                        self.assertEqual(resp.status, 200)

                stop_req = urllib.request.Request(
                    f"{base}/ptt",
                    data=json.dumps(
                        {"action": "stop", "transcript_hint": "Check status", "submit_intent": True}
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(stop_req, timeout=3.0) as resp:
                    stop_body = json.loads(resp.read().decode("utf-8"))
                self.assertFalse(stop_body["ptt_active"])
                self.assertEqual(stop_body["buffer_bytes"], 0)
                self.assertEqual(stop_body["delta"]["privacy"], "local_only")
                with contextlib.closing(sqlite3.connect(str(cfg.db_path))) as conn:
                    rows = conn.execute("SELECT COUNT(*) FROM ambient_events").fetchone()[0]
                self.assertEqual(rows, 0)
            finally:
                daemon.stop()

        stdout_buf = io.StringIO()
        with (
            mock.patch.object(
                cli.ModelRouter,
                "from_config",
                return_value=ModelRouter(drivers=[MockModelDriver(reply_text="CLI stream ok.")], order=("mock",)),
            ),
            mock.patch("sys.stdout", stdout_buf),
        ):
            rc = cli.main(["ask", "Stream CLI", "--stream"])
        self.assertEqual(rc, 0)
        self.assertIn("CLI stream ok.", stdout_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
