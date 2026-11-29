"""WebSocket client for the voice hub consumer API."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlparse

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from piotr_voice_agent_bridge.config import ConfigError

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 5.0
COMMAND_REPLY_TIMEOUT_S = 5.0
MAX_COMMAND_ID_CHARS = 128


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
        self._events: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        self._reader: asyncio.Task[None] | None = None
        self._next_id = 0
        self._closed = False

    async def connect(self) -> None:
        self._connection = await asyncio.wait_for(connect(self.url), timeout=CONNECT_TIMEOUT_S)
        self._reader = asyncio.create_task(self._read_forever(), name="hub-reader")

    async def close(self) -> None:
        self._closed = True
        if self._reader is not None:
            self._reader.cancel()
            try:
                await self._reader
            except (asyncio.CancelledError, ConnectionClosed):
                pass
            self._reader = None
        if self._connection is not None:
            await self._connection.close()
            self._connection = None
        for fut in self._replies.values():
            if not fut.done():
                fut.cancel()
        self._replies.clear()

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        while not self._closed:
            event = await self._events.get()
            yield event

    async def send_command(
        self,
        typ: str,
        satellite: str,
        data: dict[str, Any] | None = None,
    ) -> str:
        """Send a command and return its client id. Does not wait for ack."""
        if self._connection is None:
            raise RuntimeError("hub client is not connected")
        self._next_id += 1
        command_id = f"c{self._next_id}"
        if len(command_id) > MAX_COMMAND_ID_CHARS:
            raise RuntimeError("command id overflowed")
        loop = asyncio.get_running_loop()
        self._replies[command_id] = loop.create_future()
        payload = {
            "type": typ,
            "id": command_id,
            "satellite": satellite,
            "data": data or {},
        }
        await self._connection.send(json.dumps(payload, ensure_ascii=False))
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
            try:
                self._events.put_nowait({"type": "_disconnected"})
            except asyncio.QueueFull:
                pass
