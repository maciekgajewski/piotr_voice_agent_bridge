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
and must not be delivered; ``close`` must not invoke callbacks after it
returns. A callback that the backend has already handed to the core's
marshal may still run; the core must ignore callbacks after it has closed
the backend.
"""

import threading
import time
from collections.abc import Callable
from typing import Literal, Protocol, assert_never, runtime_checkable

from piotr_voice_agent_bridge.config import AppConfig
from piotr_voice_agent_bridge.testing import FakeServer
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


class FakeBackend:
    """In-memory backend for tests. Replies are delivered only when flushed.

    Test-only. ``submitted`` is an alias for the fake server's received
    payloads, filled once the transport worker has passed the gate. A lock
    protects pending state from that worker.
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
        self._inflight = 0
        self._closed = False
        self._lock = threading.Condition()
        self._callback_threads: set[threading.Thread] = set()
        self._workers: list[threading.Thread] = []

    def submit(self, utterance: Utterance) -> None:
        with self._lock:
            if self._closed:
                raise BackendError("backend is closed")
            self._workers = [worker for worker in self._workers if worker.is_alive()]
            if len(self._pending) >= self.pending_limit or self._inflight >= self.pending_limit:
                raise BackendRefused("fake backend pending reply queue is full")
            self._pending.append(utterance.utterance_id)
            self._inflight += 1
            # Register and start under the lock so close() cannot miss the worker.
            worker = threading.Thread(
                target=self._accept,
                args=(utterance,),
                daemon=True,
                name=f"fake-backend-{utterance.utterance_id}",
            )
            self._workers.append(worker)
            worker.start()

    def _accept(self, utterance: Utterance) -> None:
        try:
            self.server.accept(utterance)
        finally:
            with self._lock:
                self._inflight -= 1

    def _begin_callback(self) -> None:
        self._callback_threads.add(threading.current_thread())

    def _end_callback(self) -> None:
        with self._lock:
            self._callback_threads.discard(threading.current_thread())
            self._lock.notify_all()

    def emit_reply(self, utterance_id: str, text: str, *, after_s: float = 0) -> None:
        if after_s:
            self.server.clock.advance(after_s)
        self.server.raise_worker_errors()
        with self._lock:
            if self._closed or utterance_id not in self._pending:
                return
            self._pending.remove(utterance_id)
            self._begin_callback()
        try:
            self._on_reply(utterance_id, text)
        finally:
            self._end_callback()

    def emit_failure(self, utterance_id: str, kind: FailureKind, *, after_s: float = 0) -> None:
        if after_s:
            self.server.clock.advance(after_s)
        self.server.raise_worker_errors()
        with self._lock:
            if self._closed or utterance_id not in self._pending:
                return
            self._pending.remove(utterance_id)
            self._begin_callback()
        try:
            self._on_failure(utterance_id, kind)
        finally:
            self._end_callback()

    def emit_replies(self, *, after_s: float = 0) -> None:
        """Release every pending reply. Used by tests that flush the queue."""
        if after_s:
            self.server.clock.advance(after_s)
        self.server.raise_worker_errors()
        with self._lock:
            pending, self._pending = self._pending, []
        for utterance_id in pending:
            with self._lock:
                if self._closed:
                    return
                self._begin_callback()
            try:
                self._on_reply(utterance_id, self._reply_text)
            finally:
                self._end_callback()

    def close(self) -> None:
        me = threading.current_thread()
        with self._lock:
            self._closed = True
            self._pending.clear()
            # A callback that calls close() must not wait for other callbacks,
            # or two callback-initiated closes can deadlock.
            if me not in self._callback_threads:
                deadline = time.monotonic() + 1.0
                while self._callback_threads:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._lock.wait(timeout=remaining)
            workers, self._workers = self._workers, []
        self.server.gate.shutdown()
        for worker in workers:
            worker.join(timeout=1.0)
        self.server.raise_worker_errors()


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
