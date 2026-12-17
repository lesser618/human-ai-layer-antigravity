"""Native Windows ARM64 ambient collectors using ctypes (zero external dependencies).

Captures foreground window/PID, idle duration, redacted clipboard hash/preview,
and AC/battery status. Degrades cleanly to no-op on non-Windows hosts.
"""

from __future__ import annotations

import contextlib
import ctypes
import platform
import threading
import time
from typing import Any

from ..privacy import hash_text, is_blocked_window, redact_text
from ..protocol import AmbientEvent, PrivacyTier
from .base import AmbientAdapter

_CF_UNICODETEXT = 13
_WIN32_LOCK = threading.Lock()
_WIN32_APIS: tuple[Any, Any] | None = None


def _configure_win32_apis(user32: Any, kernel32: Any) -> tuple[Any, Any]:
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_ulong),
    ]
    user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
    user32.GetLastInputInfo.argtypes = [ctypes.c_void_p]
    user32.GetLastInputInfo.restype = ctypes.c_int
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_int
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_int
    user32.IsClipboardFormatAvailable.argtypes = [ctypes.c_uint]
    user32.IsClipboardFormatAvailable.restype = ctypes.c_int
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.GetClipboardData.restype = ctypes.c_void_p

    kernel32.GetTickCount64.argtypes = []
    kernel32.GetTickCount64.restype = ctypes.c_ulonglong
    kernel32.GetSystemPowerStatus.argtypes = [ctypes.c_void_p]
    kernel32.GetSystemPowerStatus.restype = ctypes.c_int
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalSize.argtypes = [ctypes.c_void_p]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_int
    return user32, kernel32


def _get_win32_apis() -> tuple[Any, Any]:
    global _WIN32_APIS
    if _WIN32_APIS is not None:
        return _WIN32_APIS
    with _WIN32_LOCK:
        if _WIN32_APIS is None:
            u32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
            _WIN32_APIS = _configure_win32_apis(u32, k32)
        return _WIN32_APIS


def _read_win_foreground_window() -> tuple[str, int | None]:
    user32, _ = _get_win32_apis()
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return "", None
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(1, length + 1))
    user32.GetWindowTextW(hwnd, buf, length + 1)
    pid = ctypes.c_ulong(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return buf.value.strip(), int(pid.value) if pid.value else None


def _read_win_idle_ms() -> int:
    class _LastInputInfo(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

    info = _LastInputInfo()
    info.cbSize = ctypes.sizeof(_LastInputInfo)
    user32, kernel32 = _get_win32_apis()
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        return 0
    tick = kernel32.GetTickCount64() & 0xFFFFFFFF
    return int((tick - info.dwTime) & 0xFFFFFFFF)


def _read_win_power() -> tuple[str, int | None]:
    class _PowerStatus(ctypes.Structure):
        _fields_ = [
            ("ACLineStatus", ctypes.c_ubyte),
            ("BatteryFlag", ctypes.c_ubyte),
            ("BatteryLifePercent", ctypes.c_ubyte),
            ("SystemStatusFlag", ctypes.c_ubyte),
            ("BatteryLifeTime", ctypes.c_ulong),
            ("BatteryFullLifeTime", ctypes.c_ulong),
        ]

    status = _PowerStatus()
    _, kernel32 = _get_win32_apis()
    if not kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return "unknown", None
    ac_map = {0: "battery", 1: "ac", 255: "unknown"}
    source = ac_map.get(int(status.ACLineStatus), "unknown")
    pct = int(status.BatteryLifePercent)
    return source, pct if 0 <= pct <= 100 else None


def _read_win_clipboard_text() -> str:
    user32, kernel32 = _get_win32_apis()
    if not user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
        return ""
    if not user32.OpenClipboard(None):
        return ""
    try:
        handle = user32.GetClipboardData(_CF_UNICODETEXT)
        if not handle:
            return ""
        size_bytes = int(kernel32.GlobalSize(handle))
        wchar_size = ctypes.sizeof(ctypes.c_wchar)
        if size_bytes < wchar_size:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            max_chars = min(size_bytes // wchar_size, 65_536)
            return ctypes.wstring_at(ptr, max_chars).split("\x00", 1)[0]
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


class WindowsArm64Adapter(AmbientAdapter):
    """Native Windows desktop ambient collector (ARM64 & x64 compatible)."""

    def __init__(
        self,
        enable_window: bool = True,
        enable_clipboard: bool = True,
        enable_power: bool = True,
    ) -> None:
        self._enable_window = enable_window
        self._enable_clipboard = enable_clipboard
        self._enable_power = enable_power
        self._last_window = ""
        self._last_clip_hash = ""
        self._last_power_key = ""

    @property
    def name(self) -> str:
        return "windows_desktop"

    def is_supported(self) -> bool:
        return platform.system().lower() == "windows"

    def _poll_window(self, now: float) -> AmbientEvent | None:
        if not self._enable_window:
            return None
        with contextlib.suppress(OSError, AttributeError):
            title, pid = _read_win_foreground_window()
            if title and title != self._last_window:
                self._last_window = title
                if not is_blocked_window(title):
                    return AmbientEvent(
                        source=self.name,
                        kind="window",
                        summary=title,
                        payload={"title": title, "pid": pid},
                        privacy=PrivacyTier.CLOUD_REDACTED,
                        timestamp=now,
                    )
        return None

    def _poll_idle(self, now: float) -> AmbientEvent | None:
        with contextlib.suppress(OSError, AttributeError):
            idle_ms = _read_win_idle_ms()
            return AmbientEvent(
                source=self.name,
                kind="idle",
                summary=f"idle={idle_ms}ms",
                payload={"idle_ms": idle_ms},
                privacy=PrivacyTier.CLOUD_REDACTED,
                timestamp=now,
            )
        return None

    def _poll_clipboard(self, now: float) -> AmbientEvent | None:
        if not self._enable_clipboard:
            return None
        with contextlib.suppress(OSError, AttributeError):
            clip = _read_win_clipboard_text()
            if clip:
                digest = hash_text(clip)
                if digest != self._last_clip_hash:
                    self._last_clip_hash = digest
                    preview = redact_text(clip, max_chars=120)
                    return AmbientEvent(
                        source=self.name,
                        kind="clipboard",
                        summary=f"clipboard updated ({digest})",
                        payload={"sha256": digest, "preview": preview},
                        privacy=PrivacyTier.LOCAL_ONLY,
                        timestamp=now,
                    )
        return None

    def _poll_power(self, now: float) -> AmbientEvent | None:
        if not self._enable_power:
            return None
        with contextlib.suppress(OSError, AttributeError):
            src, pct = _read_win_power()
            key = f"{src}:{pct}"
            if key != self._last_power_key:
                self._last_power_key = key
                return AmbientEvent(
                    source=self.name,
                    kind="power",
                    summary=f"power={src}" + (f" {pct}%" if pct is not None else ""),
                    payload={"source": src, "battery_pct": pct},
                    privacy=PrivacyTier.CLOUD_REDACTED,
                    timestamp=now,
                )
        return None

    def poll(self) -> list[AmbientEvent]:
        if not self.is_supported():
            return []
        now = time.time()
        candidates = (
            self._poll_window(now),
            self._poll_idle(now),
            self._poll_clipboard(now),
            self._poll_power(now),
        )
        return [ev for ev in candidates if ev is not None]
