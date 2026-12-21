"""Local fake hub WebSocket server for tests. Binds 127.0.0.1 to an ephemeral port."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Literal

from websockets.asyncio.server import Server, ServerConnection, serve

logger = logging.getLogger(__name__)

SpeakMode = Literal["ack", "busy", "busy_then_ack", "silent"]


class FakeHub:
    """A minimal consumer-API stand-in: events in, commands recorded, acks/busy out."""

    def __init__(self, *, auto_finish_playback: bool = True) -> None:
        self.url = ""
        self.commands: list[dict[str, Any]] = []
        self.busy_rejections: list[dict[str, Any]] = []
        self._server: Server | None = None
        self._connection: ServerConnection | None = None
        self._connected = asyncio.Event()
        self._command_event = asyncio.Event()
        self._speak_mode: SpeakMode = "ack"
        self._busy_left = 0
        self._playback_n = 0
        self._auto_finish_playback = auto_finish_playback
        self._open_playbacks: dict[str, str] = {}

    async def start(self) -> FakeHub:
        self._server = await serve(
            self._handle, "127.0.0.1", 0, process_request=self._process_request
        )
        sockets = self._server.sockets
        if not sockets:
            raise RuntimeError("fake hub server has no sockets")
        port = next(iter(sockets)).getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}/ws"
        return self

    async def aclose(self) -> None:
        if self._connection is not None:
            await self._connection.close()
            self._connection = None
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    def set_speak_mode(self, mode: SpeakMode, *, busy_times: int = 1) -> None:
        self._speak_mode = mode
        self._busy_left = busy_times

    async def wait_connected(self, timeout_s: float = 1.0) -> None:
        await asyncio.wait_for(self._connected.wait(), timeout=timeout_s)

    async def drop_client(self) -> None:
        if self._connection is not None:
            await self._connection.close()
            self._connection = None
        self._connected.clear()

    async def send_satellite(self, satellite: str, area: str, *, state: str = "idle") -> None:
        await self._send(
            {
                "type": "satellite",
                "satellite": satellite,
                "ts": "2026-11-29T00:00:00.000Z",
                "data": {"area": area, "connected": True, "state": state},
            }
        )

    async def send_transcript(
        self,
        *,
        satellite: str,
        utterance_id: str,
        text: str,
        follow_up: bool = False,
        speaker: str | None = "Piotr",
        raw_text: str | None = None,
    ) -> None:
        speaker_obj = None if speaker is None else {"name": speaker, "confidence": 0.9}
        await self._send(
            {
                "type": "transcript_final",
                "satellite": satellite,
                "ts": "2026-11-29T00:00:00.000Z",
                "data": {
                    "utterance_id": utterance_id,
                    "text": text,
                    "raw_text": raw_text or text,
                    "follow_up": follow_up,
                    "speaker": speaker_obj,
                    "audio_ms": 1000,
                },
            }
        )

    async def wait_command(self, typ: str, *, timeout_s: float = 1.0) -> dict[str, Any]:
        deadline = asyncio.get_running_loop().time() + timeout_s
        while True:
            for command in self.commands:
                if command.get("type") == typ:
                    return command
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise AssertionError(f"hub did not receive a {typ!r} command in time")
            self._command_event.clear()
            try:
                await asyncio.wait_for(self._command_event.wait(), timeout=remaining)
            except TimeoutError:
                raise AssertionError(f"hub did not receive a {typ!r} command in time") from None

    def commands_of(self, typ: str) -> list[dict[str, Any]]:
        return [command for command in self.commands if command.get("type") == typ]

    async def wait_n(self, typ: str, count: int, *, timeout_s: float = 1.0) -> list[dict[str, Any]]:
        deadline = asyncio.get_running_loop().time() + timeout_s
        while True:
            found = self.commands_of(typ)
            if len(found) >= count:
                return found
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise AssertionError(
                    f"hub received {len(found)} {typ!r} command(s), expected {count}"
                )
            self._command_event.clear()
            try:
                await asyncio.wait_for(self._command_event.wait(), timeout=remaining)
            except TimeoutError:
                found = self.commands_of(typ)
                raise AssertionError(
                    f"hub received {len(found)} {typ!r} command(s), expected {count}"
                ) from None

    async def send_playback_finished(
        self,
        satellite: str,
        playback_id: str,
        *,
        listening_for_follow_up: bool = False,
    ) -> None:
        if self._open_playbacks.get(satellite) == playback_id:
            del self._open_playbacks[satellite]
        await self._send(
            {
                "type": "playback_finished",
                "satellite": satellite,
                "ts": "2026-11-29T00:00:00.000Z",
                "data": {
                    "playback_id": playback_id,
                    "listening_for_follow_up": listening_for_follow_up,
                },
            }
        )

    async def send_raw(self, message: dict[str, Any]) -> None:
        await self._send(message)

    async def _send(self, message: dict[str, Any]) -> None:
        await self.wait_connected()
        assert self._connection is not None
        await self._connection.send(json.dumps(message, ensure_ascii=False))

    async def _process_request(self, connection: object, request: object) -> Any:
        path = getattr(request, "path", "")
        if path != "/ws":
            return (404, [], b"not found")
        return None

    async def _handle(self, connection: ServerConnection) -> None:
        self._connection = connection
        self._connected.set()
        try:
            async for raw in connection:
                if not isinstance(raw, str):
                    continue
                try:
                    command = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(command, dict):
                    continue
                self.commands.append(command)
                self._command_event.set()
                await self._reply(connection, command)
        finally:
            if self._connection is connection:
                self._connection = None
                self._connected.clear()

    async def _reply(self, connection: ServerConnection, command: dict[str, Any]) -> None:
        typ = command.get("type")
        command_id = command.get("id")
        satellite = command.get("satellite")
        if typ == "release":
            await connection.send(
                json.dumps(
                    {"type": "ack", "reply_to": command_id, "satellite": satellite, "data": {}}
                )
            )
            return
        if typ == "speak" and self._speak_mode == "silent":
            return
        if typ != "speak":
            await connection.send(
                json.dumps(
                    {
                        "type": "error",
                        "reply_to": command_id,
                        "satellite": satellite,
                        "data": {"code": "bad_request", "message": "unsupported"},
                    }
                )
            )
            return
        is_open = isinstance(satellite, str) and satellite in self._open_playbacks
        if (
            is_open
            or self._speak_mode == "busy"
            or (self._speak_mode == "busy_then_ack" and self._busy_left > 0)
        ):
            if not is_open:
                self._busy_left = max(0, self._busy_left - 1)
            self.busy_rejections.append(command)
            await connection.send(
                json.dumps(
                    {
                        "type": "error",
                        "reply_to": command_id,
                        "satellite": satellite,
                        "data": {"code": "busy", "message": "busy"},
                    }
                )
            )
            return
        self._playback_n += 1
        playback_id = f"pb-{self._playback_n}"
        await connection.send(
            json.dumps(
                {
                    "type": "ack",
                    "reply_to": command_id,
                    "satellite": satellite,
                    "data": {"playback_id": playback_id},
                }
            )
        )
        if self._auto_finish_playback:
            data = command.get("data")
            listen_after = (
                bool(data.get("listen_after", False)) if isinstance(data, dict) else False
            )
            await connection.send(
                json.dumps(
                    {
                        "type": "playback_finished",
                        "satellite": satellite,
                        "ts": "2026-11-29T00:00:00.000Z",
                        "data": {
                            "playback_id": playback_id,
                            "listening_for_follow_up": listen_after,
                        },
                    }
                )
            )
        elif isinstance(satellite, str):
            self._open_playbacks[satellite] = playback_id
