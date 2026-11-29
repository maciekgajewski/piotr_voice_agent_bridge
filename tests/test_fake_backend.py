import threading
import time

from contract_suite import (
    DEFAULT_REPLY_TEXT,
    BackendContractSuite,
    BackendHarness,
    collect_events,
    make_fake_harness,
    sample_utterance,
)

from piotr_voice_agent_bridge.backend import (
    BackendError,
    BackendRefused,
    FailureCallback,
    FailureKind,
    FakeBackend,
    ReplyCallback,
    build_backend,
)
from piotr_voice_agent_bridge.config import AppConfig
from piotr_voice_agent_bridge.testing import FakeServer
from piotr_voice_agent_bridge.utterance import Utterance


class TestFakeBackendContract(BackendContractSuite):
    __test__ = True

    def make_harness(
        self,
        on_reply: ReplyCallback,
        on_failure: FailureCallback,
        reply_text: str,
        *,
        pending_limit: int = 32,
    ) -> BackendHarness:
        return make_fake_harness(on_reply, on_failure, reply_text, pending_limit=pending_limit)


class TestFakeBackendTimeoutContract(BackendContractSuite):
    """Variant that expires like the planned openclaw adapter."""

    __test__ = True
    supports_late_reply = False
    adapter_timeout_s = 85.0

    def make_harness(
        self,
        on_reply: ReplyCallback,
        on_failure: FailureCallback,
        reply_text: str,
        *,
        pending_limit: int = 32,
    ) -> BackendHarness:
        timeout_s = self.adapter_timeout_s
        assert timeout_s is not None
        server = FakeServer(gate_open=False, gate_timeout_s=timeout_s)
        backend = FakeBackend(
            on_reply,
            on_failure,
            reply_text=reply_text,
            server=server,
            pending_limit=pending_limit,
            request_timeout_s=timeout_s,
        )
        return BackendHarness(
            backend=backend,
            server=backend.server,
            emit_reply=backend.emit_reply,
            emit_failure=backend.emit_failure,
            arm_transport_error=backend.server.arm_error,
        )


def test_build_backend_selects_fake() -> None:
    on_reply, on_failure, collected = collect_events()
    backend = build_backend(AppConfig(backend="fake"), on_reply, on_failure)
    assert isinstance(backend, FakeBackend)
    backend.submit(sample_utterance())
    backend.server.wait_received(1)
    backend.emit_replies()
    assert collected.replies == [("utt-1", "Tak.")]


def test_build_backend_grok_and_openclaw_are_deferred() -> None:
    on_reply, on_failure, _collected = collect_events()
    try:
        build_backend(AppConfig(backend="grok_webhook"), on_reply, on_failure)
    except NotImplementedError:
        pass
    else:
        raise AssertionError("grok_webhook must be deferred")
    try:
        build_backend(AppConfig(backend="openclaw"), on_reply, on_failure)
    except NotImplementedError:
        pass
    else:
        raise AssertionError("openclaw must be deferred")


def test_submitted_alias_is_the_server_payload() -> None:
    on_reply, on_failure, _collected = collect_events()
    backend = FakeBackend(on_reply, on_failure, reply_text=DEFAULT_REPLY_TEXT)
    utterance = sample_utterance()
    backend.submit(utterance)
    assert backend.submitted is backend.server.received
    backend.server.gate.open()
    backend.server.wait_received(1)
    assert backend.submitted == [utterance]
    backend.close()


def test_emit_replies_respects_after_s() -> None:
    on_reply, on_failure, collected = collect_events()
    backend = FakeBackend(on_reply, on_failure, reply_text=DEFAULT_REPLY_TEXT)
    backend.submit(sample_utterance())
    backend.server.wait_received(1)
    backend.emit_replies(after_s=91)
    assert backend.server.clock.now == 91
    assert collected.replies == [("utt-1", DEFAULT_REPLY_TEXT)]
    backend.close()


def test_close_then_submit_raises() -> None:
    on_reply, on_failure, _collected = collect_events()
    backend = FakeBackend(on_reply, on_failure)
    backend.close()
    try:
        backend.submit(sample_utterance())
    except BackendError as exc:
        assert "closed" in str(exc)
    else:
        raise AssertionError("expected BackendError")


def test_utterance_rejects_empty_text() -> None:
    try:
        Utterance(
            utterance_id="utt-1",
            satellite="sat",
            area="study",
            text="",
            speaker=None,
            follow_up=False,
            history=(),
        )
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_emit_replies_stops_if_a_callback_closes() -> None:
    delivered: list[str] = []
    holder: dict[str, FakeBackend] = {}

    def on_reply(utterance_id: str, text: str) -> None:
        delivered.append(utterance_id)
        holder["backend"].close()

    def on_failure(utterance_id: str, kind: FailureKind) -> None:
        del utterance_id, kind

    backend = FakeBackend(on_reply, on_failure)
    holder["backend"] = backend
    backend.submit(sample_utterance("utt-1"))
    backend.submit(sample_utterance("utt-2"))
    backend.server.wait_received(2)
    backend.emit_replies()
    assert len(delivered) == 1


def test_pending_limit_includes_in_flight_flush() -> None:
    on_reply, on_failure, _collected = collect_events()
    started = threading.Event()
    release = threading.Event()

    def pause() -> None:
        started.set()
        release.wait(timeout=2)

    backend = FakeBackend(on_reply, on_failure, pending_limit=1)
    backend._before_callback = pause
    backend.submit(sample_utterance("utt-1"))
    backend.server.wait_received(1)
    thread = threading.Thread(target=lambda: backend.emit_reply("utt-1", "x"), daemon=True)
    thread.start()
    assert started.wait(timeout=1)
    try:
        backend.submit(sample_utterance("utt-2"))
    except BackendRefused:
        pass
    else:
        raise AssertionError("a reply being delivered must still count toward the limit")
    release.set()
    thread.join(timeout=1)
    backend.close()


def test_pending_limit_includes_in_flight_failure_flush() -> None:
    on_reply, on_failure, _collected = collect_events()
    started = threading.Event()
    release = threading.Event()

    def pause() -> None:
        started.set()
        release.wait(timeout=2)

    backend = FakeBackend(on_reply, on_failure, pending_limit=1)
    backend._before_callback = pause
    backend.submit(sample_utterance("utt-1"))
    backend.server.wait_received(1)
    thread = threading.Thread(target=lambda: backend.emit_failure("utt-1", "timeout"), daemon=True)
    thread.start()
    assert started.wait(timeout=1)
    try:
        backend.submit(sample_utterance("utt-2"))
    except BackendRefused:
        pass
    else:
        raise AssertionError("a failure being delivered must still count toward the limit")
    release.set()
    thread.join(timeout=1)
    backend.close()


def test_pending_limit_holds_slot_during_timeout_transition() -> None:
    on_reply, on_failure, _collected = collect_events()
    started = threading.Event()
    release = threading.Event()

    def pause() -> None:
        started.set()
        release.wait(timeout=2)

    server = FakeServer(gate_open=False, gate_timeout_s=85.0)
    backend = FakeBackend(on_reply, on_failure, server=server, pending_limit=2)
    backend._before_callback = pause
    backend.submit(sample_utterance("utt-1"))
    server.gate.open()
    server.wait_received(1)
    server.gate.hold()
    backend.submit(sample_utterance("utt-2"))
    server.gate.wait_held(1)
    server.clock.advance(85.1)
    assert started.wait(timeout=1)
    try:
        backend.submit(sample_utterance("utt-3"))
    except BackendRefused:
        pass
    else:
        raise AssertionError(
            "a request in the timeout transition must still count toward the limit"
        )
    release.set()
    backend.close()


def test_duplicate_outstanding_id_is_refused() -> None:
    on_reply, on_failure, _collected = collect_events()
    backend = FakeBackend(on_reply, on_failure, server=FakeServer(gate_open=False), pending_limit=2)
    backend.submit(sample_utterance("utt-1"))
    try:
        backend.submit(sample_utterance("utt-1"))
    except BackendRefused:
        pass
    else:
        raise AssertionError("a duplicate outstanding id must be refused")
    backend.close()


def test_emit_reply_after_request_deadline_times_out() -> None:
    on_reply, on_failure, collected = collect_events()
    backend = FakeBackend(on_reply, on_failure, request_timeout_s=85.0)
    backend.submit(sample_utterance("utt-1"))
    backend.server.wait_received(1)
    backend.emit_reply("utt-1", "late", after_s=85.1)
    collected.wait_failures(1)
    assert collected.replies == []
    assert collected.failures == [("utt-1", "timeout")]
    backend.close()


def test_pending_limit_includes_in_flight_transport() -> None:
    on_reply, on_failure, _collected = collect_events()
    backend = FakeBackend(on_reply, on_failure, server=FakeServer(gate_open=False), pending_limit=1)
    backend.submit(sample_utterance("utt-1"))
    backend.emit_reply("utt-1", "x")
    try:
        backend.submit(sample_utterance("utt-2"))
    except BackendRefused:
        pass
    else:
        raise AssertionError("in-flight transport work must count toward the limit")
    backend.close()


def test_close_does_not_invoke_callback_after_return() -> None:
    delivered: list[str] = []
    started = threading.Event()
    release = threading.Event()

    def on_reply(utterance_id: str, text: str) -> None:
        delivered.append(utterance_id)

    def on_failure(utterance_id: str, kind: FailureKind) -> None:
        del utterance_id, kind

    def pause() -> None:
        started.set()
        release.wait(timeout=2)

    backend = FakeBackend(on_reply, on_failure, reply_text="x")
    backend._before_callback = pause
    backend.submit(sample_utterance("utt-1"))
    backend.server.wait_received(1)
    thread = threading.Thread(target=lambda: backend.emit_reply("utt-1", "x"), daemon=True)
    thread.start()
    assert started.wait(timeout=1)
    backend.close()
    assert delivered == []
    release.set()
    thread.join(timeout=1)
    assert delivered == []


def test_accept_times_out_if_gate_opens_after_deadline() -> None:
    server = FakeServer(gate_open=False, gate_timeout_s=85.0)
    results: list[str] = []

    def worker() -> None:
        results.append(server.accept(sample_utterance()))

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    server.gate.wait_held(1)
    server.clock.advance(85.1)
    server.gate.open()
    thread.join(timeout=1)
    assert results == ["timeout"]


def test_gate_timeout_emits_timeout_failure() -> None:
    on_reply, on_failure, collected = collect_events()
    backend = FakeBackend(
        on_reply,
        on_failure,
        server=FakeServer(gate_open=False, gate_timeout_s=0.2),
    )
    backend.submit(sample_utterance("utt-1"))
    collected.wait_failures(1, timeout_s=1.0)
    assert collected.failures == [("utt-1", "timeout")]
    assert collected.replies == []
    backend.close()


def test_timeout_callback_can_close() -> None:
    seen: list[tuple[str, FailureKind]] = []
    holder: dict[str, FakeBackend] = {}

    def on_reply(utterance_id: str, text: str) -> None:
        del utterance_id, text

    def on_failure(utterance_id: str, kind: FailureKind) -> None:
        holder["backend"].close()
        seen.append((utterance_id, kind))

    backend = FakeBackend(
        on_reply,
        on_failure,
        server=FakeServer(gate_open=False, gate_timeout_s=0.2),
    )
    holder["backend"] = backend
    backend.submit(sample_utterance("utt-1"))
    deadline = time.monotonic() + 1.0
    while not seen and time.monotonic() < deadline:
        time.sleep(0.02)
    assert seen == [("utt-1", "timeout")]
