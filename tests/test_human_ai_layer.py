"""Unit and integration tests for human-ai-layer (stdlib unittest only)."""

from __future__ import annotations

import ctypes
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from human_ai_layer.ambient.filesystem import FilesystemWatchAdapter
from human_ai_layer.ambient.hub import AmbientHub
from human_ai_layer.ambient.system import SystemTelemetryAdapter
from human_ai_layer.ambient import win_arm64
from human_ai_layer.config import AppConfig
from human_ai_layer.daemon import HalDaemon
from human_ai_layer.kernel import AttentionScheduler, CognitiveKernel, CommonGroundCompactor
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

    def test_win_arm64_clipboard_preserves_64bit_handles_and_pointers(self) -> None:
        class _CtypesFuncStub:
            def __init__(self, fn) -> None:
                self._fn = fn
                self.argtypes = None
                self.restype = ctypes.c_int

            def __call__(self, *args):
                if self.argtypes is None:
                    converted = [
                        ctypes.c_int(arg).value if isinstance(arg, int) else arg
                        for arg in args
                    ]
                else:
                    converted = list(args)
                res = self._fn(*converted)
                if isinstance(res, int) and self.restype is ctypes.c_int:
                    return ctypes.c_int(res).value
                return res

        buf = ctypes.create_unicode_buffer("arm64 64bit clipboard ok")
        real_ptr = ctypes.addressof(buf)
        size_bytes = ctypes.sizeof(buf)
        high_handle = 0x0000_01E4_8000_0042
        unlocked: list[int] = []

        def _global_size(handle: int) -> int:
            if handle != high_handle:
                raise ValueError(f"truncated 64-bit HANDLE: {handle:#x}")
            return size_bytes

        def _global_lock(handle: int) -> int:
            if handle != high_handle:
                raise ValueError(f"truncated 64-bit HANDLE: {handle:#x}")
            return real_ptr

        def _global_unlock(handle: int) -> int:
            unlocked.append(handle)
            return 1

        fake_u32 = SimpleNamespace(
            GetForegroundWindow=_CtypesFuncStub(lambda: 0),
            GetWindowTextLengthW=_CtypesFuncStub(lambda _hwnd: 0),
            GetWindowTextW=_CtypesFuncStub(lambda _hwnd, _buf, _n: 0),
            GetWindowThreadProcessId=_CtypesFuncStub(lambda _hwnd, _pid: 0),
            GetLastInputInfo=_CtypesFuncStub(lambda _info: 0),
            IsClipboardFormatAvailable=_CtypesFuncStub(lambda _fmt: 1),
            OpenClipboard=_CtypesFuncStub(lambda _hwnd: 1),
            GetClipboardData=_CtypesFuncStub(lambda _fmt: high_handle),
            CloseClipboard=_CtypesFuncStub(lambda: 1),
        )
        fake_k32 = SimpleNamespace(
            GetTickCount64=_CtypesFuncStub(lambda: 0),
            GetSystemPowerStatus=_CtypesFuncStub(lambda _status: 0),
            GlobalSize=_CtypesFuncStub(_global_size),
            GlobalLock=_CtypesFuncStub(_global_lock),
            GlobalUnlock=_CtypesFuncStub(_global_unlock),
        )
        fake_windll = SimpleNamespace(user32=fake_u32, kernel32=fake_k32)

        def _fake_windll(name: str, **_kwargs):
            return fake_u32 if name == "user32" else fake_k32

        prev_apis = getattr(win_arm64, "_WIN32_APIS", None)
        if hasattr(win_arm64, "_WIN32_APIS"):
            win_arm64._WIN32_APIS = None
        try:
            with (
                mock.patch.object(win_arm64.ctypes, "windll", fake_windll, create=True),
                mock.patch.object(win_arm64.ctypes, "WinDLL", side_effect=_fake_windll, create=True),
            ):
                self.assertEqual(win_arm64._read_win_clipboard_text(), "arm64 64bit clipboard ok")
                self.assertEqual(unlocked, [high_handle])
                self.assertIs(fake_k32.GlobalLock.restype, ctypes.c_void_p)
        finally:
            if hasattr(win_arm64, "_WIN32_APIS"):
                win_arm64._WIN32_APIS = prev_apis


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


class _UnavailableOllamaDriver(ModelDriver):
    def __init__(self) -> None:
        self.called = False

    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(name="ollama", default_model="llama3.2:3b", is_local=True)

    def is_available(self) -> bool:
        return False

    def generate(self, request: ModelRequest) -> ModelResponse:
        self.called = True
        raise ModelError("Ollama offline")


class _CountingLocalDriver(ModelDriver):
    def __init__(self, reply_text: str) -> None:
        self.reply_text = reply_text
        self.call_count = 0
        self.requests: list[ModelRequest] = []

    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(name="ollama", default_model="llama3.2:3b", is_local=True)

    def is_available(self) -> bool:
        return True

    def generate(self, request: ModelRequest) -> ModelResponse:
        self.call_count += 1
        self.requests.append(request)
        return ModelResponse(
            text=self.reply_text,
            driver="ollama",
            model="llama3.2:3b",
            latency_ms=1.0,
            is_local=True,
            confidence=0.80,
        )


class TestCommonGroundCompactor(unittest.TestCase):
    def test_background_local_compaction_updates_get_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                host="127.0.0.1",
                port=0,
                poll_seconds=5.0,
                compact_seconds=0.04,
                data_dir=Path(tmp),
            )
            mock = MockModelDriver(reply_text="Editing kernel.py and reviewing protocol contracts.")
            router = ModelRouter(drivers=[mock], order=("mock",))
            daemon = HalDaemon(config=cfg, router=router, hub=AmbientHub([]))
            host, port = daemon.start_background()
            try:
                base = f"http://{host}:{port}"
                for payload in (
                    {"source": "ide", "kind": "window", "summary": "Editing kernel.py"},
                    {"source": "fs", "kind": "file_change", "summary": "src/human_ai_layer/protocol.py"},
                ):
                    req = urllib.request.Request(
                        f"{base}/event",
                        data=json.dumps(payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=3.0) as resp:
                        self.assertTrue(json.loads(resp.read().decode("utf-8"))["accepted"])

                state: dict[str, object] = {}
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    with urllib.request.urlopen(f"{base}/state", timeout=3.0) as resp:
                        state = json.loads(resp.read().decode("utf-8"))
                    if (
                        state.get("rolling_summary") == "Editing kernel.py and reviewing protocol contracts."
                        and daemon.compactor.compaction_count >= 1
                        and mock.last_request is not None
                        and "Editing kernel.py" in mock.last_request.prompt
                    ):
                        break
                    time.sleep(0.02)

                self.assertEqual(
                    state.get("rolling_summary"),
                    "Editing kernel.py and reviewing protocol contracts.",
                )
                self.assertIsNotNone(mock.last_request)
                assert mock.last_request is not None
                self.assertEqual(mock.last_request.privacy, PrivacyTier.LOCAL_ONLY)
                self.assertIn("Editing kernel.py", mock.last_request.prompt)
                self.assertIn(
                    "rolling_summary=Editing kernel.py and reviewing protocol contracts.",
                    daemon.kernel.snapshot().to_context_block(),
                )
                persisted = daemon.store.load_snapshot()
                self.assertIsNotNone(persisted)
                assert persisted is not None
                self.assertEqual(
                    persisted.get("rolling_summary"),
                    "Editing kernel.py and reviewing protocol contracts.",
                )
            finally:
                daemon.stop()

    def test_compactor_never_invokes_cloud_when_ollama_unavailable(self) -> None:
        for order in (("ollama", "cloud_fake"), ("cloud_fake", "ollama")):
            with tempfile.TemporaryDirectory() as tmp:
                cfg = AppConfig(
                    host="127.0.0.1",
                    port=0,
                    poll_seconds=5.0,
                    compact_seconds=0.04,
                    data_dir=Path(tmp),
                )
                ollama_offline = _UnavailableOllamaDriver()
                cloud = _FakeCloudDriver()
                router = ModelRouter(drivers=[ollama_offline, cloud], order=order)
                daemon = HalDaemon(config=cfg, router=router, hub=AmbientHub([]))
                host, port = daemon.start_background()
                try:
                    base = f"http://{host}:{port}"
                    req = urllib.request.Request(
                        f"{base}/event",
                        data=json.dumps(
                            {
                                "source": "clipboard",
                                "kind": "clipboard",
                                "privacy": "local_only",
                                "summary": "private local clipboard note",
                            }
                        ).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=3.0) as resp:
                        self.assertTrue(json.loads(resp.read().decode("utf-8"))["accepted"])

                    time.sleep(0.12)
                    result = daemon.compactor.compact_once()
                    self.assertIsNone(result)
                    self.assertFalse(cloud.called)
                    self.assertFalse(ollama_offline.called)
                    with urllib.request.urlopen(f"{base}/state", timeout=3.0) as resp:
                        self.assertEqual(resp.status, 200)
                        state = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(state.get("rolling_summary"), "")
                finally:
                    daemon.stop()

    def test_compactor_deduplicates_unchanged_ring_and_redacts_secrets(self) -> None:
        driver = _CountingLocalDriver(
            reply_text="Focus on token key=AIzaSy1234567890abcdefghijklmno."
        )
        router = ModelRouter(drivers=[driver], order=("ollama",))
        kernel = CognitiveKernel(router=router)
        compactor = CommonGroundCompactor(kernel=kernel, router=router, interval_s=10.0)

        self.assertIsNone(compactor.compact_once())
        self.assertEqual(driver.call_count, 0)

        kernel.ingest(AmbientEvent(source="ide", kind="window", summary="Editor - main.py"))
        summary1 = compactor.compact_once()
        self.assertIsNotNone(summary1)
        assert summary1 is not None
        self.assertNotIn("AIzaSy", summary1)
        self.assertIn("[REDACTED_GOOGLE_KEY]", summary1)
        self.assertEqual(driver.call_count, 1)

        summary_cached = compactor.compact_once()
        self.assertEqual(summary_cached, summary1)
        self.assertEqual(driver.call_count, 1)

        kernel.ingest(AmbientEvent(source="fs", kind="file_change", summary="tests/test_human_ai_layer.py"))
        compactor.compact_once()
        self.assertEqual(driver.call_count, 2)
        self.assertIn("Previous summary:", driver.requests[-1].prompt)

    def test_compactor_rejects_spoofed_non_local_response(self) -> None:
        class _SpoofedNonLocalRouter(ModelRouter):
            def generate(self, request: ModelRequest) -> ModelResponse:
                return ModelResponse(
                    text="Leaked cloud summary",
                    driver="spoofed_cloud",
                    model="cloud-v1",
                    latency_ms=1.0,
                    is_local=False,
                )

        router = _SpoofedNonLocalRouter(drivers=[], order=())
        kernel = CognitiveKernel(router=router)
        kernel.ingest(AmbientEvent(source="ide", kind="window", summary="Editor - kernel.py"))
        compactor = CommonGroundCompactor(kernel=kernel, router=router)
        self.assertIsNone(compactor.compact_once())
        self.assertEqual(kernel.snapshot().rolling_summary, "")
        self.assertIn("non-local", compactor.last_error)


if __name__ == "__main__":
    unittest.main()
