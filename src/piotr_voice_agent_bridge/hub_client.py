"""WebSocket client for the voice hub consumer API."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlparse

from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import ConnectionClosed

from piotr_voice_agent_bridge.config import ConfigError

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 5.0
COMMAND_REPLY_TIMEOUT_S = 5.0
SEND_TIMEOUT_S = 5.0
MAX_COMMAND_ID_CHARS = 128
EVENT_QUEUE_SIZE = 256


def validate_hub_url(url: str) -> str:
    """Return ``url`` if it is a loopback ``ws``/``wss`` URL, else raise ConfigError."""
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 0x7F for ch in url):
        raise ConfigError("hub.websocket_url contains whitespace or control characters")
    try:
        parsed = urlparse(url)
        _ = parsed.port
        hostname = parsed.hostname
    except ValueError:
        raise ConfigError("hub.websocket_url is not a valid URL") from None
    if parsed.username is not None or parsed.password is not None:
        raise ConfigError("hub.websocket_url must not include userinfo")
    if parsed.scheme not in {"ws", "wss"} or hostname not in _LOOPBACK_HOSTS:
        raise ConfigError("hub.websocket_url must be a loopback ws or wss URL")
    if not parsed.path:
        raise ConfigError("hub.websocket_url must include a path")
    return url


class HubClient:
    """One connection to the hub. The bridge reconnects by creating a new client."""

    def __init__(self, url: str) -> None:
        self.url = validate_hub_url(url)
        self._connection: Any = None
        self._replies: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._events: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=EVENT_QUEUE_SIZE)
        self._reader: asyncio.Task[None] | None = None
        self._reader_done = asyncio.Event()
        self._next_id = 0
        self._closed = False

    async def connect(self) -> None:
        self._connection = await asyncio.wait_for(
            _LoopbackConnect(self.url, proxy=None, open_timeout=CONNECT_TIMEOUT_S),
            timeout=CONNECT_TIMEOUT_S,
        )
        self._reader_done = asyncio.Event()
        self._reader = asyncio.create_task(self._read_forever(), name="hub-reader")

    async def close(self) -> None:
        self._closed = True
        self._reader_done.set()
        try:
            if self._reader is not None:
                self._reader.cancel()
                try:
                    await self._reader
                except (asyncio.CancelledError, ConnectionClosed):
                    pass
                except Exception:
                    logger.debug("hub reader ended with error", exc_info=True)
                self._reader = None
        finally:
            await self._close_connection()
            for fut in self._replies.values():
                if not fut.done():
                    fut.cancel()
            self._replies.clear()

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        while not self._closed:
            event = await self._next_event()
            if event is None:
                return
            if event.get("type") == "_disconnected":
                return
            yield event

    async def send_command(
        self,
        typ: str,
        satellite: str,
        data: dict[str, Any] | None = None,
        *,
        expect_reply: bool = False,
    ) -> str:
        """Send a command and return its client id. Does not wait for ack."""
        if self._connection is None:
            raise RuntimeError("hub client is not connected")
        self._next_id += 1
        command_id = f"c{self._next_id}"
        if len(command_id) > MAX_COMMAND_ID_CHARS:
            raise RuntimeError("command id overflowed")
        if expect_reply:
            self._replies[command_id] = asyncio.get_running_loop().create_future()
        payload = {
            "type": typ,
            "id": command_id,
            "satellite": satellite,
            "data": data or {},
        }
        try:
            await asyncio.wait_for(
                self._connection.send(json.dumps(payload, ensure_ascii=False)),
                timeout=SEND_TIMEOUT_S,
            )
        except TimeoutError:
            logger.warning("hub send timed out; closing connection")
            await self._close_connection()
            raise
        return command_id

    async def wait_reply(
        self, command_id: str, *, timeout_s: float = COMMAND_REPLY_TIMEOUT_S
    ) -> dict[str, Any]:
        fut = self._replies.get(command_id)
        if fut is None:
            raise RuntimeError(f"no pending reply for {command_id}")
        try:
            return await asyncio.wait_for(asyncio.shield(fut), timeout=timeout_s)
        finally:
            self._replies.pop(command_id, None)

    async def _close_connection(self) -> None:
        connection = self._connection
        self._connection = None
        if connection is None:
            return
        try:
            await asyncio.wait_for(connection.close(), timeout=SEND_TIMEOUT_S)
        except Exception:
            logger.debug("error closing hub connection", exc_info=True)

    async def _next_event(self) -> dict[str, Any] | None:
        while not self._closed:
            try:
                return self._events.get_nowait()
            except asyncio.QueueEmpty:
                if self._reader_done.is_set():
                    return None
            get_task = asyncio.create_task(self._events.get())
            done_task = asyncio.create_task(self._reader_done.wait())
            _done, pending = await asyncio.wait(
                {get_task, done_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            if get_task.done() and not get_task.cancelled():
                return get_task.result()
        return None

    async def _read_forever(self) -> None:
        assert self._connection is not None
        try:
            async for raw in self._connection:
                if not isinstance(raw, str):
                    logger.debug("ignoring binary hub message")
                    continue
                try:
                    message = json.loads(raw)
                except json.JSONDecodeError:
                    logger.warning("ignoring non-JSON hub message")
                    continue
                if not isinstance(message, dict):
                    logger.warning("ignoring non-object hub message")
                    continue
                typ = message.get("type")
                if not isinstance(typ, str):
                    logger.warning("ignoring hub message with invalid type")
                    continue
                if typ in {"ack", "error"}:
                    reply_to = message.get("reply_to")
                    fut = self._replies.get(reply_to) if isinstance(reply_to, str) else None
                    if fut is not None and not fut.done():
                        fut.set_result(message)
                    continue
                try:
                    self._events.put_nowait(message)
                except asyncio.QueueFull:
                    logger.warning("event queue full; dropping hub event type=%s", typ)
        except ConnectionClosed:
            if not self._closed:
                logger.info("hub connection closed")
            raise
        finally:
            self._reader_done.set()
            try:
                self._events.put_nowait({"type": "_disconnected"})
            except asyncio.QueueFull:
                pass


def _is_loopback_hub_target(url: str) -> bool:
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
    except ValueError:
        return False
    # Handshake redirects may use http/https in Location; treat them as ws/wss.
    return parsed.scheme in {"ws", "wss", "http", "https"} and hostname in _LOOPBACK_HOSTS


class _LoopbackConnect(ws_connect):
    """Connect without a proxy and refuse redirects that leave loopback."""

    def process_redirect(self, exc: Exception) -> Exception | str:
        result = super().process_redirect(exc)
        if isinstance(result, str) and not _is_loopback_hub_target(result):
            return ConfigError("hub redirect is not a loopback URL")
        return result
