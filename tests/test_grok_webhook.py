"""Grok webhook backend: contract suite and /reply, auth, timeout tests."""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from contract_suite import (
    BackendContractSuite,
    BackendHarness,
    collect_events,
    sample_utterance,
)
from fake_webhook import FakeWebhookServer

from piotr_voice_agent_bridge.backend import (
    BackendError,
    FailureCallback,
    ReplyCallback,
    build_backend,
)
from piotr_voice_agent_bridge.config import AppConfig, GrokWebhookSettings, Secret
from piotr_voice_agent_bridge.grok_webhook import (
    _MAX_REPLY_BODY,
    PENDING_TTL_S,
    REPLY_HOST,
    REPLY_PORT,
    WEBHOOK_TIMEOUT_S,
    GrokWebhookBackend,
    utterance_payload,
)


def _post_reply(url: str, utterance_id: str, text: str) -> int:
    body = json.dumps({"utterance_id": utterance_id, "text": text}).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, method="POST", headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=1.0) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except OSError:
        return -1


def _make_backend(
    on_reply: ReplyCallback,
    on_failure: FailureCallback,
    webhook_url: str,
    *,
    api_key: Secret | None = None,
    timeout_s: float = WEBHOOK_TIMEOUT_S,
    pending_limit: int = 32,
    pending_ttl_s: float = PENDING_TTL_S,
) -> GrokWebhookBackend:
    return GrokWebhookBackend(
        on_reply,
        on_failure,
        webhook_url=webhook_url,
        api_key=api_key or Secret("test-webhook-key"),
        reply_host=REPLY_HOST,
        reply_port=0,
        timeout_s=timeout_s,
        pending_limit=pending_limit,
        pending_ttl_s=pending_ttl_s,
    )


class TestGrokWebhookContract(BackendContractSuite):
    __test__ = True

    def make_harness(
        self,
        on_reply: ReplyCallback,
        on_failure: FailureCallback,
        reply_text: str,
        *,
        pending_limit: int = 32,
    ) -> BackendHarness:
        del reply_text
        server = FakeWebhookServer(gate_open=False)
        backend = _make_backend(on_reply, on_failure, server.url, pending_limit=pending_limit)

        def emit_reply(utterance_id: str, text: str) -> None:
            _post_reply(backend.reply_url, utterance_id, text)

        return BackendHarness(
            backend=backend,
            server=server,
            emit_reply=emit_reply,
            emit_failure=backend._emit_failure_for_test,
            arm_transport_error=server.arm_error,
        )


def test_webhook_sends_bearer_and_utterance_fields() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeWebhookServer(gate_open=True)
    backend = _make_backend(on_reply, on_failure, server.url)
    try:
        utterance = sample_utterance()
        backend.submit(utterance)
        server.wait_received(1)
        assert server.received[0] == utterance
        assert server.last_authorization == "Bearer test-webhook-key"
        assert collected.failures == []
    finally:
        backend.close()
        server.close()


def test_non_200_is_refused_via_on_failure() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeWebhookServer(gate_open=True)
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


def test_webhook_timeout_is_reported() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeWebhookServer(gate_open=False, gate_timeout_s=5.0)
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


def test_reply_correlates_by_utterance_id() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeWebhookServer(gate_open=True)
    backend = _make_backend(on_reply, on_failure, server.url)
    try:
        backend.submit(sample_utterance("utt-1", text="Pierwsza."))
        backend.submit(sample_utterance("utt-2", text="Druga."))
        server.wait_received(2)
        status = _post_reply(backend.reply_url, "utt-2", "Druga odpowiedź.")
        assert status == 200
        collected.wait_replies(1)
        assert collected.replies == [("utt-2", "Druga odpowiedź.")]
        status = _post_reply(backend.reply_url, "utt-1", "Tak.")
        assert status == 200
        collected.wait_replies(2)
        assert collected.replies == [("utt-2", "Druga odpowiedź."), ("utt-1", "Tak.")]
    finally:
        backend.close()
        server.close()


def test_reply_binds_127_0_0_1_only() -> None:
    on_reply, on_failure, _collected = collect_events()
    server = FakeWebhookServer(gate_open=True)
    backend = _make_backend(on_reply, on_failure, server.url)
    try:
        host, port = backend.reply_address
        assert host == "127.0.0.1"
        assert port != 0
        with socket.create_connection(("127.0.0.1", port), timeout=1.0):
            pass
    finally:
        backend.close()
        server.close()
    assert REPLY_HOST == "127.0.0.1"
    assert REPLY_PORT == 8752


def test_reply_rejects_malformed_bodies() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeWebhookServer(gate_open=True)
    backend = _make_backend(on_reply, on_failure, server.url)
    try:

        def post_raw(raw: bytes) -> int:
            request = urllib.request.Request(backend.reply_url, data=raw, method="POST")
            try:
                with urllib.request.urlopen(request, timeout=1.0) as response:
                    return int(response.status)
            except urllib.error.HTTPError as exc:
                return int(exc.code)

        assert post_raw(b"not-json") == 400
        assert post_raw(b'{"text": "Tak."}') == 400
        assert post_raw(b'{"utterance_id": "utt-1"}') == 400
        assert post_raw(b'{"utterance_id": "utt-1", "text": ""}') == 400
        get = urllib.request.Request(backend.reply_url, method="GET")
        try:
            with urllib.request.urlopen(get, timeout=1.0):
                raise AssertionError("GET /reply must not succeed")
        except urllib.error.HTTPError as exc:
            assert exc.code == 405
        collected.wait_quiet()
        assert collected.replies == []
    finally:
        backend.close()
        server.close()


def test_secret_is_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    on_reply, on_failure, collected = collect_events()
    server = FakeWebhookServer(gate_open=True)
    secret = Secret("super-secret-webhook-key")
    backend = _make_backend(on_reply, on_failure, server.url, api_key=secret)
    try:
        backend.submit(sample_utterance())
        server.wait_received(1)
        _post_reply(backend.reply_url, "utt-1", "Tak.")
        collected.wait_replies(1)
    finally:
        backend.close()
        server.close()
    text = caplog.text
    assert "super-secret-webhook-key" not in text
    assert "super-secret-webhook-key" not in str(secret)
    assert "super-secret-webhook-key" not in repr(secret)


def test_proxy_env_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeWebhookServer(gate_open=True)
    # A proxy that would swallow the request if honouring env vars.
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    backend = _make_backend(on_reply, on_failure, server.url)
    try:
        backend.submit(sample_utterance())
        server.wait_received(1)
        assert collected.failures == []
        assert server.last_authorization == "Bearer test-webhook-key"
    finally:
        backend.close()
        server.close()


def test_redirect_is_not_followed() -> None:
    reached = threading.Event()

    class Sink(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            del format, args

        def handle(self) -> None:
            # Any method (urllib may turn a followed POST 302 into GET).
            reached.set()
            super().handle()

        def do_POST(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    sink = HTTPServer(("127.0.0.1", 0), Sink)
    sink_thread = threading.Thread(target=sink.serve_forever, daemon=True)
    sink_thread.start()
    sink_host, sink_port = sink.server_address[:2]
    sink_url = f"http://{sink_host}:{int(sink_port)}/stolen"
    on_reply, on_failure, collected = collect_events()
    server = FakeWebhookServer(gate_open=True)
    server.redirect_target = sink_url
    backend = _make_backend(on_reply, on_failure, server.url)
    try:
        backend.submit(sample_utterance("utt-redirect"))
        collected.wait_failures(1)
        assert collected.failures == [("utt-redirect", "refused")]
        time.sleep(0.1)
        assert not reached.is_set()
    finally:
        backend.close()
        server.close()
        sink.shutdown()
        sink.server_close()
        sink_thread.join(timeout=1.0)


def test_build_backend_selects_grok_webhook() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeWebhookServer(gate_open=True)
    config = AppConfig(
        backend="grok_webhook",
        grok_webhook=GrokWebhookSettings(
            webhook_url=server.url, api_key=Secret("test-webhook-key")
        ),
    )
    backend = build_backend(config, on_reply, on_failure, grok_reply_port=0)
    try:
        assert isinstance(backend, GrokWebhookBackend)
        host, port = backend.reply_address
        assert host == "127.0.0.1"
        assert port > 0
        backend.submit(sample_utterance())
        server.wait_received(1)
        assert collected.failures == []
    finally:
        backend.close()
        server.close()


def test_utterance_payload_has_section_two_fields() -> None:
    utterance = sample_utterance()
    payload = utterance_payload(utterance)
    assert payload == {
        "utterance_id": "utt-1",
        "satellite": "kitchen",
        "area": "kitchen",
        "text": "Cześć.",
        "speaker": "Piotr",
        "follow_up": False,
        "history": [{"role": "user", "text": "Poprzednia tura."}],
    }


def test_submit_after_close_raises() -> None:
    on_reply, on_failure, _collected = collect_events()
    server = FakeWebhookServer(gate_open=True)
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


def test_unanswered_run_releases_pending_slot() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeWebhookServer(gate_open=True)
    backend = _make_backend(on_reply, on_failure, server.url, pending_limit=1, pending_ttl_s=0.2)
    try:
        backend.submit(sample_utterance("utt-1"))
        server.wait_received(1)
        try:
            backend.submit(sample_utterance("utt-2"))
        except BackendError:
            pass
        else:
            raise AssertionError("the unanswered 200 must occupy the only slot")
        time.sleep(0.35)
        backend.submit(sample_utterance("utt-2"))
        server.wait_received(2)
        status = _post_reply(backend.reply_url, "utt-1", "Późno.")
        assert status == 200
        collected.wait_replies(1)
        assert collected.replies == [("utt-1", "Późno.")]
    finally:
        backend.close()
        server.close()


def test_early_reply_does_not_leak_a_slot() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeWebhookServer(gate_open=True)
    backend = _make_backend(on_reply, on_failure, server.url, pending_limit=1)
    passed = threading.Event()
    allow = threading.Event()

    def pause() -> None:
        passed.set()
        if not allow.wait(timeout=1.0):
            raise AssertionError("early reply did not resume the POST worker")

    backend._after_accept = pause
    try:
        backend.submit(sample_utterance("utt-1"))
        server.wait_received(1)
        assert passed.wait(timeout=1.0)
        assert _post_reply(backend.reply_url, "utt-1", "Tak.") == 200
        collected.wait_replies(1)
        assert collected.replies == [("utt-1", "Tak.")]
        allow.set()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            with backend._lock:
                in_transit = "utt-1" in backend._in_transit
            if not in_transit:
                break
            time.sleep(0.01)
        else:
            raise AssertionError("POST worker did not finish after the early reply")
        assert collected.failures == []
        backend.submit(sample_utterance("utt-2"))
        server.wait_received(2)
    finally:
        allow.set()
        backend.close()
        server.close()


def test_malformed_webhook_response_is_unreachable() -> None:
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
        sock.listen(1)
        port.append(int(sock.getsockname()[1]))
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
            f"http://127.0.0.1:{port[0]}/webhook",
            pending_limit=1,
        )
        try:
            backend.submit(sample_utterance("utt-malformed"))
            collected.wait_failures(1, timeout_s=2.0)
            assert collected.failures == [("utt-malformed", "unreachable")]
            assert collected.replies == []
            # The in-transit slot must have been released.
            backend.submit(sample_utterance("utt-after"))
            assert unhandled == []
        finally:
            backend.close()
            thread.join(timeout=1.0)
    finally:
        threading.excepthook = previous_hook


def test_reply_rejects_non_loopback_bind_host() -> None:
    on_reply, on_failure, _collected = collect_events()
    with pytest.raises(ValueError, match="127.0.0.1"):
        GrokWebhookBackend(
            on_reply,
            on_failure,
            webhook_url="http://127.0.0.1:9/webhook",
            api_key=Secret("test-webhook-key"),
            reply_host="0.0.0.0",
            reply_port=0,
        )


def test_reply_rejects_oversize_body() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeWebhookServer(gate_open=True)
    backend = _make_backend(on_reply, on_failure, server.url)
    try:
        host, port = backend.reply_address
        payload = b'{"utterance_id":"utt-1","text":"Tak."}'
        request = (
            b"POST /reply HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            + f"Content-Length: {_MAX_REPLY_BODY + 1}\r\n".encode()
            + b"Content-Type: application/json\r\n"
            + b"\r\n"
            + payload
        )
        with socket.create_connection((host, port), timeout=1.0) as sock:
            sock.sendall(request)
            sock.shutdown(socket.SHUT_WR)
            response = sock.recv(1024)
        assert b"413" in response.split(b"\r\n", 1)[0]
        collected.wait_quiet()
        assert collected.replies == []
    finally:
        backend.close()
        server.close()


def test_pending_ttl_default_is_120_seconds() -> None:
    assert PENDING_TTL_S == 120.0
    on_reply, on_failure, _collected = collect_events()
    server = FakeWebhookServer(gate_open=True)
    backend = _make_backend(on_reply, on_failure, server.url)
    try:
        assert backend._pending_ttl_s == 120.0
        assert backend._pending_ttl_s == PENDING_TTL_S
    finally:
        backend.close()
        server.close()
