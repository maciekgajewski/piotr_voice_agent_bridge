"""Pluggable Backend interface, errors, FakeBackend, and config-based selection.

Callback threading
------------------
``on_reply`` and ``on_failure`` may be invoked from any thread (the openclaw
worker and the Grok ``/reply`` handler will do so). The *core* must pass
callbacks that are safe to call from those threads and that marshal the
event onto the core's thread or event loop (for example
``loop.call_soon_threadsafe``). If that handoff is full, the core's callback
drops the event and logs it; it must not block the caller. The backend does
not retry.

A late reply or failure is still delivered to the callback; dropping it after
the 90 s fallback is the core's job (T-003).

Lifecycle
---------
``submit`` returns quickly. Failures known at submit time (for example a full
queue, or a closed backend) are raised as exceptions. Failures discovered
after ``submit`` returns (refused, unreachable, timeout) are reported with
``on_failure(utterance_id, kind)``.

``close`` stops accepting work. Pending replies and failures are abandoned
and must not be delivered. A callback that the backend has already handed to
the core's marshal may still run; the core must ignore callbacks after it
has closed the backend.
"""

import time
from collections.abc import Callable
from typing import Literal, Protocol, assert_never, runtime_checkable

from piotr_voice_agent_bridge.config import AppConfig
from piotr_voice_agent_bridge.utterance import Utterance

FailureKind = Literal["refused", "unreachable", "timeout"]
ReplyCallback = Callable[[str, str], None]
FailureCallback = Callable[[str, FailureKind], None]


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

        Do not wait for a reply or for a remote failure. Conditions known
        now (closed, queue full) are raised from this call.
        """

    def close(self) -> None:
        """Stop accepting work and abandon anything still pending."""


class TestClock:
    """Test-only clock that tests can advance without sleeping."""

    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Gate:
    """Test-only transport gate.

    ``wait`` raises if it is called while the gate is still closed, so a
    backend that blocks on the transport inside ``submit`` fails immediately.
    """

    def __init__(self) -> None:
        self.is_open = False

    def open(self) -> None:
        self.is_open = True

    def wait(self) -> None:
        if not self.is_open:
            raise AssertionError("submit waited for the transport before the gate opened")


class FakeServer:
    """Test-only fake remote: payloads the adapter handed to its transport."""

    def __init__(self) -> None:
        self.received: list[Utterance] = []
        self.gate = Gate()
        self.clock = TestClock()

    def wait_received(self, count: int = 1, *, timeout_s: float = 1.0) -> None:
        deadline = time.monotonic() + timeout_s
        while len(self.received) < count:
            if time.monotonic() >= deadline:
                raise AssertionError("transport did not receive the payload in time")
            time.sleep(0.01)


class FakeBackend:
    """In-memory backend for tests. Replies are delivered only when flushed.

    Test-only: ``submitted`` is an alias for the fake server's received
    payloads. This class has no locks and is not safe to use from more than
    one thread.
    """

    pending_limit = 32

    def __init__(
        self,
        on_reply: ReplyCallback,
        on_failure: FailureCallback,
        *,
        reply_text: str = "Tak.",
        server: FakeServer | None = None,
        pending_limit: int = 32,
    ) -> None:
        self._on_reply = on_reply
        self._on_failure = on_failure
        self._reply_text = reply_text
        self.server = server or FakeServer()
        # Test-only alias of server.received; not used by production code.
        self.submitted = self.server.received
        self.pending_limit = pending_limit
        self._pending: list[str] = []
        self._closed = False

    def submit(self, utterance: Utterance) -> None:
        if self._closed:
            raise BackendError("backend is closed")
        if len(self._pending) >= self.pending_limit:
            raise BackendRefused("fake backend pending reply queue is full")
        # Record the payload without waiting on the transport gate.
        self.server.received.append(utterance)
        self._pending.append(utterance.utterance_id)

    def emit_reply(self, utterance_id: str, text: str, *, after_s: float = 0) -> None:
        if after_s:
            self.server.clock.advance(after_s)
        if self._closed:
            return
        if utterance_id not in self._pending:
            return
        self._pending.remove(utterance_id)
        self._on_reply(utterance_id, text)

    def emit_failure(self, utterance_id: str, kind: FailureKind, *, after_s: float = 0) -> None:
        if after_s:
            self.server.clock.advance(after_s)
        if self._closed:
            return
        if utterance_id not in self._pending:
            return
        self._pending.remove(utterance_id)
        self._on_failure(utterance_id, kind)

    def emit_replies(self, *, after_s: float = 0) -> None:
        """Release every pending reply. Used by tests that flush the queue."""
        if after_s:
            self.server.clock.advance(after_s)
        if self._closed:
            return
        pending, self._pending = self._pending, []
        for utterance_id in pending:
            if self._closed:
                return
            self._on_reply(utterance_id, self._reply_text)

    def close(self) -> None:
        self._closed = True
        self._pending.clear()


def build_backend(
    config: AppConfig,
    on_reply: ReplyCallback,
    on_failure: FailureCallback,
) -> Backend:
    """Build the backend named in config. Only FakeBackend is implemented in T-002."""
    if config.backend == "fake":
        return FakeBackend(on_reply, on_failure)
    if config.backend == "grok_webhook":
        raise NotImplementedError("backend 'grok_webhook' is not implemented yet")
    if config.backend == "openclaw":
        raise NotImplementedError("backend 'openclaw' is not implemented yet")
    assert_never(config.backend)
