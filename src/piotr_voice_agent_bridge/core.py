"""Bridge core: consume the hub, submit utterances, speak replies, apply guards."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import queue
import threading
import unicodedata
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from websockets.exceptions import ConnectionClosed, WebSocketException

from piotr_voice_agent_bridge.backend import Backend, BackendError, FailureKind
from piotr_voice_agent_bridge.clock import Clock, SystemClock
from piotr_voice_agent_bridge.config import DEFAULT_DEDUPE_WINDOW_S, DEFAULT_HUB_URL
from piotr_voice_agent_bridge.hub_client import COMMAND_REPLY_TIMEOUT_S, HubClient
from piotr_voice_agent_bridge.utterance import HistoryTurn, Utterance

logger = logging.getLogger(__name__)

HISTORY_TURNS = 6
HISTORY_TTL_S = 5 * 60
FALLBACK_S = 90.0
BUSY_RETRY_S = 1.0
BUSY_RETRY_FOR_S = 20.0
SUBMIT_RATE_PER_HOUR = 30
RATE_WINDOW_S = 3600.0
HANDOFF_LIMIT = 32
RECONNECT_INITIAL_S = 1.0
RECONNECT_MAX_S = 30.0
RECONNECT_STABLE_S = 5.0
FALLBACK_NO_REPLY = "Przepraszam, nie dostałem odpowiedzi."
FALLBACK_FAILURE = "Nie mogę teraz połączyć się z asystentem."

_HUB_TRANSPORT_ERRORS = (
    TimeoutError,
    OSError,
    ConnectionError,
    ConnectionClosed,
    WebSocketException,
)

BackendFactory = Callable[
    [Callable[[str, str], None], Callable[[str, FailureKind], None]],
    Backend,
]


@dataclass
class _ReplyItem:
    utterance_id: str
    text: str


@dataclass
class _FailureItem:
    utterance_id: str
    kind: FailureKind


@dataclass
class _Pending:
    utterance: Utterance
    fallback_spoken: bool = False
    task: asyncio.Task[None] | None = None


@dataclass
class _SatelliteHistory:
    turns: deque[HistoryTurn] = field(default_factory=deque)
    last_turn_at: float = 0.0


class Handoff:
    """Bounded, non-blocking handoff from worker threads onto the event loop."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        handler: Callable[[_ReplyItem | _FailureItem], Any],
        *,
        limit: int = HANDOFF_LIMIT,
    ) -> None:
        self._loop = loop
        self._handler = handler
        self._queue: queue.Queue[_ReplyItem | _FailureItem] = queue.Queue(maxsize=limit)
        self._closed = False
        self._lock = threading.Lock()
        self._drain_task: asyncio.Task[None] | None = None
        self._item_tasks: set[asyncio.Task[None]] = set()
        # Test-only: optional pause after the closed-check, before enqueue.
        self._before_enqueue: Callable[[], None] | None = None

    def close(self) -> None:
        with self._lock:
            self._closed = True
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        for task in list(self._item_tasks):
            task.cancel()

    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def submit(self, item: _ReplyItem | _FailureItem) -> bool:
        """Enqueue ``item``. Return False if closed or full (never blocks)."""
        with self._lock:
            if self._closed:
                return False
        if self._before_enqueue is not None:
            self._before_enqueue()
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            logger.warning("handoff full; dropping event for %s", _item_id(item))
            return False
        try:
            self._loop.call_soon_threadsafe(self._ensure_drain)
        except RuntimeError:
            logger.warning("event loop closed; dropping event for %s", _item_id(item))
            return False
        return True

    def _ensure_drain(self) -> None:
        if self._drain_task is None or self._drain_task.done():
            self._drain_task = self._loop.create_task(self._drain(), name="handoff-drain")

    async def _drain(self) -> None:
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                return
            # A closed-check here (and in _run_item) would also drop a late
            # enqueue, but then _on_handoff's closed-check would be unreachable
            # in tests. close() already drains the queue; a sneaked item is
            # ignored by _on_handoff when the bridge is closed.
            task = self._loop.create_task(self._run_item(item), name="handoff-item")
            self._item_tasks.add(task)
            task.add_done_callback(self._item_tasks.discard)

    async def _run_item(self, item: _ReplyItem | _FailureItem) -> None:
        await self._handler(item)


def _item_id(item: _ReplyItem | _FailureItem) -> str:
    return item.utterance_id


class Bridge:
    """The backend-agnostic core in design.md §3."""

    def __init__(
        self,
        *,
        hub_url: str = DEFAULT_HUB_URL,
        backend_factory: BackendFactory,
        clock: Clock | None = None,
        handoff_limit: int = HANDOFF_LIMIT,
        dedupe_window_s: float = DEFAULT_DEDUPE_WINDOW_S,
    ) -> None:
        self._hub_url = hub_url
        self._backend_factory = backend_factory
        self._clock: Clock = clock or SystemClock()
        self._handoff_limit = handoff_limit
        self._dedupe_window_s = dedupe_window_s
        self._connected_at: float | None = None
        self._stop: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread_id: int | None = None
        self._handoff: Handoff | None = None
        self._backend: Backend | None = None
        self._client: HubClient | None = None
        self._closed = False
        self._areas: dict[str, str] = {}
        self._history: dict[str, _SatelliteHistory] = {}
        self._recent_submits: deque[tuple[str, float]] = deque()
        self._rate_times: deque[float] = deque()
        self._pending: dict[str, _Pending] = {}

    @property
    def loop_thread_id(self) -> int | None:
        """The thread that runs the event loop, once ``run`` has started."""
        return self._loop_thread_id

    async def run(self) -> None:
        """Connect, serve, and reconnect until ``close``."""
        self._loop = asyncio.get_running_loop()
        self._loop_thread_id = threading.get_ident()
        self._stop = asyncio.Event()
        self._handoff = Handoff(self._loop, self._on_handoff, limit=self._handoff_limit)
        self._backend = self._backend_factory(self._on_reply, self._on_failure)
        self._reconnect_backoff = RECONNECT_INITIAL_S
        try:
            while not self._closed:
                try:
                    await self._connect_and_serve()
                except asyncio.CancelledError:
                    raise
                except _HUB_TRANSPORT_ERRORS:
                    if self._closed:
                        break
                    logger.exception("hub session ended; reconnecting")
                else:
                    if self._closed:
                        break
                    logger.info("hub disconnected; reconnecting")
                connected_at = self._connected_at
                if (
                    connected_at is not None
                    and self._clock.now - connected_at >= RECONNECT_STABLE_S
                ):
                    self._reconnect_backoff = RECONNECT_INITIAL_S
                await self._sleep_or_stop(self._reconnect_backoff)
                if self._closed:
                    break
                self._reconnect_backoff = min(self._reconnect_backoff * 2, RECONNECT_MAX_S)
        finally:
            await self._shutdown()

    async def close(self) -> None:
        """Stop the core. Callbacks after this returns are ignored and not spoken."""
        self._closed = True
        if self._stop is not None:
            self._stop.set()
        if self._handoff is not None:
            self._handoff.close()
        if self._backend is not None:
            self._backend.close()
            self._backend = None
        for pending in list(self._pending.values()):
            if pending.task is not None:
                pending.task.cancel()
        # Leave pending in place so a racing handoff still sees the utterance
        # and is dropped by _on_handoff's closed-check, not by a missing entry.
        client, self._client = self._client, None
        if client is not None:
            await client.close()

    async def _sleep_or_stop(self, seconds: float) -> None:
        if self._closed or seconds <= 0:
            return
        stop = self._stop
        if stop is None:
            await self._clock.sleep(seconds)
            return
        sleep_task = asyncio.create_task(self._clock.sleep(seconds))
        stop_task = asyncio.create_task(stop.wait())
        _done, pending = await asyncio.wait(
            {sleep_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def _on_reply(self, utterance_id: str, text: str) -> None:
        if self._handoff is None:
            return
        self._handoff.submit(_ReplyItem(utterance_id, text))

    def _on_failure(self, utterance_id: str, kind: FailureKind) -> None:
        if self._handoff is None:
            return
        self._handoff.submit(_FailureItem(utterance_id, kind))

    async def _connect_and_serve(self) -> None:
        self._connected_at = None
        client = HubClient(self._hub_url)
        try:
            await client.connect()
            if self._closed:
                return
            self._connected_at = self._clock.now
            self._client = client
            logger.info("connected to the hub")
            async for event in client.events():
                if self._closed:
                    return
                typ = event.get("type")
                if typ == "_disconnected":
                    return
                await self._handle_event(event)
        finally:
            if self._client is client:
                self._client = None
            await client.close()

    async def _handle_event(self, event: dict[str, Any]) -> None:
        typ = event.get("type")
        satellite = event.get("satellite")
        data = event.get("data")
        if typ == "satellite" and isinstance(satellite, str) and isinstance(data, dict):
            area = data.get("area")
            if isinstance(area, str) and area:
                self._areas[satellite] = area
            return
        if typ != "transcript_final":
            return
        if not isinstance(satellite, str) or not satellite or not isinstance(data, dict):
            logger.warning("ignoring malformed transcript_final")
            return
        # Release first so the hub does not play its 30 s timeout cue.
        await self._release(satellite)
        utterance_id = data.get("utterance_id")
        text = data.get("text")
        follow_up = data.get("follow_up", False)
        if not isinstance(utterance_id, str) or not utterance_id:
            logger.warning("transcript_final missing utterance_id; released only")
            return
        if not isinstance(text, str) or not text:
            logger.info("Satellite[%s] empty text; released only", satellite)
            return
        if not isinstance(follow_up, bool):
            follow_up = False
        speaker = _speaker_name(data.get("speaker"))
        area = self._areas.get(satellite)
        if area is None:
            logger.warning("Satellite[%s] area unknown; released only", satellite)
            return
        now = self._clock.now
        normalized = normalize_utterance_text(text)
        if not normalized:
            logger.info("Satellite[%s] empty text; released only", satellite)
            return
        if self._is_duplicate(normalized, now):
            logger.info(
                "Satellite[%s] duplicate text within %.0fs; not submitted",
                satellite,
                self._dedupe_window_s,
            )
            return
        if self._rate_limited(now):
            logger.info("submit rate cap reached; not submitting %s", utterance_id)
            return
        history = self._history_for(satellite, now)
        utterance = Utterance(
            utterance_id=utterance_id,
            satellite=satellite,
            area=area,
            text=text,
            speaker=speaker,
            follow_up=follow_up,
            history=history,
        )
        if self._backend is None:
            return
        self._rate_times.append(now)
        try:
            self._backend.submit(utterance)
        except BackendError:
            self._remember_submit(normalized, now)
            logger.info("backend refused submit for %s; speaking failure fallback", utterance_id)
            await self._speak_fallback(utterance, FALLBACK_FAILURE)
            return
        self._remember_submit(normalized, now)
        pending = _Pending(utterance=utterance)
        pending.task = asyncio.create_task(
            self._silence_watch(utterance_id), name=f"fallback-{utterance_id}"
        )
        self._pending[utterance_id] = pending
        logger.info("Satellite[%s] submitted %s", satellite, utterance_id)

    async def _silence_watch(self, utterance_id: str) -> None:
        try:
            await self._clock.sleep(FALLBACK_S)
        except asyncio.CancelledError:
            return
        pending = self._pending.get(utterance_id)
        if pending is None or self._closed:
            return
        pending.fallback_spoken = True
        logger.info("no reply for %s within %.0fs; speaking fallback", utterance_id, FALLBACK_S)
        await self._speak_fallback(pending.utterance, FALLBACK_NO_REPLY)
        self._pending.pop(utterance_id, None)

    async def _on_handoff(self, item: _ReplyItem | _FailureItem) -> None:
        if self._closed:
            return
        pending = self._pending.get(item.utterance_id)
        if pending is None:
            logger.info("dropping late or unknown event for %s", item.utterance_id)
            return
        if pending.fallback_spoken:
            logger.info("dropping late event for %s after fallback", item.utterance_id)
            return
        self._pending.pop(item.utterance_id, None)
        if pending.task is not None:
            pending.task.cancel()
        if isinstance(item, _FailureItem):
            logger.info("backend failure %s for %s", item.kind, item.utterance_id)
            await self._speak_fallback(pending.utterance, FALLBACK_FAILURE)
            return
        logger.info(
            "Satellite[%s] speaking reply for %s",
            pending.utterance.satellite,
            item.utterance_id,
        )
        spoken = await self._speak(pending.utterance.satellite, item.text)
        if spoken:
            self._record_exchange(pending.utterance, item.text)

    async def _speak_fallback(self, utterance: Utterance, text: str) -> None:
        spoken = await self._speak(utterance.satellite, text)
        if spoken:
            self._record_exchange(utterance, text)

    async def _release(self, satellite: str) -> None:
        client = self._client
        if client is None or self._closed:
            return
        try:
            await client.send_command("release", satellite)
        except _HUB_TRANSPORT_ERRORS:
            logger.warning("failed to send release for %s", satellite, exc_info=True)

    async def _speak(self, satellite: str, text: str) -> bool:
        """Send speak with listen_after, retrying busy for up to 20 s. Return True if acked."""
        deadline = self._clock.now + BUSY_RETRY_FOR_S
        first = True
        while not self._closed:
            if not first:
                remaining = deadline - self._clock.now
                if remaining <= 0:
                    logger.warning("giving up speak to %s after busy retries", satellite)
                    return False
                await self._clock.sleep(min(BUSY_RETRY_S, remaining))
                if self._closed:
                    return False
                if self._clock.now >= deadline:
                    logger.warning("giving up speak to %s after busy retries", satellite)
                    return False
            first = False
            client = self._client
            if client is None:
                await self._clock.sleep(BUSY_RETRY_S)
                if self._clock.now >= deadline:
                    logger.warning("giving up speak to %s; hub disconnected", satellite)
                    return False
                continue
            try:
                command_id = await client.send_command(
                    "speak",
                    satellite,
                    {"text": text, "listen_after": True},
                    expect_reply=True,
                )
            except _HUB_TRANSPORT_ERRORS:
                logger.warning(
                    "speak to %s failed to send; will retry if time remains",
                    satellite,
                    exc_info=True,
                )
                continue
            try:
                reply = await client.wait_reply(command_id, timeout_s=COMMAND_REPLY_TIMEOUT_S)
            except _HUB_TRANSPORT_ERRORS:
                logger.warning(
                    "speak to %s acknowledgement not received; not retrying",
                    satellite,
                    exc_info=True,
                )
                return False
            if reply.get("type") == "ack":
                return True
            code = None
            data = reply.get("data")
            if isinstance(data, dict):
                code = data.get("code")
            if code != "busy":
                logger.warning("speak to %s error %s", satellite, code)
                return False
            logger.info("Satellite[%s] busy; retrying speak", satellite)
        return False

    def _is_duplicate(self, text: str, now: float) -> bool:
        cutoff = now - self._dedupe_window_s
        while self._recent_submits and self._recent_submits[0][1] < cutoff:
            self._recent_submits.popleft()
        return any(stored == text for stored, when in self._recent_submits if when >= cutoff)

    def _remember_submit(self, text: str, now: float) -> None:
        self._recent_submits.append((text, now))

    def _rate_limited(self, now: float) -> bool:
        cutoff = now - RATE_WINDOW_S
        while self._rate_times and self._rate_times[0] < cutoff:
            self._rate_times.popleft()
        return len(self._rate_times) >= SUBMIT_RATE_PER_HOUR

    def _history_for(self, satellite: str, now: float) -> tuple[HistoryTurn, ...]:
        bucket = self._history.get(satellite)
        if bucket is None:
            return ()
        if now - bucket.last_turn_at >= HISTORY_TTL_S:
            del self._history[satellite]
            return ()
        return tuple(bucket.turns)

    def _record_exchange(self, utterance: Utterance, reply_text: str) -> None:
        if not reply_text:
            return
        now = self._clock.now
        bucket = self._history.get(utterance.satellite)
        if bucket is None or now - bucket.last_turn_at >= HISTORY_TTL_S:
            bucket = _SatelliteHistory()
            self._history[utterance.satellite] = bucket
        bucket.turns.append(HistoryTurn(role="user", text=utterance.text))
        bucket.turns.append(HistoryTurn(role="assistant", text=reply_text))
        while len(bucket.turns) > HISTORY_TURNS * 2:
            bucket.turns.popleft()
        bucket.last_turn_at = now

    async def _shutdown(self) -> None:
        if not self._closed:
            await self.close()


def normalize_utterance_text(text: str) -> str:
    """Casefold, strip punctuation, and collapse whitespace for dedupe keys."""
    folded = text.casefold()
    stripped = "".join(ch for ch in folded if not unicodedata.category(ch).startswith("P"))
    return " ".join(stripped.split())


def _speaker_name(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, dict):
        name = value.get("name")
        if isinstance(name, str) and name:
            return name
    return None
