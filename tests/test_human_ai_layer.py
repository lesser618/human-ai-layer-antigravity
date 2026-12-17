"""Unit and integration tests for human-ai-layer (stdlib unittest only)."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from human_ai_layer.ambient.filesystem import FilesystemWatchAdapter
from human_ai_layer.ambient.system import SystemTelemetryAdapter
from human_ai_layer.config import AppConfig
from human_ai_layer.daemon import HalDaemon
from human_ai_layer.kernel import AttentionScheduler, CognitiveKernel
from human_ai_layer.models.base import ModelCapabilities, ModelDriver, ModelError
from human_ai_layer.models.mock import MockModelDriver
from human_ai_layer.models.router import ModelRouter
from human_ai_layer.privacy import is_blocked_window, redact_text, sanitize_event
from human_ai_layer.protocol import (
    AgencyLevel,
    AmbientEvent,
    DeliveryChannel,
    IntentSignal,
    ModelRequest,
    ModelResponse,
    PrivacyTier,
)
from human_ai_layer.store import CommonGroundStore


class _FakeCloudDriver(ModelDriver):
    def __init__(self, name: str = "cloud_fake") -> None:
        self.name = name
        self.called = False

    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(name=self.name, default_model="cloud-v1", is_local=False)

    def is_available(self) -> bool:
        return True

    def generate(self, request: ModelRequest) -> ModelResponse:
        self.called = True
        return ModelResponse(
            text="Cloud reply.",
            driver=self.name,
            model="cloud-v1",
            latency_ms=10.0,
            is_local=False,
            confidence=0.88,
        )


class TestPrivacyAndRedaction(unittest.TestCase):
    def test_redacts_secrets_and_tokens(self) -> None:
        raw = "key=AIzaSy1234567890abcdefghijklmno password=hunter2 Bearer abc.def.ghi"
        out = redact_text(raw)
        self.assertNotIn("AIzaSy", out)
        self.assertNotIn("hunter2", out)
        self.assertNotIn("abc.def.ghi", out)
        self.assertIn("[REDACTED", out)

    def test_blocks_private_windows(self) -> None:
        self.assertTrue(is_blocked_window("1Password - Vault"))
        self.assertTrue(is_blocked_window("New Tab - Google Chrome (Incognito)"))
        self.assertFalse(is_blocked_window("human-ai-layer - Visual Studio Code"))

    def test_sanitize_event_drops_blocked_window(self) -> None:
        ev = AmbientEvent(source="win", kind="window", summary="Bitwarden Vault")
        self.assertIsNone(sanitize_event(ev))


class TestModelRouter(unittest.TestCase):
    def test_local_only_never_hits_cloud(self) -> None:
        cloud = _FakeCloudDriver()
        router = ModelRouter(drivers=[cloud], order=("cloud_fake",))
        with self.assertRaises(ModelError):
            router.generate(ModelRequest(prompt="secret", privacy=PrivacyTier.LOCAL_ONLY))
        self.assertFalse(cloud.called)

    def test_routes_to_preferred_driver_and_falls_back(self) -> None:
        mock = MockModelDriver(reply_text="Local fallback.")
        cloud = _FakeCloudDriver()
        router = ModelRouter(drivers=[mock, cloud], order=("mock", "cloud_fake"))
        resp = router.generate(
            ModelRequest(prompt="hello", preferred_driver="cloud_fake", privacy=PrivacyTier.CLOUD_REDACTED)
        )
        self.assertEqual(resp.driver, "cloud_fake")
        self.assertTrue(cloud.called)


class TestKernelAndAttention(unittest.TestCase):
    def test_attention_scheduler_channels(self) -> None:
        sched = AttentionScheduler()
        self.assertEqual(sched.select_channel(0.92, 0.95, 100)[0], DeliveryChannel.INTERRUPT)
        self.assertEqual(sched.select_channel(0.50, 0.90, 500)[0], DeliveryChannel.QUEUE)
        self.assertEqual(sched.select_channel(0.55, 0.40, 20_000)[0], DeliveryChannel.INLINE)
        self.assertEqual(sched.select_channel(0.25, 0.30, 5_000)[0], DeliveryChannel.AMBIENT)
        self.assertEqual(sched.select_channel(0.05, 0.30, 5_000)[0], DeliveryChannel.SILENT)

    def test_kernel_expands_common_ground_and_respects_agency_ceiling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = CommonGroundStore(Path(tmp) / "cg.db")
            mock = MockModelDriver(reply_text="First sentence. Second sentence adds detail.", confidence=0.92)
            router = ModelRouter(drivers=[mock], order=("mock",))
            kernel = CognitiveKernel(router=router, store=store)

            kernel.ingest(
                AmbientEvent(
                    source="windows_desktop",
                    kind="window",
                    summary="Editor - kernel.py",
                    payload={"title": "Editor - kernel.py", "pid": 4242},
                )
            )
            delta = kernel.handle_intent(
                IntentSignal(
                    prompt="What am I editing?",
                    surface="cli",
                    urgency=0.80,
                    agency_ceiling=AgencyLevel.PROPOSE,
                )
            )
            self.assertEqual(delta.agency_level, AgencyLevel.PROPOSE)
            self.assertIsNotNone(mock.last_request)
            assert mock.last_request is not None
            self.assertIn("Editor - kernel.py", mock.last_request.prompt)
            self.assertIsNotNone(store.load_snapshot())


class TestAmbientAdapters(unittest.TestCase):
    def test_system_and_filesystem_adapters(self) -> None:
        sys_adapter = SystemTelemetryAdapter(interval_s=60.0)
        events = sys_adapter.poll()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, "host")
        self.assertEqual(sys_adapter.poll(), [])

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            f = d / "notes.txt"
            f.write_text("v1", encoding="utf-8")
            watcher = FilesystemWatchAdapter(watch_dirs=(d,))
            self.assertEqual(watcher.poll(), [])  # baseline scan
            f.write_text("v2", encoding="utf-8")
            # bump mtime deterministically
            import os

            stat = f.stat()
            os.utime(f, (stat.st_atime, stat.st_mtime + 2.0))
            changed = watcher.poll()
            self.assertEqual(len(changed), 1)
            self.assertEqual(changed[0].kind, "file_change")


class TestDaemonHTTP(unittest.TestCase):
    def test_end_to_end_http_api(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(host="127.0.0.1", port=0, poll_seconds=5.0, data_dir=Path(tmp))
            mock = MockModelDriver(reply_text="Kernel online.")
            router = ModelRouter(drivers=[mock], order=("mock",))
            daemon = HalDaemon(config=cfg, router=router)
            host, port = daemon.start_background()
            try:
                base = f"http://{host}:{port}"
                with urllib.request.urlopen(f"{base}/health", timeout=3.0) as resp:
                    health = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(health["status"], "ok")

                req = urllib.request.Request(
                    f"{base}/event",
                    data=json.dumps(
                        {"source": "browser", "kind": "window", "summary": "Docs Tab"}
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3.0) as resp:
                    ev_resp = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(ev_resp["accepted"])

                req2 = urllib.request.Request(
                    f"{base}/intent",
                    data=json.dumps({"prompt": "Summarize focus", "urgency": 0.6}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req2, timeout=3.0) as resp:
                    intent_resp = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(intent_resp["driver"], "mock")
                    self.assertEqual(intent_resp["summary"], "Kernel online.")
            finally:
                daemon.stop()


if __name__ == "__main__":
    unittest.main()
