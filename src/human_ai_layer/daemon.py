"""Multi-surface background daemon with loopback HTTP/JSON API (127.0.0.1:8787)."""

from __future__ import annotations

import base64
from collections.abc import Iterator
import contextlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import threading
import time
from typing import Any

from .ambient.audio_ptt import PushToTalkAudioAdapter, _zero_bytearray
from .ambient.hub import AmbientHub
from .config import AppConfig
from .kernel import CognitiveKernel, CommonGroundCompactor
from .models.base import ModelError
from .models.mcp_bridge import McpBridgeDriver
from .models.router import ModelRouter
from .protocol import AgencyLevel, AmbientEvent, IntentSignal, PrivacyTier
from .store import CommonGroundStore
from .surfaces.win_toast import WindowsToastSurface

_LOG = logging.getLogger(__name__)
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


def is_loopback_host(host: str) -> bool:
    """Return True if host is strictly a loopback address."""
    return host.strip().lower() in _LOOPBACK_HOSTS


class HalDaemon:
    """Runs ambient polling + local HTTP/JSON API bridging any surface to any model."""

    def __init__(
        self,
        config: AppConfig,
        router: ModelRouter | None = None,
        hub: AmbientHub | None = None,
        store: CommonGroundStore | None = None,
        compactor: CommonGroundCompactor | None = None,
        surface: WindowsToastSurface | None = None,
    ) -> None:
        self.config = config
        self.store = store if store is not None else CommonGroundStore(config.db_path)
        self.router = router if router is not None else ModelRouter.from_config(config)
        self.hub = hub if hub is not None else AmbientHub.from_config(config)
        self.kernel = CognitiveKernel(router=self.router, store=self.store)
        self.surface = (
            surface if surface is not None else WindowsToastSurface.from_config(config)
        )
        self.compactor = (
            compactor
            if compactor is not None
            else CommonGroundCompactor(
                kernel=self.kernel,
                router=self.router,
                interval_s=config.compact_seconds,
            )
        )
        self.started_at = time.time()
        self._stop = threading.Event()
        self._polling_paused = threading.Event()
        self._poll_thread: threading.Thread | None = None
        self._server: ThreadingHTTPServer | None = None

    @property
    def is_polling_paused(self) -> bool:
        return self._polling_paused.is_set()

    def set_polling_paused(self, paused: bool) -> bool:
        if paused:
            self._polling_paused.set()
        else:
            self._polling_paused.clear()
        return self.is_polling_paused

    def toggle_polling(self) -> bool:
        return self.set_polling_paused(not self.is_polling_paused)

    def poll_once(self) -> int:
        events = self.hub.poll_all()
        accepted = 0
        for ev in events:
            if self.kernel.ingest(ev) is not None:
                accepted += 1
        return accepted

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            if not self._polling_paused.is_set():
                try:
                    self.poll_once()
                except Exception as exc:
                    _LOG.debug("ambient poll error: %s", exc)
            self._stop.wait(self.config.poll_seconds)

    def _health_payload(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "os": self.config.os_name,
            "arch": self.config.machine_arch,
            "uptime_s": round(time.time() - self.started_at, 2),
            "adapters": self.hub.describe(),
            "models": self.router.list_drivers(),
            "compactor_running": self.compactor.is_running,
            "polling_paused": self.is_polling_paused,
            "queued_notifications": self.surface.queue_count,
        }

    def _handle_event_post(self, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        event = AmbientEvent.from_dict(data)
        accepted = self.kernel.ingest(event)
        if accepted is None:
            return HTTPStatus.OK, {"accepted": False, "reason": "blocked_by_privacy"}
        return HTTPStatus.CREATED, {"accepted": True, "event": accepted.to_dict()}

    def _parse_intent_signal(self, data: dict[str, Any]) -> tuple[IntentSignal | None, str | None]:
        prompt = str(data.get("prompt", "")).strip()
        if not prompt:
            return None, "prompt is required"
        try:
            privacy = PrivacyTier(str(data.get("privacy", self.config.default_privacy.value)))
        except ValueError:
            privacy = PrivacyTier.LOCAL_ONLY
        try:
            agency = AgencyLevel(str(data.get("agency_ceiling", AgencyLevel.PROPOSE.value)))
        except ValueError:
            agency = AgencyLevel.PROPOSE
        meta: dict[str, Any] = {}
        if data.get("mcp_tool"):
            meta["mcp_tool"] = str(data["mcp_tool"])
        if isinstance(data.get("mcp_arguments"), dict):
            meta["mcp_arguments"] = dict(data["mcp_arguments"])
        return (
            IntentSignal(
                prompt=prompt,
                surface=str(data.get("surface", "http")),
                urgency=float(data.get("urgency", 0.5)),
                privacy=privacy,
                preferred_model=data.get("preferred_model"),
                agency_ceiling=agency,
                metadata=meta,
            ),
            None,
        )

    def _handle_intent_post(self, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        signal, err = self._parse_intent_signal(data)
        if signal is None:
            return HTTPStatus.BAD_REQUEST, {"error": err or "prompt is required"}
        try:
            delta = self.kernel.handle_intent(signal)
        except ModelError as exc:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(exc)}
        dispatch_res = self.surface.dispatch(delta)
        payload = delta.to_dict()
        payload["surface_status"] = dispatch_res.status
        return HTTPStatus.OK, payload

    def _validate_sse_loopback(self, client_ip: str) -> tuple[int, dict[str, Any]] | None:
        if not is_loopback_host(self.config.host) or not is_loopback_host(client_ip):
            return HTTPStatus.FORBIDDEN, {"error": "SSE streaming is restricted to loopback"}
        return None

    def _prepare_intent_stream(
        self, data: dict[str, Any], client_ip: str
    ) -> tuple[int | None, dict[str, Any] | None, Iterator[tuple[str, dict[str, Any]]] | None]:
        loopback_err = self._validate_sse_loopback(client_ip)
        if loopback_err is not None:
            return loopback_err[0], loopback_err[1], None
        signal, err = self._parse_intent_signal(data)
        if signal is None:
            return HTTPStatus.BAD_REQUEST, {"error": err or "prompt is required"}, None
        try:
            stream_it = self.kernel.stream_intent(
                signal,
                on_complete=lambda d: {"surface_status": self.surface.dispatch(d).status},
            )
        except ModelError as exc:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(exc)}, None
        return None, None, stream_it

    def _ptt_adapter(self) -> PushToTalkAudioAdapter | None:
        adapter = self.hub.get_adapter("audio_ptt")
        return adapter if isinstance(adapter, PushToTalkAudioAdapter) else None

    def _ptt_status_payload(self) -> dict[str, Any]:
        adapter = self._ptt_adapter()
        if adapter is None:
            return {"name": "audio_ptt", "supported": False, "ptt_active": False, "buffer_bytes": 0}
        return adapter.status_dict()

    def _handle_ptt_post(self, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        adapter = self._ptt_adapter()
        if adapter is None:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "audio_ptt adapter unavailable"}
        action = str(data.get("action", "status")).strip().lower()
        if action == "status":
            return HTTPStatus.OK, adapter.status_dict()
        if action == "start":
            return HTTPStatus.OK, adapter.start_ptt()
        if action == "frame":
            raw_b64 = str(data.get("pcm_base64", "")).strip()
            if not raw_b64:
                return HTTPStatus.BAD_REQUEST, {"error": "pcm_base64 is required"}
            tmp_buf = bytearray(base64.b64decode(raw_b64))
            try:
                buf_len = adapter.push_pcm_frame(tmp_buf)
            finally:
                _zero_bytearray(tmp_buf)
            return HTTPStatus.OK, {"ptt_active": adapter.is_ptt_active, "buffer_bytes": buf_len}
        if action == "stop":
            hint = str(data.get("transcript_hint", "")).strip()
            ev = adapter.stop_ptt(transcript_hint=hint)
            self.kernel.ingest(ev)
            out: dict[str, Any] = {
                "ptt_active": adapter.is_ptt_active,
                "buffer_bytes": adapter.buffer_bytes,
                "event": ev.to_dict(),
            }
            if data.get("submit_intent"):
                prompt = str(ev.payload.get("transcript") or ev.summary)
                sig = IntentSignal(prompt=prompt, surface="ptt", urgency=0.75, privacy=PrivacyTier.LOCAL_ONLY)
                try:
                    delta = self.kernel.handle_intent(sig)
                    d_dict = delta.to_dict()
                    d_dict["surface_status"] = self.surface.dispatch(delta).status
                    out["delta"] = d_dict
                except ModelError as exc:
                    out["intent_error"] = str(exc)
            return HTTPStatus.OK, out
        return HTTPStatus.BAD_REQUEST, {"error": "action must be start, frame, stop, or status"}

    def _mcp_tools_payload(self) -> tuple[int, dict[str, Any]]:
        driver = self.router.get_driver("mcp")
        if not isinstance(driver, McpBridgeDriver) or not driver.is_available():
            return HTTPStatus.OK, {"available": False, "tools": []}
        try:
            tools = driver.list_tools()
        except ModelError as exc:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(exc)}
        return HTTPStatus.OK, {"available": True, "tools": tools}

    def _handle_mcp_call_post(self, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        driver = self.router.get_driver("mcp")
        if not isinstance(driver, McpBridgeDriver) or not driver.is_available():
            return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "mcp driver unavailable"}
        tool_name = str(data.get("tool", "")).strip()
        if not tool_name:
            return HTTPStatus.BAD_REQUEST, {"error": "tool is required"}
        args = data.get("arguments")
        if args is not None and not isinstance(args, dict):
            return HTTPStatus.BAD_REQUEST, {"error": "arguments must be an object"}
        try:
            privacy = PrivacyTier(str(data.get("privacy", self.config.default_privacy.value)))
        except ValueError:
            privacy = PrivacyTier.LOCAL_ONLY
        try:
            result = driver.call_tool(tool_name, args or {}, privacy=privacy)
        except ModelError as exc:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(exc)}
        return HTTPStatus.OK, {"tool": tool_name, "result": result}

    def _handle_polling_post(self, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        action = str(data.get("action", "")).strip().lower()
        if action == "pause":
            paused = self.set_polling_paused(True)
        elif action == "resume":
            paused = self.set_polling_paused(False)
        elif action == "toggle":
            paused = self.toggle_polling()
        elif isinstance(data.get("paused"), bool):
            paused = self.set_polling_paused(bool(data["paused"]))
        else:
            return HTTPStatus.BAD_REQUEST, {
                "error": "action must be pause, resume, toggle, or boolean paused"
            }
        return HTTPStatus.OK, {"polling_paused": paused}

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        daemon = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0:
                    return {}
                raw = self.rfile.read(length).decode("utf-8", errors="ignore")
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    raise ValueError("JSON body must be an object.")
                return parsed

            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0]
                if path == "/health":
                    self._send_json(HTTPStatus.OK, daemon._health_payload())
                elif path == "/state":
                    self._send_json(HTTPStatus.OK, daemon.kernel.snapshot().to_dict())
                elif path == "/models":
                    self._send_json(HTTPStatus.OK, {"models": daemon.router.list_drivers()})
                elif path == "/queue":
                    items = daemon.surface.list_queued()
                    self._send_json(HTTPStatus.OK, {"count": len(items), "items": items})
                elif path == "/ptt":
                    self._send_json(HTTPStatus.OK, daemon._ptt_status_payload())
                elif path == "/mcp/tools":
                    code, payload = daemon._mcp_tools_payload()
                    self._send_json(code, payload)
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {path}"})

            def _send_sse_event(self, event_name: str, payload: dict[str, Any]) -> None:
                frame = f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                self.wfile.write(frame.encode("utf-8"))
                self.wfile.flush()

            def _serve_intent_sse(self, data: dict[str, Any]) -> None:
                client_ip = str(self.client_address[0]) if self.client_address else ""
                err_code, err_body, stream_it = daemon._prepare_intent_stream(data, client_ip)
                if err_code is not None or stream_it is None:
                    self._send_json(err_code or HTTPStatus.BAD_REQUEST, err_body or {"error": "stream failed"})
                    return
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    for ev_name, ev_payload in stream_it:
                        self._send_sse_event(ev_name, ev_payload)
                    self._send_sse_event("done", {"status": "complete"})
                except ModelError as exc:
                    self._send_sse_event("error", {"error": str(exc)})

            def do_POST(self) -> None:
                path = self.path.split("?", 1)[0]
                try:
                    data = self._read_json()
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return

                wants_sse = (
                    path == "/intent/stream"
                    or (
                        path == "/intent"
                        and (
                            bool(data.get("stream"))
                            or "text/event-stream" in str(self.headers.get("Accept", "")).lower()
                        )
                    )
                )
                if wants_sse:
                    self._serve_intent_sse(data)
                    return

                if path == "/event":
                    code, payload = daemon._handle_event_post(data)
                elif path == "/intent":
                    code, payload = daemon._handle_intent_post(data)
                elif path == "/polling":
                    code, payload = daemon._handle_polling_post(data)
                elif path == "/ptt":
                    code, payload = daemon._handle_ptt_post(data)
                elif path == "/mcp/call":
                    code, payload = daemon._handle_mcp_call_post(data)
                elif path == "/queue/clear":
                    cleared = daemon.surface.clear_queue()
                    code, payload = HTTPStatus.OK, {"cleared": cleared, "count": daemon.surface.queue_count}
                else:
                    code, payload = HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {path}"}
                self._send_json(code, payload)

        return _Handler

    def start_background(self) -> tuple[str, int]:
        """Start daemon loop + HTTP server in background threads (returns bound host, port)."""
        self.poll_once()
        if self.config.compact_seconds > 0:
            self.compactor.start()
        self._server = ThreadingHTTPServer(
            (self.config.host, self.config.port), self._make_handler()
        )
        host, port = self._server.server_address[0], self._server.server_address[1]
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return str(host), int(port)

    def serve_forever(self) -> None:
        self.poll_once()
        if self.config.compact_seconds > 0:
            self.compactor.start()
        self._server = ThreadingHTTPServer(
            (self.config.host, self.config.port), self._make_handler()
        )
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()
        try:
            with contextlib.suppress(KeyboardInterrupt):
                self._server.serve_forever()
        finally:
            self.stop()

    def stop(self) -> None:
        self._stop.set()
        self.compactor.stop()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._poll_thread is not None:
            self._poll_thread.join(timeout=2.0)
            self._poll_thread = None
        self.kernel.ring.clear()
