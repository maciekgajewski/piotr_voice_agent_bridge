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

import logging
import threading
import time
from collections.abc import Callable
from typing import Literal, Protocol, assert_never, runtime_checkable

from piotr_voice_agent_bridge.config import AppConfig
from piotr_voice_agent_bridge.testing import FakeServer
from piotr_voice_agent_bridge.utterance import Utterance

logger = logging.getLogger(__name__)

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
        request_timeout_s: float | None = None,
    ) -> None:
        self._on_reply = on_reply
        self._on_failure = on_failure
        self._reply_text = reply_text
        self.server = server or FakeServer()
        # Test-only alias of server.received; not used by production code.
        self.submitted = self.server.received
        self.pending_limit = pending_limit
        self.request_timeout_s = request_timeout_s
        self._pending: list[str] = []
        self._in_transit: set[str] = set()
        self._inflight = 0
        self._flushing = 0
        self._flushing_ids: list[str] = []
        self._timers: dict[str, tuple[float, float, int]] = {}
        self._next_token = 0
        self._closed = False
        self._lock = threading.RLock()
        self._close_returned = False
        self._callback_depth = 0
        self._before_callback: Callable[[], None] | None = None
        self._workers: list[threading.Thread] = []

    def submit(self, utterance: Utterance) -> None:
        with self._lock:
            if self._closed:
                raise BackendError("backend is closed")
            self._workers = [worker for worker in self._workers if worker.is_alive()]
            if (
                utterance.utterance_id in self._pending
                or utterance.utterance_id in self._in_transit
                or utterance.utterance_id in self._flushing_ids
            ):
                raise BackendRefused("duplicate utterance id is already outstanding")
            if (
                len(self._pending) + len(self._in_transit) + self._flushing >= self.pending_limit
                or self._inflight >= self.pending_limit
            ):
                raise BackendRefused("fake backend pending reply queue is full")
            self._in_transit.add(utterance.utterance_id)
            self._inflight += 1
            token = self._next_token
            self._next_token += 1
            # Register and start under the lock so close() cannot miss the worker.
            worker = threading.Thread(
                target=self._accept,
                args=(utterance, token),
                daemon=True,
                name=f"fake-backend-{utterance.utterance_id}",
            )
            self._workers.append(worker)
            worker.start()

    def _accept(self, utterance: Utterance, token: int) -> None:
        released = False
        try:
            result = self.server.accept(utterance)
            record = False
            flush_failure: FailureKind | None = None
            clock_deadline: float | None = None
            wall_deadline: float | None = None
            with self._lock:
                # Leave _in_transit until the next bucket is updated, so the
                # occupied count never drops in a gap between lock sections.
                if self._closed or self._close_returned:
                    self._in_transit.discard(utterance.utterance_id)
                    self._inflight -= 1
                    released = True
                    return
                if result == "opened":
                    self._in_transit.discard(utterance.utterance_id)
                    self._pending.append(utterance.utterance_id)
                    self._inflight -= 1
                    released = True
                    record = True
                    if self.request_timeout_s is not None:
                        clock_deadline = self.server.clock.now + self.request_timeout_s
                        wall_deadline = time.monotonic() + self.request_timeout_s
                        self._timers[utterance.utterance_id] = (
                            clock_deadline,
                            wall_deadline,
                            token,
                        )
                elif result in ("timeout", "refused", "unreachable"):
                    self._in_transit.discard(utterance.utterance_id)
                    self._flushing += 1
                    self._flushing_ids.append(utterance.utterance_id)
                    self._inflight -= 1
                    released = True
                    flush_failure = result
                else:
                    self._in_transit.discard(utterance.utterance_id)
                    self._inflight -= 1
                    released = True
                    return
            if record:
                self.server.record_received(utterance)
                if clock_deadline is not None and wall_deadline is not None:
                    self._wait_for_request_deadline(
                        utterance.utterance_id, token, clock_deadline, wall_deadline
                    )
                return
            if flush_failure is not None:
                try:
                    self._invoke(self._on_failure, utterance.utterance_id, flush_failure)
                finally:
                    self._end_flush(utterance.utterance_id)
        finally:
            with self._lock:
                if not released:
                    self._inflight -= 1

    def _wait_for_request_deadline(
        self,
        utterance_id: str,
        token: int,
        clock_deadline: float,
        wall_deadline: float,
    ) -> None:
        while True:
            with self._lock:
                timer = self._timers.get(utterance_id)
                if (
                    self._closed
                    or self._close_returned
                    or utterance_id not in self._pending
                    or timer is None
                    or timer[2] != token
                ):
                    return
                clock_due, wall_due, _ = timer
                timed_out = self.server.clock.now >= clock_due or time.monotonic() >= wall_due
                if timed_out:
                    self._pending.remove(utterance_id)
                    self._timers.pop(utterance_id, None)
                    self._flushing += 1
                    self._flushing_ids.append(utterance_id)
            if timed_out:
                try:
                    self._invoke(self._on_failure, utterance_id, "timeout")
                finally:
                    self._end_flush(utterance_id)
                return
            remaining = min(
                0.02,
                clock_deadline - self.server.clock.now,
                wall_deadline - time.monotonic(),
            )
            if remaining > 0:
                time.sleep(remaining)

    def _claim_pending_reply(self, utterance_id: str) -> Literal["reply", "timeout"] | None:
        """Claim a pending id for emit_reply/emit_failure. Lock required."""
        if self._closed or self._close_returned or utterance_id not in self._pending:
            return None
        timer = self._timers.get(utterance_id)
        expired = False
        if timer is not None:
            clock_due, wall_due, _ = timer
            expired = self.server.clock.now >= clock_due or time.monotonic() >= wall_due
        self._pending.remove(utterance_id)
        self._timers.pop(utterance_id, None)
        self._flushing += 1
        self._flushing_ids.append(utterance_id)
        return "timeout" if expired else "reply"

    def _end_flush(self, utterance_id: str) -> None:
        with self._lock:
            self._flushing -= 1
            if utterance_id in self._flushing_ids:
                self._flushing_ids.remove(utterance_id)

    def _invoke(self, callback: Callable[..., None], *args: object) -> None:
        if self._before_callback is not None:
            self._before_callback()
        with self._lock:
            if self._close_returned:
                return
            self._callback_depth += 1
            try:
                callback(*args)
            finally:
                self._callback_depth -= 1

    def emit_reply(self, utterance_id: str, text: str, *, after_s: float = 0) -> None:
        if after_s:
            self.server.clock.advance(after_s)
        self.server.raise_worker_errors()
        with self._lock:
            outcome = self._claim_pending_reply(utterance_id)
        if outcome is None:
            return
        try:
            if outcome == "timeout":
                self._invoke(self._on_failure, utterance_id, "timeout")
            else:
                self._invoke(self._on_reply, utterance_id, text)
        finally:
            self._end_flush(utterance_id)

    def emit_failure(self, utterance_id: str, kind: FailureKind, *, after_s: float = 0) -> None:
        if after_s:
            self.server.clock.advance(after_s)
        self.server.raise_worker_errors()
        with self._lock:
            outcome = self._claim_pending_reply(utterance_id)
        if outcome is None:
            return
        try:
            if outcome == "timeout":
                self._invoke(self._on_failure, utterance_id, "timeout")
            else:
                self._invoke(self._on_failure, utterance_id, kind)
        finally:
            self._end_flush(utterance_id)

    def emit_replies(self, *, after_s: float = 0) -> None:
        """Release every pending reply. Used by tests that flush the queue."""
        if after_s:
            self.server.clock.advance(after_s)
        self.server.raise_worker_errors()
        while True:
            with self._lock:
                if self._closed or self._close_returned or not self._pending:
                    return
                utterance_id = self._pending[0]
                outcome = self._claim_pending_reply(utterance_id)
            if outcome is None:
                return
            try:
                if outcome == "timeout":
                    self._invoke(self._on_failure, utterance_id, "timeout")
                else:
                    self._invoke(self._on_reply, utterance_id, self._reply_text)
            finally:
                self._end_flush(utterance_id)

    def close(self) -> None:
        me = threading.current_thread()
        with self._lock:
            self._closed = True
            self._close_returned = True
            self._pending.clear()
            self._in_transit.clear()
            self._timers.clear()
            workers, self._workers = self._workers, []
        self.server.gate.shutdown()
        # A reply or timeout callback may call close() while still holding
        # the emit lock; do not join workers from a callback context.
        if self._callback_depth == 0 and me not in workers:
            for worker in workers:
                if worker is not me:
                    worker.join(timeout=1.0)
        self.server.raise_worker_errors()


def build_backend(
    config: AppConfig,
    on_reply: ReplyCallback,
    on_failure: FailureCallback,
    *,
    grok_reply_port: int | None = None,
) -> Backend:
    """Build the backend named in config.

    ``grok_reply_port`` defaults to 8752. Tests pass 0 to bind an ephemeral
    loopback port.
    """
    if config.backend == "fake":
        return FakeBackend(on_reply, on_failure)
    if config.backend == "grok_webhook":
        # Imported here to avoid a cycle: grok_webhook imports BackendError.
        from piotr_voice_agent_bridge.grok_webhook import REPLY_PORT, GrokWebhookBackend

        settings = config.grok_webhook
        if settings is None:
            raise BackendError("grok_webhook settings are required")
        return GrokWebhookBackend(
            on_reply,
            on_failure,
            webhook_url=settings.webhook_url,
            api_key=settings.api_key,
            reply_port=grok_reply_port if grok_reply_port is not None else REPLY_PORT,
        )
    if config.backend == "openclaw":
        # Imported here to avoid a cycle: openclaw_backend imports BackendError.
        from piotr_voice_agent_bridge.openclaw_backend import OpenclawBackend

        settings = config.openclaw
        if settings is None:
            raise BackendError("openclaw settings are required")
        openclaw_backend = OpenclawBackend(
            on_reply,
            on_failure,
            base_url=settings.base_url,
            api_key=settings.api_key,
            model=settings.model,
            timeout_s=settings.timeout_seconds,
            session_idle_s=settings.session_idle_seconds,
            escalate_model=settings.escalate_model,
            escalate_leg1_timeout_s=settings.escalate_leg1_timeout_s,
            error_messages=settings.error_messages,
        )
        if config.grok_webhook is None:
            logger.info("grok_webhook is not configured; explicit Grok routing is inactive")
            return openclaw_backend
        from piotr_voice_agent_bridge.grok_webhook import REPLY_PORT, GrokWebhookBackend
        from piotr_voice_agent_bridge.routing import GrokReplyGate, RoutingBackend

        grok_settings = config.grok_webhook
        grok_reply_gate = GrokReplyGate(on_reply)
        try:
            grok_backend = GrokWebhookBackend(
                grok_reply_gate,
                on_failure,
                webhook_url=grok_settings.webhook_url,
                api_key=grok_settings.api_key,
                reply_port=grok_reply_port if grok_reply_port is not None else REPLY_PORT,
            )
        except Exception:
            openclaw_backend.close()
            raise
        logger.info("explicit Grok routing enabled (default=openclaw, grok=grok_webhook)")
        return RoutingBackend(
            default=openclaw_backend,
            grok=grok_backend,
            grok_reply_gate=grok_reply_gate,
        )
    assert_never(config.backend)
