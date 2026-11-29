"""Reusable Backend contract tests.

Later adapters (T-005, T-006) subclass ``BackendContractSuite`` and implement
``make_harness``. The suite is not collected by pytest on its own.
"""

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

import pytest

from piotr_voice_agent_bridge.backend import (
    Backend,
    BackendError,
    BackendRefused,
    FailureCallback,
    FailureKind,
    FakeBackend,
    ReplyCallback,
)
from piotr_voice_agent_bridge.testing import FakeServer, TestClock
from piotr_voice_agent_bridge.utterance import HistoryTurn, Utterance

FALLBACK_S = 90.0
DEFAULT_REPLY_TEXT = "Tak, słyszę."
SUBMIT_TIMEOUT_S = 0.5


@dataclass
class Collected:
    replies: list[tuple[str, str]]
    failures: list[tuple[str, FailureKind]]
    reply_at: list[float] = field(default_factory=list)
    _cond: threading.Condition = field(default_factory=threading.Condition)

    def wait_replies(self, count: int, *, timeout_s: float = 1.0) -> None:
        with self._cond:
            if not self._cond.wait_for(lambda: len(self.replies) >= count, timeout=timeout_s):
                raise AssertionError("reply callback was not delivered in time")

    def wait_failures(self, count: int, *, timeout_s: float = 1.0) -> None:
        with self._cond:
            if not self._cond.wait_for(lambda: len(self.failures) >= count, timeout=timeout_s):
                raise AssertionError("failure callback was not delivered in time")

    def wait_quiet(self, timeout_s: float = 0.1) -> None:
        time.sleep(timeout_s)


@dataclass
class BackendHarness:
    """The adapter must use ``server.clock`` for time, not ``time.monotonic``."""

    backend: Backend
    server: FakeServer
    emit_reply: Callable[..., None]
    emit_failure: Callable[..., None]
    arm_transport_error: Callable[[FailureKind], None]


def collect_events() -> tuple[ReplyCallback, FailureCallback, Collected]:
    collected = Collected(replies=[], failures=[])

    def on_reply(utterance_id: str, text: str) -> None:
        with collected._cond:
            collected.replies.append((utterance_id, text))
            collected._cond.notify_all()

    def on_failure(utterance_id: str, kind: FailureKind) -> None:
        with collected._cond:
            collected.failures.append((utterance_id, kind))
            collected._cond.notify_all()

    return on_reply, on_failure, collected


def run_submit(
    backend: Backend, utterance: Utterance, *, timeout_s: float = SUBMIT_TIMEOUT_S
) -> None:
    """Call ``submit`` on a worker thread and require that it returns quickly."""
    errors: list[BaseException] = []

    def target() -> None:
        try:
            backend.submit(utterance)
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=target, daemon=True, name="contract-submit")
    thread.start()
    thread.join(timeout=timeout_s)
    if thread.is_alive():
        raise AssertionError(
            f"submit did not return within {timeout_s} s while the gate was closed"
        )
    if errors:
        raise errors[0]


def sample_utterance(
    utterance_id: str = "utt-1",
    *,
    text: str = "Cześć.",
    speaker: str | None = "Piotr",
    history: tuple[HistoryTurn, ...] | None = None,
) -> Utterance:
    if history is None:
        history = (HistoryTurn(role="user", text="Poprzednia tura."),)
    return Utterance(
        utterance_id=utterance_id,
        satellite="kitchen",
        area="kitchen",
        text=text,
        speaker=speaker,
        follow_up=False,
        history=history,
    )


def make_fake_harness(
    on_reply: ReplyCallback,
    on_failure: FailureCallback,
    reply_text: str,
    *,
    pending_limit: int = 32,
) -> BackendHarness:
    server = FakeServer(gate_open=False)
    backend = FakeBackend(
        on_reply, on_failure, reply_text=reply_text, server=server, pending_limit=pending_limit
    )
    return BackendHarness(
        backend=backend,
        server=backend.server,
        emit_reply=backend.emit_reply,
        emit_failure=backend.emit_failure,
        arm_transport_error=backend.server.arm_error,
    )


class BackendContractSuite:
    """Reusable contract tests. Subclass, set ``__test__ = True``, implement
    ``make_harness``.
    """

    __test__ = False
    reply_text = DEFAULT_REPLY_TEXT
    # Adapters that time out before the 90 s core deadline (openclaw)
    # should set this to False, set adapter_timeout_s, and cover that
    # deadline with test_unanswered_request_times_out.
    supports_late_reply = True
    adapter_timeout_s: float | None = None

    def make_harness(
        self,
        on_reply: ReplyCallback,
        on_failure: FailureCallback,
        reply_text: str,
        *,
        pending_limit: int = 32,
    ) -> BackendHarness:
        raise NotImplementedError

    def assert_received_payload(self, harness: BackendHarness, utterance: Utterance) -> None:
        """Check the transport payload this adapter is designed to send.

        FakeBackend and Grok send the full utterance. Openclaw should
        override this and assert against the messages it actually posts.
        """
        assert harness.server.received[0] == utterance, (
            "full utterance (speaker Anna, follow_up, area, satellite) must reach the transport"
        )

    def _harness(self) -> tuple[BackendHarness, Collected]:
        collected = Collected(replies=[], failures=[])
        clock_holder: dict[str, TestClock] = {}

        def on_reply(utterance_id: str, text: str) -> None:
            with collected._cond:
                collected.reply_at.append(clock_holder["clock"].now)
                collected.replies.append((utterance_id, text))
                collected._cond.notify_all()

        def on_failure(utterance_id: str, kind: FailureKind) -> None:
            with collected._cond:
                collected.failures.append((utterance_id, kind))
                collected._cond.notify_all()

        harness = self.make_harness(on_reply, on_failure, self.reply_text)
        clock_holder["clock"] = harness.server.clock
        return harness, collected

    @contextmanager
    def _running(self) -> Iterator[tuple[BackendHarness, Collected]]:
        harness, collected = self._harness()
        try:
            yield harness, collected
        finally:
            harness.server.gate.shutdown()
            harness.backend.close()

    def test_submit_returns_before_reply(self) -> None:
        with self._running() as (harness, collected):
            run_submit(harness.backend, sample_utterance())
            harness.server.raise_worker_errors()
            assert collected.replies == []
            assert collected.failures == []

    def test_submit_returns_before_gate_opens(self) -> None:
        with self._running() as (harness, collected):
            run_submit(harness.backend, sample_utterance())
            harness.server.raise_worker_errors()
            assert not harness.server.gate.is_open
            assert collected.replies == []
            harness.server.gate.wait_held(1)
            harness.server.gate.open()
            harness.server.wait_received(1)
            harness.emit_reply("utt-1", self.reply_text)
            collected.wait_replies(1)
            assert collected.replies == [("utt-1", self.reply_text)]

    def test_reply_matches_utterance_id(self) -> None:
        with self._running() as (harness, collected):
            harness.backend.submit(sample_utterance("utt-1"))
            harness.server.gate.open()
            harness.server.wait_received(1)
            harness.emit_reply("utt-1", self.reply_text)
            collected.wait_replies(1)
            assert collected.replies == [("utt-1", self.reply_text)]

    def test_out_of_order_replies_keep_their_ids(self) -> None:
        with self._running() as (harness, collected):
            harness.backend.submit(sample_utterance("utt-1", text="Pierwsza."))
            harness.backend.submit(sample_utterance("utt-2", text="Druga."))
            harness.server.gate.open()
            harness.server.wait_received(2)
            harness.emit_reply("utt-2", "Druga odpowiedź.")
            collected.wait_replies(1)
            assert collected.replies == [("utt-2", "Druga odpowiedź.")], (
                f"expected utt-2 first, got {collected.replies}"
            )
            harness.emit_reply("utt-1", self.reply_text)
            collected.wait_replies(2)
            assert collected.replies == [
                ("utt-2", "Druga odpowiedź."),
                ("utt-1", self.reply_text),
            ], f"expected utt-2 then utt-1, got {collected.replies}"

    def test_late_reply_is_still_delivered_past_fallback(self) -> None:
        if not self.supports_late_reply:
            pytest.skip("this adapter times out before the core late-reply deadline")
        with self._running() as (harness, collected):
            harness.backend.submit(sample_utterance())
            harness.server.gate.open()
            harness.server.wait_received(1)
            harness.server.clock.advance(FALLBACK_S + 0.1)
            harness.emit_reply("utt-1", self.reply_text)
            collected.wait_replies(1)
            assert collected.reply_at, "a late reply must still invoke the callback"
            assert collected.reply_at[0] > FALLBACK_S, "callback time must be past the fallback"
            assert collected.replies == [("utt-1", self.reply_text)]

    def test_unanswered_request_times_out(self) -> None:
        if self.supports_late_reply:
            pytest.skip("late-reply adapters keep the request open past the core deadline")
        if self.adapter_timeout_s is None:
            raise AssertionError("adapters that opt out of late replies must set adapter_timeout_s")
        with self._running() as (harness, collected):
            run_submit(harness.backend, sample_utterance())
            harness.server.gate.open()
            harness.server.wait_received(1)
            assert collected.failures == []
            assert collected.replies == []
            timeout_s = self.adapter_timeout_s
            almost = max(timeout_s - 0.1, 0.0)
            if almost > 0:
                harness.server.clock.advance(almost)
                collected.wait_quiet(0.2)
                assert collected.failures == [], "timeout must not fire before the deadline"
                assert collected.replies == []
                harness.server.clock.advance(timeout_s + 0.1 - almost)
            else:
                harness.server.clock.advance(timeout_s + 0.1)
            collected.wait_failures(1)
            assert collected.failures == [("utt-1", "timeout")], (
                "an unanswered request must time out without a harness-injected failure"
            )
            assert collected.replies == []

    def test_history_and_speaker_reach_the_transport(self) -> None:
        with self._running() as (harness, collected):
            del collected
            history = (
                HistoryTurn(role="user", text="Jak jest na dworze?"),
                HistoryTurn(role="assistant", text="Pada."),
            )
            utterance = Utterance(
                utterance_id="utt-1",
                satellite="sat-a",
                area="study",
                text="Cześć.",
                speaker="Anna",
                follow_up=True,
                history=history,
            )
            harness.backend.submit(utterance)
            harness.server.gate.open()
            harness.server.wait_received(1)
            self.assert_received_payload(harness, utterance)

    def test_async_failure_after_submit(self) -> None:
        with self._running() as (harness, collected):
            harness.server.gate.open()
            for index, kind in enumerate(("refused", "timeout"), start=1):
                utterance_id = f"fail-{kind}"
                before = list(collected.failures)
                harness.backend.submit(sample_utterance(utterance_id))
                harness.server.wait_received(index)
                assert collected.failures == before
                harness.emit_failure(utterance_id, kind)
                collected.wait_failures(len(before) + 1)
                assert collected.failures == before + [(utterance_id, kind)]
                assert collected.replies == []

    def test_unreachable_before_remote_receives(self) -> None:
        with self._running() as (harness, collected):
            harness.arm_transport_error("unreachable")
            run_submit(harness.backend, sample_utterance("fail-unreachable"))
            collected.wait_failures(1)
            assert collected.failures == [("fail-unreachable", "unreachable")], (
                "unreachable must be reported without the remote receiving a payload"
            )
            assert collected.replies == []
            assert harness.server.received == [], (
                "an unreachable request must never reach the server"
            )

    def test_close_abandons_pending(self) -> None:
        with self._running() as (harness, collected):
            harness.backend.submit(sample_utterance("utt-1"))
            harness.backend.submit(sample_utterance("utt-2"))
            harness.server.gate.open()
            harness.server.wait_received(2)
            harness.backend.close()
            harness.emit_reply("utt-1", self.reply_text)
            harness.emit_failure("utt-2", "timeout")
            collected.wait_quiet()
            assert collected.replies == []
            assert collected.failures == []

    def test_submit_after_close_raises(self) -> None:
        with self._running() as (harness, collected):
            del collected
            harness.backend.close()
            try:
                harness.backend.submit(sample_utterance())
            except BackendError:
                pass
            else:
                raise AssertionError("submit after close must raise BackendError")

    def test_full_queue_is_a_sync_refuse(self) -> None:
        on_reply, on_failure, collected = collect_events()
        harness = self.make_harness(on_reply, on_failure, self.reply_text, pending_limit=2)
        try:
            harness.backend.submit(sample_utterance("utt-0"))
            harness.backend.submit(sample_utterance("utt-1"))
            try:
                harness.backend.submit(sample_utterance("overflow"))
            except BackendRefused:
                pass
            else:
                raise AssertionError("a full queue must raise BackendRefused from submit")
            assert collected.replies == []
            assert collected.failures == []
        finally:
            harness.server.gate.shutdown()
            harness.backend.close()
