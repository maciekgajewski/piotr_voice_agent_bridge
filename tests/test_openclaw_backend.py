"""Openclaw backend: contract suite and fake-HTTP transport tests."""

from __future__ import annotations

import logging
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from contract_suite import (
    BackendContractSuite,
    BackendHarness,
    collect_events,
    sample_utterance,
)
from fake_openclaw import FakeOpenclawServer

from piotr_voice_agent_bridge.backend import (
    BackendError,
    FailureCallback,
    ReplyCallback,
    build_backend,
)
from piotr_voice_agent_bridge.config import AppConfig, OpenclawSettings, Secret
from piotr_voice_agent_bridge.openclaw_backend import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    OPENCLAW_TIMEOUT_S,
    OpenclawBackend,
    messages_from_utterance,
)


def _make_backend(
    on_reply: ReplyCallback,
    on_failure: FailureCallback,
    base_url: str,
    *,
    api_key: Secret | None = None,
    timeout_s: float = OPENCLAW_TIMEOUT_S,
    pending_limit: int = 32,
    clock: object | None = None,
) -> OpenclawBackend:
    kwargs: dict[str, object] = {}
    if clock is not None:
        kwargs["clock"] = clock
    return OpenclawBackend(
        on_reply,
        on_failure,
        base_url=base_url,
        api_key=api_key or Secret("test-openclaw-token"),
        timeout_s=timeout_s,
        pending_limit=pending_limit,
        **kwargs,  # type: ignore[arg-type]
    )


class TestOpenclawContract(BackendContractSuite):
    __test__ = True
    supports_late_reply = False
    adapter_timeout_s = OPENCLAW_TIMEOUT_S

    def make_harness(
        self,
        on_reply: ReplyCallback,
        on_failure: FailureCallback,
        reply_text: str,
        *,
        pending_limit: int = 32,
    ) -> BackendHarness:
        server = FakeOpenclawServer(gate_open=False, auto_reply=None)
        self.reply_text = reply_text
        backend = OpenclawBackend(
            on_reply,
            on_failure,
            base_url=server.url,
            api_key=Secret("test-openclaw-token"),
            timeout_s=OPENCLAW_TIMEOUT_S,
            pending_limit=pending_limit,
            clock=server.clock,
        )
        original = backend.submit
        original_close = backend.close

        def submit(utterance: object) -> None:
            server.expect(utterance.utterance_id, utterance.text)  # type: ignore[attr-defined]
            original(utterance)  # type: ignore[arg-type]

        def close() -> None:
            original_close()
            server.close()

        backend.submit = submit  # type: ignore[method-assign]
        backend.close = close  # type: ignore[method-assign]
        return BackendHarness(
            backend=backend,
            server=server,
            emit_reply=server.emit_reply,
            emit_failure=backend._emit_failure_for_test,
            arm_transport_error=server.arm_error,
        )

    def assert_received_payload(self, harness: BackendHarness, utterance: object) -> None:
        server = harness.server
        assert isinstance(server, FakeOpenclawServer)
        assert len(server.payloads) == 1
        payload = server.payloads[0]
        assert payload["model"] == DEFAULT_MODEL
        assert payload["stream"] is False
        assert payload["messages"] == messages_from_utterance(utterance)  # type: ignore[arg-type]


def test_chat_sends_bearer_and_messages() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)
    backend = _make_backend(on_reply, on_failure, server.url)
    try:
        utterance = sample_utterance()
        backend.submit(utterance)
        server.wait_received(1)
        collected.wait_replies(1)
        assert server.last_authorization == "Bearer test-openclaw-token"
        assert server.payloads[0]["model"] == DEFAULT_MODEL
        assert server.payloads[0]["messages"] == messages_from_utterance(utterance)
        assert collected.replies == [("utt-1", "Tak, słyszę.")]
        assert collected.failures == []
    finally:
        backend.close()
        server.close()


def test_non_200_is_refused_via_on_failure() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)
    server.fixed_status = 503
    backend = _make_backend(on_reply, on_failure, server.url)
    try:
        backend.submit(sample_utterance("utt-refused"))
        collected.wait_failures(1)
        assert collected.failures == [("utt-refused", "refused")]
        assert collected.replies == []
    finally:
        backend.close()
        server.close()


def test_slow_response_is_timeout() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=False, auto_reply=None, gate_timeout_s=5.0)
    backend = _make_backend(on_reply, on_failure, server.url, timeout_s=0.2)
    try:
        backend.submit(sample_utterance("utt-timeout"))
        collected.wait_failures(1, timeout_s=2.0)
        assert collected.failures == [("utt-timeout", "timeout")]
        assert collected.replies == []
        assert server.received == []
    finally:
        backend.close()
        server.close()


def test_malformed_response_is_unreachable(caplog: pytest.LogCaptureFixture) -> None:
    ready = threading.Event()
    port: list[int] = []
    unhandled: list[BaseException] = []
    previous_hook = threading.excepthook

    def hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_value is not None:
            unhandled.append(args.exc_value)
        previous_hook(args)

    def serve() -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        bound = int(sock.getsockname()[1])
        if bound == 18789:
            sock.close()
            raise RuntimeError("malformed-response test must not bind port 18789")
        sock.listen(1)
        port.append(bound)
        ready.set()
        try:
            sock.settimeout(2.0)
            conn, _addr = sock.accept()
            try:
                conn.settimeout(2.0)
                conn.recv(65536)
                conn.sendall(b"garbage\r\n\r\n")
            finally:
                conn.close()
        finally:
            sock.close()

    threading.excepthook = hook
    try:
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        assert ready.wait(timeout=1.0)
        on_reply, on_failure, collected = collect_events()
        backend = _make_backend(
            on_reply,
            on_failure,
            f"http://127.0.0.1:{port[0]}/v1/chat/completions",
            pending_limit=1,
        )
        try:
            with caplog.at_level(logging.INFO, logger="piotr_voice_agent_bridge.openclaw_backend"):
                backend.submit(sample_utterance("utt-malformed"))
                collected.wait_failures(1, timeout_s=2.0)
            assert collected.failures == [("utt-malformed", "unreachable")]
            assert collected.replies == []
            log_text = caplog.text
            assert "garbage" not in log_text
            assert "test-openclaw-token" not in log_text
            assert "Bearer" not in log_text
            backend.submit(sample_utterance("utt-after"))
            assert unhandled == []
        finally:
            backend.close()
            thread.join(timeout=1.0)
    finally:
        threading.excepthook = previous_hook


def test_oversize_reply_is_refused() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)
    server.oversize_length = 65536 + 1
    backend = _make_backend(on_reply, on_failure, server.url)
    try:
        backend.submit(sample_utterance("utt-oversize"))
        collected.wait_failures(1)
        assert collected.failures == [("utt-oversize", "refused")]
        assert collected.replies == []
    finally:
        backend.close()
        server.close()


def test_rejects_non_loopback_base_url() -> None:
    on_reply, on_failure, _collected = collect_events()
    with pytest.raises(ValueError, match="loopback"):
        OpenclawBackend(
            on_reply,
            on_failure,
            base_url="http://10.0.0.1:18789/v1/chat/completions",
            api_key=Secret("test-openclaw-token"),
        )


def test_production_timeout_default_is_85_seconds() -> None:
    assert OPENCLAW_TIMEOUT_S == 85.0
    assert DEFAULT_BASE_URL == "http://127.0.0.1:18789/v1/chat/completions"
    on_reply, on_failure, _collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)
    backend = _make_backend(on_reply, on_failure, server.url)
    try:
        assert backend._timeout_s == 85.0
    finally:
        backend.close()
        server.close()


def test_proxy_env_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    sink = _ProxySink()
    thread = threading.Thread(target=sink.serve_forever, daemon=True)
    thread.start()
    sink_host, sink_port = sink.server_address[:2]
    proxy = f"http://{sink_host}:{int(sink_port)}"
    monkeypatch.setenv("HTTP_PROXY", proxy)
    monkeypatch.setenv("http_proxy", proxy)
    monkeypatch.setenv("HTTPS_PROXY", proxy)
    monkeypatch.setenv("https_proxy", proxy)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)
    backend = _make_backend(on_reply, on_failure, server.url)
    try:
        backend.submit(sample_utterance())
        server.wait_received(1)
        collected.wait_replies(1)
        assert sink.reached is False
        assert collected.failures == []
    finally:
        backend.close()
        server.close()
        sink.shutdown()
        sink.server_close()
        thread.join(timeout=1.0)


def test_redirect_is_not_followed() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)
    sink = _ProxySink()
    thread = threading.Thread(target=sink.serve_forever, daemon=True)
    thread.start()
    sink_host, sink_port = sink.server_address[:2]
    server.redirect_target = f"http://{sink_host}:{int(sink_port)}/captured"
    backend = _make_backend(on_reply, on_failure, server.url)
    try:
        backend.submit(sample_utterance("utt-redirect"))
        collected.wait_failures(1)
        assert collected.failures == [("utt-redirect", "refused")]
        assert collected.replies == []
        assert sink.reached is False
    finally:
        backend.close()
        server.close()
        sink.shutdown()
        sink.server_close()
        thread.join(timeout=1.0)


def test_build_backend_selects_openclaw() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)
    config = AppConfig(
        backend="openclaw",
        openclaw=OpenclawSettings(
            base_url=server.url,
            model=DEFAULT_MODEL,
            timeout_seconds=OPENCLAW_TIMEOUT_S,
            api_key=Secret("test-openclaw-token"),
        ),
    )
    backend = build_backend(config, on_reply, on_failure)
    try:
        assert isinstance(backend, OpenclawBackend)
        backend.submit(sample_utterance())
        server.wait_received(1)
        collected.wait_replies(1)
        assert collected.failures == []
    finally:
        backend.close()
        server.close()


def test_submit_after_close_raises() -> None:
    on_reply, on_failure, _collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)
    backend = _make_backend(on_reply, on_failure, server.url)
    try:
        backend.close()
        try:
            backend.submit(sample_utterance())
        except BackendError:
            pass
        else:
            raise AssertionError("submit after close must raise BackendError")
    finally:
        server.close()


class _ProxySink(ThreadingHTTPServer):
    def __init__(self) -> None:
        self.reached = False
        super().__init__(("127.0.0.1", 0), _SinkHandler)
        self.timeout = 0.5


class _SinkHandler(BaseHTTPRequestHandler):
    server: _ProxySink  # type: ignore[assignment]

    def log_message(self, format: str, *args: object) -> None:
        del format, args

    def handle(self) -> None:
        self.server.reached = True
        super().handle()

    def do_GET(self) -> None:  # noqa: N802
        self._send()

    def do_POST(self) -> None:  # noqa: N802
        self._send()

    def _send(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()
