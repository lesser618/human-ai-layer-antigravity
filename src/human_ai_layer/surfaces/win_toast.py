"""Windows ARM64 WinRT Toast & Queue Northbound surface (100% stdlib).

Renders CognitiveDelta responses according to AttentionScheduler channels:
  - INTERRUPT / AMBIENT -> WinRT Toast via UTF-16LE Base64 -EncodedCommand
  - QUEUE               -> Thread-safe bounded queue for tray inspection
  - SILENT / INLINE     -> No-op on toast surface

Degrades cleanly to no-op on non-Windows hosts. Never displays raw
PrivacyTier.LOCAL_ONLY content, clipboard previews, or secrets on desktop/lock-screen.
"""

from __future__ import annotations

import base64
from collections import deque
from dataclasses import asdict, dataclass
import logging
import platform
import re
import subprocess
import threading
from typing import Any, Callable
import uuid

from ..config import AppConfig
from ..privacy import redact_text
from ..protocol import CognitiveDelta, DeliveryChannel, PrivacyTier

_LOG = logging.getLogger(__name__)

GENERIC_LOCAL_NOTICE = "Local update ready in daemon"
DEFAULT_APP_ID = (
    r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
)

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_CLIPBOARD_ECHO_RE = re.compile(
    r"(?i)\bclipboard(?:_preview|_hash)?\s*[:=]\s*[^\r\n;|]+"
)
_UNICODE_SINGLE_QUOTES: dict[str, str] = {
    "\u2018": "&#x2018;",
    "\u2019": "&#x2019;",
    "\u201a": "&#x201a;",
    "\u201b": "&#x201b;",
}

PowerShellRunner = Callable[[list[str], float], tuple[int, str]]


def sanitize_toast_text(delta: CognitiveDelta, max_chars: int = 200) -> tuple[str, str]:
    """Return (title, body) safe for desktop/lock-screen toast surfaces."""
    label = "Priority" if delta.channel == DeliveryChannel.INTERRUPT else "Update"
    title = f"human-ai-layer ({label})"
    if delta.privacy not in {PrivacyTier.CLOUD_REDACTED, PrivacyTier.PUBLIC}:
        return title, GENERIC_LOCAL_NOTICE

    raw = delta.summary.strip() or delta.full_text.strip() or GENERIC_LOCAL_NOTICE
    cleaned = _CONTROL_CHAR_RE.sub(" ", raw)
    cleaned = _CLIPBOARD_ECHO_RE.sub("clipboard=[REDACTED]", cleaned)
    body = redact_text(cleaned, max_chars=max_chars) or GENERIC_LOCAL_NOTICE
    return title, body


def xml_escape_text(text: str) -> str:
    """Escape XML special characters and Unicode single-quote lookalikes."""
    cleaned = _CONTROL_CHAR_RE.sub(" ", text)
    escaped = (
        cleaned.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )
    for ch, entity in _UNICODE_SINGLE_QUOTES.items():
        escaped = escaped.replace(ch, entity)
    return escaped


def build_toast_xml(title: str, body: str, *, silent_audio: bool = False) -> str:
    """Build a single-line WinRT ToastGeneric XML payload."""
    safe_title = xml_escape_text(title)
    safe_body = xml_escape_text(body)
    audio_tag = (
        '<audio silent="true"/>'
        if silent_audio
        else '<audio src="ms-winsoundevent:Notification.Default"/>'
    )
    return (
        "<toast>"
        "<visual><binding template=\"ToastGeneric\">"
        f"<text>{safe_title}</text>"
        f"<text>{safe_body}</text>"
        "</binding></visual>"
        f"{audio_tag}"
        "</toast>"
    )


def _ps_single_quote(value: str) -> str:
    """Wrap a string in PowerShell single quotes with doubled quote escaping."""
    escaped = value.replace("'", "''")
    for ch in _UNICODE_SINGLE_QUOTES:
        escaped = escaped.replace(ch, ch + ch)
    return f"'{escaped}'"


def build_winrt_toast_script(toast_xml: str, app_id: str = DEFAULT_APP_ID) -> str:
    """Build a PowerShell script that displays a WinRT ToastNotification."""
    xml_lit = _ps_single_quote(toast_xml)
    app_lit = _ps_single_quote(app_id)
    return (
        "$ErrorActionPreference = 'Stop'\n"
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null\n"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null\n"
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument\n"
        f"$xml.LoadXml({xml_lit})\n"
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)\n"
        f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier({app_lit}).Show($toast)\n"
    )


def encode_powershell_command(script: str) -> str:
    """Encode a PowerShell script as UTF-16LE Base64 for -EncodedCommand."""
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def decode_powershell_command(encoded: str) -> str:
    """Decode a UTF-16LE Base64 -EncodedCommand payload."""
    return base64.b64decode(encoded.encode("ascii")).decode("utf-16-le")


def build_powershell_argv(
    encoded_command: str,
    executable: str = "powershell.exe",
) -> list[str]:
    """Build a shell=False PowerShell invocation using -EncodedCommand."""
    return [
        executable,
        "-NoProfile",
        "-NonInteractive",
        "-WindowStyle",
        "Hidden",
        "-ExecutionPolicy",
        "Bypass",
        "-EncodedCommand",
        encoded_command,
    ]


def run_powershell_encoded(argv: list[str], timeout_s: float = 8.0) -> tuple[int, str]:
    """Execute a prepared PowerShell -EncodedCommand argv without a shell."""
    proc = subprocess.run(
        argv,
        shell=False,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout_s,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    output = (proc.stdout or proc.stderr or "").strip()
    return int(proc.returncode), output


@dataclass(frozen=True)
class QueuedNotification:
    """Sanitized notification buffered for system-tray inspection."""

    notification_id: str
    title: str
    summary: str
    channel: str
    privacy: str
    timestamp: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ToastDispatchResult:
    """Structured outcome of dispatching a CognitiveDelta to the Windows surface."""

    channel: str
    dispatched: bool
    queued: bool
    status: str
    title: str = ""
    body: str = ""
    toast_xml: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class WindowsToastSurface:
    """Northbound Windows ARM64 Toast + Queue surface adapter."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        block_local_only: bool = False,
        app_id: str = DEFAULT_APP_ID,
        max_queue: int = 32,
        timeout_s: float = 8.0,
        os_name: str | None = None,
        runner: PowerShellRunner | None = None,
    ) -> None:
        self.enabled = enabled
        self.block_local_only = block_local_only
        self.app_id = app_id
        self.timeout_s = max(1.0, float(timeout_s))
        self._os_name = os_name
        self._runner = runner if runner is not None else run_powershell_encoded
        self._lock = threading.Lock()
        self._queue: deque[QueuedNotification] = deque(maxlen=max(1, int(max_queue)))

    @classmethod
    def from_config(cls, config: AppConfig) -> WindowsToastSurface:
        return cls(enabled=config.enable_toast)

    def _is_windows(self) -> bool:
        name = self._os_name if self._os_name is not None else platform.system()
        return name.strip().lower() == "windows"

    @property
    def queue_count(self) -> int:
        with self._lock:
            return len(self._queue)

    def list_queued(self) -> list[dict[str, Any]]:
        with self._lock:
            return [item.to_dict() for item in self._queue]

    def clear_queue(self) -> int:
        with self._lock:
            count = len(self._queue)
            self._queue.clear()
            return count

    def _enqueue_delta(
        self, delta: CognitiveDelta, title: str, body: str
    ) -> ToastDispatchResult:
        item = QueuedNotification(
            notification_id=uuid.uuid4().hex[:12],
            title=title,
            summary=body,
            channel=delta.channel.value,
            privacy=delta.privacy.value,
            timestamp=delta.timestamp,
        )
        with self._lock:
            self._queue.append(item)
        return ToastDispatchResult(
            channel=delta.channel.value,
            dispatched=False,
            queued=True,
            status="queued",
            title=title,
            body=body,
        )

    def _invoke_toast_runner(
        self, delta: CognitiveDelta, title: str, body: str
    ) -> ToastDispatchResult:
        if not self.enabled:
            return ToastDispatchResult(
                channel=delta.channel.value,
                dispatched=False,
                queued=False,
                status="disabled",
                title=title,
                body=body,
            )
        if not self._is_windows():
            return ToastDispatchResult(
                channel=delta.channel.value,
                dispatched=False,
                queued=False,
                status="noop_unsupported_os",
                title=title,
                body=body,
            )

        toast_xml = build_toast_xml(
            title,
            body,
            silent_audio=(delta.channel == DeliveryChannel.AMBIENT),
        )
        encoded = encode_powershell_command(
            build_winrt_toast_script(toast_xml, app_id=self.app_id)
        )
        argv = build_powershell_argv(encoded)
        try:
            rc, output = self._runner(argv, self.timeout_s)
        except (OSError, subprocess.SubprocessError) as exc:
            _LOG.debug("WinRT toast runner failed: %s", exc)
            return ToastDispatchResult(
                channel=delta.channel.value,
                dispatched=False,
                queued=False,
                status="runner_error",
                title=title,
                body=body,
                toast_xml=toast_xml,
                error=str(exc),
            )

        if rc != 0:
            return ToastDispatchResult(
                channel=delta.channel.value,
                dispatched=False,
                queued=False,
                status="runner_error",
                title=title,
                body=body,
                toast_xml=toast_xml,
                error=output or f"exit_code={rc}",
            )

        return ToastDispatchResult(
            channel=delta.channel.value,
            dispatched=True,
            queued=False,
            status="dispatched",
            title=title,
            body=body,
            toast_xml=toast_xml,
        )

    def dispatch(self, delta: CognitiveDelta) -> ToastDispatchResult:
        """Route a CognitiveDelta to WinRT toast, tray queue, or suppression."""
        if delta.channel == DeliveryChannel.SILENT:
            return ToastDispatchResult(
                channel=delta.channel.value,
                dispatched=False,
                queued=False,
                status="suppressed_silent",
            )
        if delta.channel == DeliveryChannel.INLINE:
            return ToastDispatchResult(
                channel=delta.channel.value,
                dispatched=False,
                queued=False,
                status="inline_passthrough",
            )
        if self.block_local_only and delta.privacy == PrivacyTier.LOCAL_ONLY:
            return ToastDispatchResult(
                channel=delta.channel.value,
                dispatched=False,
                queued=False,
                status="blocked_local_only",
            )

        title, body = sanitize_toast_text(delta)
        if delta.channel == DeliveryChannel.QUEUE:
            return self._enqueue_delta(delta, title, body)
        return self._invoke_toast_runner(delta, title, body)
