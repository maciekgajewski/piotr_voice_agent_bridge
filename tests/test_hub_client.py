"""Hub client tests against a local fake hub WebSocket server."""

from __future__ import annotations

import asyncio

from fake_hub import FakeHub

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
