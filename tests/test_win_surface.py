"""TDD tests for Windows ARM64 Toast & System-Tray Northbound surface (Issue #1)."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from human_ai_layer.ambient.hub import AmbientHub
from human_ai_layer.config import AppConfig
from human_ai_layer.daemon import HalDaemon
from human_ai_layer.models.mock import MockModelDriver
from human_ai_layer.models.router import ModelRouter
from human_ai_layer.protocol import (
    AgencyLevel,
    AmbientEvent,
    CognitiveDelta,
    DeliveryChannel,
    PrivacyTier,
)
from human_ai_layer.surfaces.win_toast import (
    GENERIC_LOCAL_NOTICE,
    WindowsToastSurface,
    decode_powershell_command,
)


def _make_delta(
    *,
    channel: DeliveryChannel,
    privacy: PrivacyTier = PrivacyTier.CLOUD_REDACTED,
    summary: str = "Focus update ready.",
    full_text: str = "Focus update ready in detail.",
) -> CognitiveDelta:
    return CognitiveDelta(
        summary=summary,
        full_text=full_text,
        channel=channel,
        agency_level=AgencyLevel.PROPOSE,
        confidence=0.85,
        driver="mock",
        model="mock-v1",
        latency_ms=4.0,
        is_local=True,
        privacy=privacy,
        rationale="test",
    )


class TestWindowsToastSurface(unittest.TestCase):
    def test_silent_and_inline_never_dispatch_or_queue(self) -> None:
        calls: list[list[str]] = []
        surface = WindowsToastSurface(
            runner=lambda argv, _timeout: calls.append(argv) or (0, ""),
            os_name="Windows",
            enabled=True,
        )

        silent_res = surface.dispatch(_make_delta(channel=DeliveryChannel.SILENT))
        inline_res = surface.dispatch(_make_delta(channel=DeliveryChannel.INLINE))

        self.assertFalse(silent_res.dispatched)
        self.assertFalse(silent_res.queued)
        self.assertEqual(silent_res.status, "suppressed_silent")

        self.assertFalse(inline_res.dispatched)
        self.assertFalse(inline_res.queued)
        self.assertEqual(inline_res.status, "inline_passthrough")

        self.assertEqual(calls, [])
        self.assertEqual(surface.queue_count, 0)

    def test_queue_channel_buffers_sanitized_items_without_toast_dispatch(self) -> None:
        calls: list[list[str]] = []
        surface = WindowsToastSurface(
            runner=lambda argv, _timeout: calls.append(argv) or (0, ""),
            os_name="Windows",
            enabled=True,
        )

        delta = _make_delta(
            channel=DeliveryChannel.QUEUE,
            privacy=PrivacyTier.CLOUD_REDACTED,
            summary="Review key=AIzaSy1234567890abcdefghijklmno clipboard=raw_clip_secret",
        )
        res = surface.dispatch(delta)

        self.assertFalse(res.dispatched)
        self.assertTrue(res.queued)
        self.assertEqual(res.status, "queued")
        self.assertEqual(calls, [])
        self.assertEqual(surface.queue_count, 1)

        items = surface.list_queued()
        self.assertEqual(len(items), 1)
        self.assertNotIn("AIzaSy", items[0]["summary"])
        self.assertNotIn("raw_clip_secret", items[0]["summary"])
        self.assertIn("[REDACTED_GOOGLE_KEY]", items[0]["summary"])

        self.assertEqual(surface.clear_queue(), 1)
        self.assertEqual(surface.queue_count, 0)

    def test_interrupt_and_ambient_format_escaped_redacted_winrt_toast_and_encode_utf16le(
        self,
    ) -> None:
        calls: list[list[str]] = []

        def _recording_runner(argv: list[str], _timeout: float) -> tuple[int, str]:
            calls.append(argv)
            return 0, ""

        surface = WindowsToastSurface(
            runner=_recording_runner,
            os_name="Windows",
            enabled=True,
        )
        adversarial = (
            "Alert <script>&'\"\u2018\u2019$(Start-Process calc)</script> "
            "token=sk-1234567890abcdef123456 clipboard=secret_clip_text"
        )

        for channel, expected_audio in (
            (DeliveryChannel.INTERRUPT, '<audio src="ms-winsoundevent:Notification.Default"/>'),
            (DeliveryChannel.AMBIENT, '<audio silent="true"/>'),
        ):
            res = surface.dispatch(_make_delta(channel=channel, summary=adversarial))
            self.assertTrue(res.dispatched)
            self.assertEqual(res.status, "dispatched")
            self.assertIn(expected_audio, res.toast_xml)

            argv = calls[-1]
            self.assertEqual(
                argv[:8],
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-WindowStyle",
                    "Hidden",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-EncodedCommand",
                ],
            )
            decoded_ps = decode_powershell_command(argv[8])
            self.assertIn("ToastNotificationManager", decoded_ps)
            self.assertIn("XmlDocument", decoded_ps)
            self.assertIn("&lt;script&gt;", decoded_ps)
            self.assertIn("&amp;", decoded_ps)
            self.assertIn("&apos;", decoded_ps)
            self.assertIn("&quot;", decoded_ps)
            self.assertIn("&#x2018;", decoded_ps)
            self.assertIn("&#x2019;", decoded_ps)
            self.assertIn("[REDACTED_API_KEY]", decoded_ps)
            self.assertNotIn("sk-1234567890abcdef123456", decoded_ps)
            self.assertNotIn("secret_clip_text", decoded_ps)
            self.assertNotIn("<script>", decoded_ps)

        self.assertEqual(len(calls), 2)

    def test_local_only_deltas_never_leak_content_in_generic_or_block_mode(self) -> None:
        calls: list[list[str]] = []
        delta = _make_delta(
            channel=DeliveryChannel.INTERRUPT,
            privacy=PrivacyTier.LOCAL_ONLY,
            summary="Vault secret ghp_1234567890abcdefghij1234 clipboard=bank_otp_9988",
            full_text="Private local note password=supersecret",
        )

        generic_surface = WindowsToastSurface(
            runner=lambda argv, _timeout: calls.append(argv) or (0, ""),
            os_name="Windows",
            enabled=True,
            block_local_only=False,
        )
        res = generic_surface.dispatch(delta)
        self.assertTrue(res.dispatched)
        self.assertEqual(res.body, GENERIC_LOCAL_NOTICE)
        decoded_ps = decode_powershell_command(calls[-1][8])
        self.assertIn(GENERIC_LOCAL_NOTICE, decoded_ps)
        for forbidden in ("Vault", "ghp_", "bank_otp_9988", "supersecret", "[REDACTED"):
            self.assertNotIn(forbidden, decoded_ps)

        q_res = generic_surface.dispatch(
            _make_delta(
                channel=DeliveryChannel.QUEUE,
                privacy=PrivacyTier.LOCAL_ONLY,
                summary="Vault secret ghp_1234567890abcdefghij1234",
            )
        )
        self.assertTrue(q_res.queued)
        self.assertEqual(generic_surface.list_queued()[0]["summary"], GENERIC_LOCAL_NOTICE)

        calls.clear()
        blocking_surface = WindowsToastSurface(
            runner=lambda argv, _timeout: calls.append(argv) or (0, ""),
            os_name="Windows",
            enabled=True,
            block_local_only=True,
        )
        for ch in (DeliveryChannel.INTERRUPT, DeliveryChannel.QUEUE):
            blk = blocking_surface.dispatch(
                _make_delta(channel=ch, privacy=PrivacyTier.LOCAL_ONLY, summary="secret")
            )
            self.assertFalse(blk.dispatched)
            self.assertFalse(blk.queued)
            self.assertEqual(blk.status, "blocked_local_only")
        self.assertEqual(calls, [])
        self.assertEqual(blocking_surface.queue_count, 0)

    def test_non_windows_and_runner_failures_degrade_cleanly(self) -> None:
        def _must_not_run(_argv: list[str], _timeout: float) -> tuple[int, str]:
            raise AssertionError("must not execute on non-Windows")

        for os_name in ("Linux", "Darwin"):
            surface = WindowsToastSurface(runner=_must_not_run, os_name=os_name, enabled=True)
            for ch in (
                DeliveryChannel.INTERRUPT,
                DeliveryChannel.AMBIENT,
                DeliveryChannel.QUEUE,
                DeliveryChannel.SILENT,
            ):
                res = surface.dispatch(_make_delta(channel=ch))
                if ch in {DeliveryChannel.INTERRUPT, DeliveryChannel.AMBIENT}:
                    self.assertFalse(res.dispatched)
                    self.assertEqual(res.status, "noop_unsupported_os")

        with mock.patch("platform.system", return_value="Linux"):
            default_surface = WindowsToastSurface(runner=_must_not_run, enabled=True)
            res = default_surface.dispatch(_make_delta(channel=DeliveryChannel.INTERRUPT))
            self.assertFalse(res.dispatched)
            self.assertEqual(res.status, "noop_unsupported_os")

        def _raise_os_error(_argv: list[str], _timeout: float) -> tuple[int, str]:
            raise OSError("powershell unavailable")

        err_surface = WindowsToastSurface(
            runner=_raise_os_error,
            os_name="Windows",
            enabled=True,
        )
        err_res = err_surface.dispatch(_make_delta(channel=DeliveryChannel.INTERRUPT))
        self.assertFalse(err_res.dispatched)
        self.assertEqual(err_res.status, "runner_error")

        nz_surface = WindowsToastSurface(
            runner=lambda _argv, _timeout: (1, "WinRT failure"),
            os_name="Windows",
            enabled=True,
        )
        nz_res = nz_surface.dispatch(_make_delta(channel=DeliveryChannel.INTERRUPT))
        self.assertFalse(nz_res.dispatched)
        self.assertEqual(nz_res.status, "runner_error")

    def test_daemon_http_intent_dispatch_queue_and_polling_controls(self) -> None:
        import urllib.request

        calls: list[list[str]] = []

        def _recording_runner(argv: list[str], _timeout: float) -> tuple[int, str]:
            calls.append(argv)
            return 0, ""

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                host="127.0.0.1",
                port=0,
                poll_seconds=5.0,
                compact_seconds=0.0,
                data_dir=Path(tmp),
            )
            mock_driver = MockModelDriver(reply_text="Action item sk-1234567890abcdef123456.")
            router = ModelRouter(drivers=[mock_driver], order=("mock",))
            surface = WindowsToastSurface(
                runner=_recording_runner,
                os_name="Windows",
                enabled=True,
            )
            daemon = HalDaemon(
                config=cfg,
                router=router,
                hub=AmbientHub([]),
                surface=surface,
            )
            host, port = daemon.start_background()
            try:
                base = f"http://{host}:{port}"

                req1 = urllib.request.Request(
                    f"{base}/intent",
                    data=json.dumps(
                        {"prompt": "Urgent alert", "urgency": 0.95, "privacy": "local_only"}
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req1, timeout=3.0) as resp:
                    body1 = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body1["channel"], "interrupt")
                self.assertEqual(body1["surface_status"], "dispatched")
                decoded_ps = decode_powershell_command(calls[-1][8])
                self.assertIn(GENERIC_LOCAL_NOTICE, decoded_ps)
                self.assertNotIn("sk-", decoded_ps)

                # Drive cognitive_load >= 0.80 with idle_ms < 15_000 and urgency < 0.70 -> QUEUE
                daemon.kernel.ingest(
                    AmbientEvent(
                        source="test",
                        kind="idle",
                        summary="idle=500ms",
                        payload={"idle_ms": 500},
                    )
                )
                for idx in range(5):
                    daemon.kernel.ingest(
                        AmbientEvent(
                            source="test",
                            kind="window",
                            summary=f"Editor {idx}",
                            payload={"title": f"Editor {idx}"},
                        )
                    )

                req2 = urllib.request.Request(
                    f"{base}/intent",
                    data=json.dumps(
                        {"prompt": "Queue this", "urgency": 0.50, "privacy": "cloud_redacted"}
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req2, timeout=3.0) as resp:
                    body2 = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body2["channel"], "queue")
                self.assertEqual(body2["surface_status"], "queued")

                with urllib.request.urlopen(f"{base}/queue", timeout=3.0) as resp:
                    q_body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(q_body["count"], 1)
                self.assertIn("[REDACTED_API_KEY]", q_body["items"][0]["summary"])
                self.assertNotIn("sk-", q_body["items"][0]["summary"])

                req_clr = urllib.request.Request(
                    f"{base}/queue/clear",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_clr, timeout=3.0) as resp:
                    clr_body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(clr_body, {"cleared": 1, "count": 0})

                with urllib.request.urlopen(f"{base}/queue", timeout=3.0) as resp:
                    self.assertEqual(json.loads(resp.read().decode("utf-8"))["count"], 0)

                req_pause = urllib.request.Request(
                    f"{base}/polling",
                    data=json.dumps({"action": "pause"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_pause, timeout=3.0) as resp:
                    self.assertTrue(json.loads(resp.read().decode("utf-8"))["polling_paused"])

                with urllib.request.urlopen(f"{base}/health", timeout=3.0) as resp:
                    health = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(health["polling_paused"])
                self.assertEqual(health["queued_notifications"], 0)

                req_toggle = urllib.request.Request(
                    f"{base}/polling",
                    data=json.dumps({"action": "toggle"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_toggle, timeout=3.0) as resp:
                    self.assertFalse(json.loads(resp.read().decode("utf-8"))["polling_paused"])
            finally:
                daemon.stop()

    def test_tray_surface_script_contract_and_dry_run(self) -> None:
        ps_path = ROOT / "scripts" / "tray_surface.ps1"
        self.assertTrue(ps_path.is_file(), "scripts/tray_surface.ps1 must exist")
        script_text = ps_path.read_text(encoding="utf-8")
        for token in (
            "System.Windows.Forms.NotifyIcon",
            "/health",
            "/queue",
            "/polling",
            "/intent",
            "-DryRun",
        ):
            self.assertIn(token, script_text)

        ps_exe = shutil.which("powershell.exe")
        if ps_exe:
            proc = subprocess.run(
                [
                    ps_exe,
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(ps_path),
                    "-DryRun",
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            payload = json.loads(proc.stdout.strip())
            self.assertEqual(payload.get("status"), "dry_run_ok")

            for bad_url in ("http://192.168.1.10:8787", "file://localhost/test"):
                bad_proc = subprocess.run(
                    [
                        ps_exe,
                        "-NoProfile",
                        "-NonInteractive",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(ps_path),
                        "-DaemonUrl",
                        bad_url,
                        "-DryRun",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertNotEqual(bad_proc.returncode, 0, msg=f"Expected rejection for {bad_url}")


if __name__ == "__main__":
    unittest.main()
