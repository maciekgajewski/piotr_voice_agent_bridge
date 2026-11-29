"""A clock the core uses for timers so tests can advance time without sleeping."""

from __future__ import annotations

import asyncio
from typing import Protocol


class Clock(Protocol):
    @property
    def now(self) -> float:
        """Monotonic seconds."""
        ...

    async def sleep(self, seconds: float) -> None:
        """Sleep until ``now`` has advanced by ``seconds``."""
        ...


class SystemClock:
    """Wall clock backed by the running event loop."""

    @property
    def now(self) -> float:
        return asyncio.get_running_loop().time()

    async def sleep(self, seconds: float) -> None:
        if seconds > 0:
            await asyncio.sleep(seconds)
