"""Fake openclaw chat-completions HTTP server on an ephemeral loopback port."""

from __future__ import annotations

import json
import threading
from collections import deque
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from piotr_voice_agent_bridge.testing import FakeServer
from piotr_voice_agent_bridge.utterance import HistoryTurn, Utterance


def chat_completions_body(text: str) -> bytes:
    return json.dumps(
        {"choices": [{"message": {"role": "assistant", "content": text}}]},
        ensure_ascii=False,
    ).encode("utf-8")


def large_completion_body(min_size: int = 70_000) -> bytes:
    """An otherwise-valid chat-completions body of at least ``min_size`` bytes."""
    overhead = len(chat_completions_body(""))
    pad = max(min_size - overhead, 1)
    body = chat_completions_body("x" * pad)
    if len(body) < min_size:
        body = chat_completions_body("x" * (pad + (min_size - len(body))))
    return body


class _Hold:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.status: int = 200
        self.body: bytes = b"{}"


class FakeOpenclawServer(FakeServer):
    """HTTP stand-in for openclaw ``/v1/chat/completions``.

    Binds ``127.0.0.1`` with port 0 (ephemeral). Never binds port 18789.
    """

    def __init__(
        self,
        *,
        gate_open: bool = True,
        gate_timeout_s: float = 5.0,
        auto_reply: str | None = "Tak, słyszę.",
    ) -> None:
        super().__init__(gate_open=gate_open, gate_timeout_s=gate_timeout_s)
        self.auto_reply = auto_reply
        self.reply_by_model: Callable[[dict[str, object]], tuple[int, bytes]] | None = None
        self.redirect_target: str | None = None
        self.fixed_status: int | None = None
        self.fixed_body: bytes | None = None
        self.chunked_body: bytes | None = None
        self.payloads: list[dict[str, object]] = []
        self._expected_ids: deque[str] = deque()
        self._ids_by_text: dict[str, deque[str]] = {}
        self._holds: dict[str, _Hold] = {}
        self._last_authorization = ""
        self._http = _OpenclawHttpServer(self)
        host, port = self._http.server_address[:2]
        if int(port) == 18789:
            self._http.server_close()
            raise RuntimeError("fake openclaw must not bind port 18789")
        self._thread = threading.Thread(
            target=self._http.serve_forever, name="fake-openclaw", daemon=True
        )
        self._thread.start()
        self.url = f"http://{host}:{int(port)}/v1/chat/completions"

    @property
    def last_authorization(self) -> str:
        with self._lock:
            return self._last_authorization

    def expect(self, utterance_id: str, text: str | None = None) -> None:
        with self._lock:
            if text is not None:
                self._ids_by_text.setdefault(text, deque()).append(utterance_id)
            else:
                self._expected_ids.append(utterance_id)

    def complete(self, utterance_id: str, status: int, body: bytes) -> None:
        with self._lock:
            hold = self._holds.get(utterance_id)
            if hold is None:
                hold = _Hold()
                self._holds[utterance_id] = hold
            hold.status = status
            hold.body = body
            hold.event.set()

    def emit_reply(self, utterance_id: str, text: str) -> None:
        self.complete(utterance_id, 200, chat_completions_body(text))

    def close(self) -> None:
        self.gate.shutdown()
        with self._lock:
            holds = list(self._holds.values())
        for hold in holds:
            hold.event.set()
        self._http.shutdown()
        self._http.server_close()
        self._thread.join(timeout=1.0)


class _OpenclawHttpServer(ThreadingHTTPServer):
    def __init__(self, fake: FakeOpenclawServer) -> None:
        self.fake = fake
        super().__init__(("127.0.0.1", 0), _OpenclawHandler)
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


class _OpenclawHandler(BaseHTTPRequestHandler):
    server: _OpenclawHttpServer  # type: ignore[assignment]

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
            if not isinstance(payload, dict):
                raise ValueError("payload")
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            self._send(400, b"{}")
            return
        authorization = self.headers.get("Authorization", "")
        stub = _utterance_from_payload(payload)
        with fake._lock:
            queued = fake._ids_by_text.get(stub.text)
            if queued:
                utterance_id = queued.popleft()
            elif fake._expected_ids:
                utterance_id = fake._expected_ids.popleft()
            else:
                utterance_id = stub.utterance_id
        result = fake.accept(stub)
        if result != "opened":
            return
        with fake._lock:
            fake._last_authorization = authorization
            fake.payloads.append(payload)
            fake.received.append(stub)
            chunked_body = fake.chunked_body
            fixed_status = fake.fixed_status
            fixed_body = fake.fixed_body
            auto_reply = fake.auto_reply
            fake.fixed_status = None
            fake.fixed_body = None
            fake.chunked_body = None
            hold = fake._holds.get(utterance_id)
            if hold is None:
                hold = _Hold()
                fake._holds[utterance_id] = hold
        # record_received already appended above under the lock to keep
        # payloads and received in sync; FakeServer.record_received would lock again.
        if chunked_body is not None:
            self._send_chunked(chunked_body)
            return
        if fixed_status is not None:
            self._send(fixed_status, fixed_body if fixed_body is not None else b"{}")
            return
        if fake.reply_by_model is not None:
            cb_status, cb_body = fake.reply_by_model(payload)
            self._send(cb_status, cb_body)
            return
        if auto_reply is not None:
            self._send(200, chat_completions_body(auto_reply))
            return
        if not hold.event.wait(timeout=90.0):
            return
        self._send(hold.status, hold.body)

    def _send(self, status: int, body: bytes) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            return

    def _send_chunked(self, body: bytes) -> None:
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            step = 4096
            for start in range(0, len(body), step):
                chunk = body[start : start + step]
                header = f"{len(chunk):X}\r\n".encode("ascii")
                self.wfile.write(header + chunk + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            return


def _utterance_from_payload(payload: dict[str, object]) -> Utterance:
    messages = payload.get("messages")
    text = "Cześć."
    history: list[HistoryTurn] = []
    if isinstance(messages, list):
        turns = [m for m in messages if isinstance(m, dict) and m.get("role") != "system"]
        if turns:
            last = turns[-1]
            if isinstance(last.get("content"), str) and last["content"]:
                text = last["content"]
            for item in turns[:-1]:
                role = item.get("role")
                content = item.get("content")
                if role in {"user", "assistant"} and isinstance(content, str) and content:
                    history.append(HistoryTurn(role=role, text=content))
    return Utterance(
        utterance_id="anonymous",
        satellite="test",
        area="test",
        text=text,
        speaker=None,
        follow_up=False,
        history=tuple(history),
    )
