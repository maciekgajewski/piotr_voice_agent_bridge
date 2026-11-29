"""Pluggable Backend interface, errors, FakeBackend, and config-based selection."""

from collections.abc import Callable
from typing import Literal, Protocol, assert_never, runtime_checkable

from piotr_voice_agent_bridge.config import AppConfig
from piotr_voice_agent_bridge.utterance import Utterance

ReplyCallback = Callable[[str, str], None]


class BackendError(Exception):
    """Base class for failures reported by a backend."""


class BackendRefused(BackendError):
    """The backend declined the utterance."""


class BackendUnreachable(BackendError):
    """The backend could not be reached."""


class BackendTimeout(BackendError):
    """The backend did not accept the submit in time."""


@runtime_checkable
class Backend(Protocol):
    def submit(self, utterance: Utterance) -> None:
        """Accept an utterance and return quickly.

        The reply is delivered later by calling the reply callback with
        ``(utterance_id, text)``. A late reply is still delivered; dropping it
        after the fallback timer is the core's job (T-003).
        """


class FakeBackend:
    """In-memory backend for tests. Replies are delivered only when flushed."""

    pending_limit = 32

    def __init__(
        self,
        on_reply: ReplyCallback,
        *,
        reply_text: str = "Tak.",
        mode: Literal["ok", "refuse", "unreachable", "timeout"] = "ok",
    ) -> None:
        self._on_reply = on_reply
        self._reply_text = reply_text
        self._mode = mode
        self.submitted: list[Utterance] = []
        self._pending: list[tuple[str, str]] = []

    def submit(self, utterance: Utterance) -> None:
        if self._mode == "refuse":
            raise BackendRefused("fake backend refused the utterance")
        if self._mode == "unreachable":
            raise BackendUnreachable("fake backend is unreachable")
        if self._mode == "timeout":
            raise BackendTimeout("fake backend timed out")
        if len(self._pending) >= self.pending_limit:
            raise BackendRefused("fake backend pending reply queue is full")
        self.submitted.append(utterance)
        self._pending.append((utterance.utterance_id, self._reply_text))

    def emit_replies(self, *, after_s: float = 0) -> None:
        # after_s lets contract tests deliver a reply after the core's 90 s
        # fallback; FakeBackend never drops replies based on elapsed time.
        del after_s
        pending, self._pending = self._pending, []
        for utterance_id, text in pending:
            self._on_reply(utterance_id, text)


def build_backend(config: AppConfig, on_reply: ReplyCallback) -> Backend:
    """Build the backend named in config. Only FakeBackend is implemented in T-002."""
    if config.backend == "fake":
        return FakeBackend(on_reply)
    if config.backend == "grok_webhook":
        raise NotImplementedError("backend 'grok_webhook' is not implemented yet")
    if config.backend == "openclaw":
        raise NotImplementedError("backend 'openclaw' is not implemented yet")
    assert_never(config.backend)
