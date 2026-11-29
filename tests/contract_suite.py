"""Reusable backend contract tests.

Subclass ``BackendContractSuite`` and implement the builders. The subclass is
collected by pytest; this base class is not.
"""

from collections.abc import Callable

from piotr_voice_agent_bridge.backend import (
    Backend,
    BackendRefused,
    BackendTimeout,
    BackendUnreachable,
    ReplyCallback,
)
from piotr_voice_agent_bridge.utterance import HistoryTurn, Utterance


def collect_replies(replies: list[tuple[str, str]]) -> ReplyCallback:
    def on_reply(utterance_id: str, text: str) -> None:
        replies.append((utterance_id, text))

    return on_reply


def sample_utterance() -> Utterance:
    return Utterance(
        utterance_id="utt-1",
        satellite="voice-pe-test",
        area="study",
        text="ile jest dwa plus dwa?",
        speaker="guest",
        follow_up=False,
        history=(
            HistoryTurn(role="user", text="cześć"),
            HistoryTurn(role="assistant", text="Cześć."),
        ),
    )


class BackendContractSuite:
    __test__ = False

    def make_ok(self, on_reply: ReplyCallback) -> tuple[Backend, Callable[..., None]]:
        """Return a working backend and a thunk that delivers pending replies.

        The thunk accepts ``after_s`` so a late reply can be delivered after
        the core's 90 s fallback without sleeping.
        """
        raise NotImplementedError

    def make_refusing(self) -> Backend:
        raise NotImplementedError

    def make_unreachable(self) -> Backend:
        raise NotImplementedError

    def make_timeout(self) -> Backend:
        raise NotImplementedError

    def test_submit_returns_before_reply(self) -> None:
        replies: list[tuple[str, str]] = []
        backend, emit = self.make_ok(collect_replies(replies))
        utterance = sample_utterance()
        backend.submit(utterance)
        assert replies == []
        emit()
        assert replies == [(utterance.utterance_id, "Tak.")]

    def test_async_reply_matches_submitted_id(self) -> None:
        replies: list[tuple[str, str]] = []
        backend, emit = self.make_ok(collect_replies(replies))
        utterance = sample_utterance()
        backend.submit(utterance)
        emit()
        assert len(replies) == 1
        assert replies[0][0] == utterance.utterance_id
        assert replies[0][1]

    def test_late_reply_is_still_delivered(self) -> None:
        """A reply after the core's fallback window is still handed to the callback.

        The core (T-003) logs and drops a late reply; the backend must not swallow it.
        """
        replies: list[tuple[str, str]] = []
        backend, emit = self.make_ok(collect_replies(replies))
        utterance = sample_utterance()
        backend.submit(utterance)
        assert replies == []
        emit(after_s=90)
        assert replies == [(utterance.utterance_id, "Tak.")]

    def test_refusing_backend_raises(self) -> None:
        backend = self.make_refusing()
        try:
            backend.submit(sample_utterance())
        except BackendRefused:
            return
        raise AssertionError("expected BackendRefused")

    def test_unreachable_backend_raises(self) -> None:
        backend = self.make_unreachable()
        try:
            backend.submit(sample_utterance())
        except BackendUnreachable:
            return
        raise AssertionError("expected BackendUnreachable")

    def test_timeout_backend_raises(self) -> None:
        backend = self.make_timeout()
        try:
            backend.submit(sample_utterance())
        except BackendTimeout:
            return
        raise AssertionError("expected BackendTimeout")
