"""Hub client tests against a local fake hub WebSocket server."""

from __future__ import annotations

import asyncio

import pytest
from fake_hub import FakeHub
from websockets.asyncio.server import serve
from websockets.datastructures import Headers
from websockets.http11 import Response

from piotr_voice_agent_bridge.config import ConfigError
from piotr_voice_agent_bridge.hub_client import EVENT_QUEUE_SIZE, HubClient


def test_events_end_when_queue_is_full_on_disconnect() -> None:
    async def body() -> None:
        hub = FakeHub()
        await hub.start()
        client = HubClient(hub.url)
        try:
            await client.connect()
            await hub.wait_connected()
            for index in range(EVENT_QUEUE_SIZE + 8):
                await hub.send_satellite(f"sat-{index}", "kitchen")
            await asyncio.sleep(0.05)
            await hub.drop_client()

            async def drain() -> int:
                count = 0
                async for _event in client.events():
                    count += 1
                return count

            count = await asyncio.wait_for(drain(), timeout=1.0)
            assert count == EVENT_QUEUE_SIZE
        finally:
            await client.close()
            await hub.aclose()

    asyncio.run(body())


def test_connect_ignores_proxy_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "http_proxy",
        "https_proxy",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ws_proxy",
        "wss_proxy",
        "WS_PROXY",
        "WSS_PROXY",
        "all_proxy",
        "ALL_PROXY",
    ):
        monkeypatch.setenv(name, "http://127.0.0.1:1")

    async def body() -> None:
        hub = FakeHub()
        await hub.start()
        client = HubClient(hub.url)
        try:
            await asyncio.wait_for(client.connect(), timeout=1.0)
            await hub.wait_connected()
        finally:
            await client.close()
            await hub.aclose()

    asyncio.run(body())


def test_connect_rejects_off_loopback_redirect() -> None:
    async def process_request(_connection: object, _request: object) -> Response:
        return Response(
            status_code=302,
            reason_phrase="Found",
            headers=Headers([("Location", "ws://8.8.8.8:8750/ws")]),
        )

    async def handler(_connection: object) -> None:
        return

    async def body() -> None:
        server = await serve(handler, "127.0.0.1", 0, process_request=process_request)
        try:
            sockets = server.sockets
            if not sockets:
                raise RuntimeError("redirect server has no sockets")
            port = next(iter(sockets)).getsockname()[1]
            client = HubClient(f"ws://127.0.0.1:{port}/ws")
            with pytest.raises(ConfigError, match="loopback"):
                await asyncio.wait_for(client.connect(), timeout=1.0)
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(body())


def test_invalid_event_type_does_not_kill_the_reader() -> None:
    async def body() -> None:
        hub = FakeHub()
        await hub.start()
        client = HubClient(hub.url)
        try:
            await client.connect()
            await hub.wait_connected()
            await hub.send_raw({"type": ["not-a-string"], "data": {}})
            await hub.send_satellite("sat-a", "kitchen")

            async def first_event() -> dict:
                async for event in client.events():
                    return event
                raise AssertionError("no event received")

            event = await asyncio.wait_for(first_event(), timeout=1.0)
            assert event["type"] == "satellite"
            assert event["satellite"] == "sat-a"
        finally:
            await client.close()
            await hub.aclose()

    asyncio.run(body())
