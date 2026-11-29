"""Fake Grok webhook HTTP server on an ephemeral loopback port."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from piotr_voice_agent_bridge.grok_webhook import payload_to_utterance
from piotr_voice_agent_bridge.testing import FakeServer


class FakeWebhookServer(FakeServer):
    """HTTP stand-in for the Grok webhook. Payloads are recorded as utterances."""

    def __init__(self, *, gate_open: bool = True, gate_timeout_s: float = 5.0) -> None:
        super().__init__(gate_open=gate_open, gate_timeout_s=gate_timeout_s)
        self._http = _WebhookHttpServer(self)
        self._thread = threading.Thread(
            target=self._http.serve_forever, name="fake-webhook", daemon=True
        )
        self._thread.start()
        host, port = self._http.server_address[:2]
        self.url = f"http://{host}:{int(port)}/webhook"
        self.redirect_target: str | None = None
        self.fixed_status: int | None = None
        self._last_authorization = ""

    @property
    def last_authorization(self) -> str:
        with self._lock:
            return self._last_authorization

    def close(self) -> None:
        self.gate.shutdown()
        self._http.shutdown()
        self._http.server_close()
        self._thread.join(timeout=1.0)


class _WebhookHttpServer(ThreadingHTTPServer):
    def __init__(self, fake: FakeWebhookServer) -> None:
        self.fake = fake
        super().__init__(("127.0.0.1", 0), _WebhookHandler)
        self.timeout = 0.5

    def get_request(self) -> tuple[Any, Any]:
        sock, addr = super().get_request()
        with self.fake._lock:
            armed = self.fake._armed_error
            if armed == "unreachable":
                self.fake._armed_error = None
                sock.close()
                raise OSError("armed unreachable")
        return sock, addr

    def handle_error(self, request: object, client_address: object) -> None:
        del request, client_address


class _WebhookHandler(BaseHTTPRequestHandler):
    server: _WebhookHttpServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: object) -> None:
        del format, args

    def do_POST(self) -> None:  # noqa: N802
        fake = self.server.fake
        if fake.redirect_target is not None:
            target, fake.redirect_target = fake.redirect_target, None
            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        length_header = self.headers.get("Content-Length", "0")
        try:
            length = int(length_header)
        except ValueError:
            self._send(400, b"{}")
            return
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
            utterance = payload_to_utterance(payload)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError, KeyError):
            self._send(400, b"{}")
            return
        authorization = self.headers.get("Authorization", "")
        self._authorization = authorization
        result = fake.accept(utterance)
        if result != "opened":
            return
        with fake._lock:
            fake._last_authorization = authorization
            status = fake.fixed_status if fake.fixed_status is not None else 200
            fake.fixed_status = None
        fake.record_received(utterance)
        self._send(status, b"{}")

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
