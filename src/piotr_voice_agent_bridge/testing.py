"""Test-only transport doubles used by FakeBackend and the contract suite."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Literal

from piotr_voice_agent_bridge.utterance import Utterance

AcceptResult = Literal["opened", "shutdown", "timeout", "refused", "unreachable"]
ArmedError = Literal["refused", "unreachable", "timeout"]


def _resolve_waiter(fut: asyncio.Future[None]) -> None:
    if not fut.done():
        fut.set_result(None)


class TestClock:
    """Test-only clock that tests can advance without sleeping."""

    __test__ = False

    def __init__(self, now: float = 0.0) -> None:
        self.now = now
        self._waiters: list[tuple[float, asyncio.Future[None]]] = []

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds
        remaining: list[tuple[float, asyncio.Future[None]]] = []
        for deadline, fut in self._waiters:
            if fut.done():
                continue
            if self.now >= deadline:
                fut.get_loop().call_soon_threadsafe(_resolve_waiter, fut)
            else:
                remaining.append((deadline, fut))
        self._waiters = remaining

    async def sleep(self, seconds: float) -> None:
        if seconds <= 0:
            return
        deadline = self.now + seconds
        fut = asyncio.get_running_loop().create_future()
        self._waiters.append((deadline, fut))
        if self.now >= deadline:
            _resolve_waiter(fut)
        try:
            await fut
        except asyncio.CancelledError:
            if not fut.done():
                fut.cancel()
            raise


class Gate:
    """Test-only transport gate.

    ``wait`` blocks (with a timeout) until ``open`` or ``shutdown``. This holds
    the fake transport the way a real HTTP server would hold a request, so a
    worker that hits the server before the test opens the gate waits instead
    of raising in that thread.
    """

    def __init__(self, timeout_s: float = 5.0, *, start_open: bool = True) -> None:
        self._opened = threading.Event()
        self._shutdown = threading.Event()
        self._released = threading.Event()
        self._timeout_s = timeout_s
        self._waiters = 0
        self._waiters_lock = threading.Lock()
        if start_open:
            self.open()

    @property
    def is_open(self) -> bool:
        return self._opened.is_set()

    def open(self) -> None:
        self._opened.set()
        self._released.set()

    def hold(self) -> None:
        """Close the gate again so later requests wait."""
        self._opened.clear()
        if not self._shutdown.is_set():
            self._released.clear()

    def shutdown(self) -> None:
        self._shutdown.set()
        self._released.set()

    def wait(self, timeout_s: float | None = None) -> Literal["opened", "shutdown", "timeout"]:
        """Block until the gate opens, is shut down, or the timeout expires."""
        if self._opened.is_set():
            return "opened"
        if self._shutdown.is_set():
            return "shutdown"
        timeout = self._timeout_s if timeout_s is None else timeout_s
        with self._waiters_lock:
            self._waiters += 1
        try:
            self._released.wait(timeout=timeout)
            if self._opened.is_set():
                return "opened"
            if self._shutdown.is_set():
                return "shutdown"
            return "timeout"
        finally:
            with self._waiters_lock:
                self._waiters -= 1

    def wait_held(self, count: int = 1, *, timeout_s: float = 1.0) -> None:
        """Wait until ``count`` callers are blocked in ``wait``."""
        deadline = time.monotonic() + timeout_s
        while True:
            with self._waiters_lock:
                if self._waiters >= count:
                    return
            if time.monotonic() >= deadline:
                raise AssertionError("transport did not wait on the closed gate")
            time.sleep(0.01)


class FakeServer:
    """Test-only fake remote: payloads the adapter handed to its transport."""

    def __init__(self, *, gate_open: bool = True, gate_timeout_s: float = 5.0) -> None:
        self.received: list[Utterance] = []
        self.gate_timeout_s = gate_timeout_s
        self.gate = Gate(timeout_s=gate_timeout_s, start_open=gate_open)
        self.clock = TestClock()
        self._lock = threading.Lock()
        self._worker_errors: list[BaseException] = []
        self._armed_error: ArmedError | None = None

    def arm_error(self, kind: ArmedError) -> None:
        """Fail the next accept before the remote receives a payload."""
        with self._lock:
            self._armed_error = kind

    def accept(self, utterance: Utterance) -> AcceptResult:
        """Hold the request until the gate opens, shuts down, or the deadline elapses.

        The deadline follows both the injected clock and wall time, so tests can
        expire a request by advancing ``clock`` without sleeping the timeout.
        """
        del utterance
        try:
            with self._lock:
                if self._armed_error is not None:
                    kind, self._armed_error = self._armed_error, None
                    return kind
            clock_deadline = self.clock.now + self.gate_timeout_s
            wall_deadline = time.monotonic() + self.gate_timeout_s
            while True:
                remaining = min(
                    0.02,
                    clock_deadline - self.clock.now,
                    wall_deadline - time.monotonic(),
                )
                if remaining <= 0:
                    return "timeout"
                result = self.gate.wait(timeout_s=remaining)
                if self.clock.now >= clock_deadline or time.monotonic() >= wall_deadline:
                    return "timeout"
                if result != "timeout":
                    return result
        except BaseException as exc:
            self.record_worker_error(exc)
            return "shutdown"

    def record_received(self, utterance: Utterance) -> None:
        with self._lock:
            self.received.append(utterance)

    def record_worker_error(self, exc: BaseException) -> None:
        with self._lock:
            self._worker_errors.append(exc)

    def raise_worker_errors(self) -> None:
        with self._lock:
            errors = list(self._worker_errors)
        if errors:
            raise errors[0]

    def wait_received(self, count: int = 1, *, timeout_s: float = 1.0) -> None:
        deadline = time.monotonic() + timeout_s
        while True:
            self.raise_worker_errors()
            with self._lock:
                got = len(self.received)
            if got >= count:
                return
            if time.monotonic() >= deadline:
                raise AssertionError("transport did not receive the payload in time")
            time.sleep(0.01)
