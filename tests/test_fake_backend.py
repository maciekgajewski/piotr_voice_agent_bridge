from collections.abc import Callable

from piotr_voice_agent_bridge.backend import (
    Backend,
    BackendRefused,
    FakeBackend,
    ReplyCallback,
    build_backend,
)
from piotr_voice_agent_bridge.config import AppConfig
from piotr_voice_agent_bridge.utterance import Utterance
from tests.contract_suite import BackendContractSuite, collect_replies, sample_utterance


class TestFakeBackendContract(BackendContractSuite):
    __test__ = True

    def make_ok(self, on_reply: ReplyCallback) -> tuple[Backend, Callable[..., None]]:
        backend = FakeBackend(on_reply, reply_text="Tak.")
        return backend, backend.emit_replies

    def make_refusing(self) -> Backend:
        return FakeBackend(lambda *_: None, mode="refuse")

    def make_unreachable(self) -> Backend:
        return FakeBackend(lambda *_: None, mode="unreachable")

    def make_timeout(self) -> Backend:
        return FakeBackend(lambda *_: None, mode="timeout")


def test_fake_backend_records_submitted_utterance() -> None:
    backend = FakeBackend(lambda *_: None)
    utterance = sample_utterance()
    backend.submit(utterance)
    assert backend.submitted == [utterance]


def test_build_backend_selects_fake() -> None:
    replies: list[tuple[str, str]] = []
    backend = build_backend(AppConfig(backend="fake"), collect_replies(replies))
    assert isinstance(backend, FakeBackend)
    utterance = sample_utterance()
    backend.submit(utterance)
    backend.emit_replies()
    assert replies == [(utterance.utterance_id, "Tak.")]


def test_build_backend_grok_webhook_not_implemented() -> None:
    try:
        build_backend(AppConfig(backend="grok_webhook"), lambda *_: None)
    except NotImplementedError as exc:
        assert "grok_webhook" in str(exc)
        return
    raise AssertionError("expected NotImplementedError")


def test_build_backend_openclaw_not_implemented() -> None:
    try:
        build_backend(AppConfig(backend="openclaw"), lambda *_: None)
    except NotImplementedError as exc:
        assert "openclaw" in str(exc)
        return
    raise AssertionError("expected NotImplementedError")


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


def test_fake_backend_pending_queue_is_bounded() -> None:
    replies: list[tuple[str, str]] = []
    backend = FakeBackend(collect_replies(replies))
    for i in range(backend.pending_limit):
        backend.submit(
            Utterance(
                utterance_id=f"utt-{i}",
                satellite="sat",
                area="study",
                text="ping",
                speaker=None,
                follow_up=False,
                history=(),
            )
        )
    try:
        backend.submit(sample_utterance())
    except BackendRefused as exc:
        assert "queue is full" in str(exc)
        backend.emit_replies()
        assert len(replies) == backend.pending_limit
        return
    raise AssertionError("expected BackendRefused when the pending queue is full")
