"""Run the bridge core against the configured backend and default hub."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
from pathlib import Path

from piotr_voice_agent_bridge.backend import build_backend
from piotr_voice_agent_bridge.config import ConfigError, load_config, production_config_dir
from piotr_voice_agent_bridge.core import Bridge

# Config errors exit 2 so the systemd unit can set RestartPreventExitStatus=2
# and avoid a restart loop when the owner has not yet provided a secret.
CONFIG_ERROR_EXIT_CODE = 2


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Voice hub agent bridge")
    parser.add_argument(
        "--config-dir",
        type=Path,
        default=None,
        help="config directory (default: the production directory named in AGENTS.md)",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    directory = args.config_dir if args.config_dir is not None else production_config_dir()
    try:
        config = load_config(directory)
    except ConfigError as exc:
        logging.getLogger("piotr_voice_agent_bridge").error("config error: %s", exc)
        raise SystemExit(CONFIG_ERROR_EXIT_CODE) from None

    async def run() -> None:
        bridge = Bridge(
            hub_url=config.hub.websocket_url,
            backend_factory=lambda on_reply, on_failure: build_backend(
                config, on_reply, on_failure
            ),
            dedupe_window_s=config.bridge.dedupe_window_s,
            filler_interval_s=config.bridge.filler_interval_s,
        )
        task = asyncio.create_task(bridge.run(), name="bridge")
        loop = asyncio.get_running_loop()
        stopping = asyncio.Event()

        def _stop() -> None:
            stopping.set()

        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, _stop)
        stop_task = asyncio.create_task(stopping.wait(), name="stop-signal")
        try:
            await asyncio.wait({task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await stop_task
            await bridge.close()
        await task

    asyncio.run(run())


if __name__ == "__main__":
    main()
