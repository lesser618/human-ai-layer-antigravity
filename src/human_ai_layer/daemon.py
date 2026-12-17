"""Multi-surface background daemon with loopback HTTP/JSON API (127.0.0.1:8787)."""

from __future__ import annotations

import contextlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import threading
import time
from typing import Any

from .ambient.hub import AmbientHub
from .config import AppConfig
from .kernel import CognitiveKernel, CommonGroundCompactor
from .models.base import ModelError
from .models.router import ModelRouter
from .protocol import AgencyLevel, AmbientEvent, IntentSignal, PrivacyTier
from .store import CommonGroundStore
from .surfaces.win_toast import WindowsToastSurface

_LOG = logging.getLogger(__name__)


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

    def _handle_intent_post(self, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        prompt = str(data.get("prompt", "")).strip()
        if not prompt:
            return HTTPStatus.BAD_REQUEST, {"error": "prompt is required"}
        try:
            privacy = PrivacyTier(str(data.get("privacy", self.config.default_privacy.value)))
        except ValueError:
            privacy = PrivacyTier.LOCAL_ONLY
        try:
            agency = AgencyLevel(str(data.get("agency_ceiling", AgencyLevel.PROPOSE.value)))
        except ValueError:
            agency = AgencyLevel.PROPOSE
        signal = IntentSignal(
            prompt=prompt,
            surface=str(data.get("surface", "http")),
            urgency=float(data.get("urgency", 0.5)),
            privacy=privacy,
            preferred_model=data.get("preferred_model"),
            agency_ceiling=agency,
        )
        try:
            delta = self.kernel.handle_intent(signal)
        except ModelError as exc:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(exc)}
        dispatch_res = self.surface.dispatch(delta)
        payload = delta.to_dict()
        payload["surface_status"] = dispatch_res.status
        return HTTPStatus.OK, payload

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
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {path}"})

            def do_POST(self) -> None:
                path = self.path.split("?", 1)[0]
                try:
                    data = self._read_json()
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return

                if path == "/event":
                    code, payload = daemon._handle_event_post(data)
                elif path == "/intent":
                    code, payload = daemon._handle_intent_post(data)
                elif path == "/polling":
                    code, payload = daemon._handle_polling_post(data)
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
