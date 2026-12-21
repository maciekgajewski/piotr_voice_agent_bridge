"""Bridge core tests against a local fake hub and FakeBackend."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fake_hub import FakeHub

from piotr_voice_agent_bridge.backend import BackendError, FakeBackend
from piotr_voice_agent_bridge.config import (
    DEFAULT_DEDUPE_WINDOW_S,
    DEFAULT_FILLER_INTERVAL_S,
)
from piotr_voice_agent_bridge.core import (
    BUSY_RETRY_FOR_S,
    BUSY_RETRY_S,
    DEFAULT_FILLER_PHRASES,
    FALLBACK_FAILURE,
    FALLBACK_NO_REPLY,
    FALLBACK_S,
    FILLER_PLAYBACK_TIMEOUT_S,
    HISTORY_TTL_S,
    HISTORY_TURNS,
    RATE_WINDOW_S,
    RECONNECT_INITIAL_S,
    SUBMIT_RATE_PER_HOUR,
    Bridge,
)
from piotr_voice_agent_bridge.testing import TestClock

SAT_A = "sat-a"
SAT_B = "sat-b"
AREA_A = "kitchen"
AREA_B = "study"


@asynccontextmanager
async def running_bridge(
    *,
    handoff_limit: int = 32,
    clock: TestClock | None = None,
    dedupe_window_s: float = DEFAULT_DEDUPE_WINDOW_S,
    filler_interval_s: float = DEFAULT_FILLER_INTERVAL_S,
    auto_finish_playback: bool = True,
    backend_factory: Callable[..., Any] | None = None,
) -> AsyncIterator[tuple[Bridge, FakeHub, Any, TestClock]]:
    clock = clock or TestClock()
    hub = FakeHub(auto_finish_playback=auto_finish_playback)
    await hub.start()
    backend_holder: dict[str, Any] = {}
    callback_holder: dict[str, Any] = {}

    def factory(on_reply, on_failure) -> FakeBackend:
        callback_holder["on_reply"] = on_reply
        callback_holder["on_failure"] = on_failure
        if backend_factory is not None:
            backend = backend_factory(on_reply, on_failure)
        else:
            backend = FakeBackend(on_reply, on_failure)
        backend_holder["backend"] = backend
        return backend

    bridge = Bridge(
        hub_url=hub.url,
        backend_factory=factory,
        clock=clock,
        handoff_limit=handoff_limit,
        dedupe_window_s=dedupe_window_s,
        filler_interval_s=filler_interval_s,
    )
    bridge._callback_holder = callback_holder  # type: ignore[attr-defined]
    task = asyncio.create_task(bridge.run(), name="bridge-test")
    try:
        await hub.wait_connected()
        yield bridge, hub, backend_holder["backend"], clock
    finally:
        await bridge.close()
        if not task.done():
            task.cancel()
        try:
            await asyncio.wait_for(task, timeout=1.0)
        except (TimeoutError, asyncio.CancelledError):
            pass
        await hub.aclose()


def run(coro):  # type: ignore[no-untyped-def]
    asyncio.run(coro)


def _spy_speak(bridge: Bridge) -> list[tuple[str, str]]:
    """Record entries to _speak. Does not wrap the hub connection."""
    entered: list[tuple[str, str]] = []
    original = bridge._speak

    async def spy(satellite: str, text: str) -> bool:
        entered.append((satellite, text))
        return await original(satellite, text)

    bridge._speak = spy  # type: ignore[method-assign]
    return entered


def test_release_then_submit_and_speak_listen_after() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, _clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="jaka jest pogoda"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)
            submitted = backend.server.received[0]
            assert submitted.utterance_id == "utt-1"
            assert submitted.satellite == SAT_A
            assert submitted.area == AREA_A
            assert submitted.text == "jaka jest pogoda"
            assert submitted.speaker == "Piotr"
            assert submitted.follow_up is False
            backend.emit_reply("utt-1", "Pada.")
            speak = await hub.wait_command("speak")
            assert speak["data"]["text"] == "Pada."
            assert speak["data"]["listen_after"] is True

    run(body())


def test_dedupe_same_text_within_window() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, _clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_satellite(SAT_B, AREA_B)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="jaka jest pogoda"
            )
            await hub.send_transcript(
                satellite=SAT_B, utterance_id="utt-2", text="jaka jest pogoda"
            )
            releases = await hub.wait_n("release", 2)
            assert {item["satellite"] for item in releases} == {SAT_A, SAT_B}
            backend.server.wait_received(1)
            assert [item.utterance_id for item in backend.server.received] == ["utt-1"]

    run(body())


def test_same_text_after_dedupe_window_is_submitted() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="jaka jest pogoda"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)
            clock.advance(DEFAULT_DEDUPE_WINDOW_S + 0.1)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-2", text="jaka jest pogoda"
            )
            await hub.wait_n("release", 2)
            backend.server.wait_received(2)
            assert [item.utterance_id for item in backend.server.received] == ["utt-1", "utt-2"]

    run(body())


def test_dedupe_normalises_case_and_punctuation() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, _clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_satellite(SAT_B, AREA_B)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="Jaka jest pogoda?!"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)
            await hub.send_transcript(
                satellite=SAT_B, utterance_id="utt-2", text="  Jaka   jest pogoda?!  "
            )
            releases = await hub.wait_n("release", 2)
            assert {item["satellite"] for item in releases} == {SAT_A, SAT_B}
            await asyncio.sleep(0.05)
            assert [item.utterance_id for item in backend.server.received] == ["utt-1"]

    run(body())


def test_custom_dedupe_window_is_honoured() -> None:
    async def body() -> None:
        async with running_bridge(dedupe_window_s=1.0) as (_bridge, hub, backend, clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="jaka jest pogoda"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)
            clock.advance(0.5)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-2", text="jaka jest pogoda"
            )
            await hub.wait_n("release", 2)
            await asyncio.sleep(0.05)
            assert [item.utterance_id for item in backend.server.received] == ["utt-1"]
            clock.advance(0.6)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-3", text="jaka jest pogoda"
            )
            await hub.wait_n("release", 3)
            backend.server.wait_received(2)
            assert [item.utterance_id for item in backend.server.received] == ["utt-1", "utt-3"]

    run(body())


def test_history_keeps_six_pairs_and_expires() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, clock):
            await hub.send_satellite(SAT_A, AREA_A)
            for index in range(7):
                uid = f"utt-{index}"
                await hub.send_transcript(
                    satellite=SAT_A, utterance_id=uid, text=f"pytanie {index}"
                )
                await hub.wait_n("release", index + 1)
                backend.server.wait_received(index + 1)
                backend.emit_reply(uid, f"odpowiedz {index}")
                await hub.wait_n("speak", index + 1)
                await asyncio.sleep(0.05)
            # Seven pairs = 14 messages; cap is 12 (6 pairs), so pair 0 was dropped.
            await hub.send_transcript(satellite=SAT_A, utterance_id="utt-later", text="jeszcze")
            await hub.wait_n("release", 8)
            backend.server.wait_received(8)
            later = backend.server.received[-1]
            assert later.utterance_id == "utt-later"
            assert len(later.history) == HISTORY_TURNS * 2
            assert later.history[0].role == "user"
            assert later.history[0].text == "pytanie 1"
            assert later.history[-1].role == "assistant"
            assert later.history[-1].text == "odpowiedz 6"

            clock.advance(HISTORY_TTL_S + 0.1)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-expired", text="po przerwie"
            )
            await hub.wait_n("release", 9)
            backend.server.wait_received(9)
            assert backend.server.received[-1].history == ()

    run(body())


def test_on_failure_speaks_immediate_fallback() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, _clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="jaka jest pogoda"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)
            backend.emit_failure("utt-1", "unreachable")
            speak = await hub.wait_command("speak")
            assert speak["data"]["text"] == FALLBACK_FAILURE
            assert speak["data"]["listen_after"] is True

    run(body())


def test_silence_fallback_and_late_reply_not_spoken() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="jaka jest pogoda"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)
            clock.advance(FALLBACK_S + 0.1)
            speak = await hub.wait_command("speak")
            assert speak["data"]["text"] == FALLBACK_NO_REPLY
            backend.emit_reply("utt-1", "Pada.")
            await asyncio.sleep(0.05)
            assert [item["data"]["text"] for item in hub.commands_of("speak")] == [
                FALLBACK_NO_REPLY
            ]

    run(body())


def test_late_reply_does_not_cancel_started_silence_fallback() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, clock):
            hub.set_speak_mode("busy_then_ack", busy_times=1)
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="jaka jest pogoda"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)
            clock.advance(FALLBACK_S + 0.1)
            await hub.wait_n("speak", 1)
            await asyncio.sleep(0.05)
            backend.emit_reply("utt-1", "Pada.")
            await asyncio.sleep(0.05)
            clock.advance(1.0)
            speaks = await hub.wait_n("speak", 2)
            assert [item["data"]["text"] for item in speaks] == [
                FALLBACK_NO_REPLY,
                FALLBACK_NO_REPLY,
            ]

    run(body())


def test_speak_ack_timeout_does_not_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    async def body() -> None:
        import piotr_voice_agent_bridge.core as core_mod
        import piotr_voice_agent_bridge.hub_client as hub_mod

        monkeypatch.setattr(core_mod, "COMMAND_REPLY_TIMEOUT_S", 0.2)
        monkeypatch.setattr(hub_mod, "COMMAND_REPLY_TIMEOUT_S", 0.2)
        async with running_bridge() as (_bridge, hub, backend, clock):
            hub.set_speak_mode("silent")
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="jaka jest pogoda"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)
            backend.emit_reply("utt-1", "Pada.")
            await hub.wait_n("speak", 1)
            await asyncio.sleep(0.4)
            clock.advance(BUSY_RETRY_S + 0.1)
            await asyncio.sleep(0.05)
            assert len(hub.commands_of("speak")) == 1

    run(body())


def test_busy_retry_then_ack() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, clock):
            hub.set_speak_mode("busy_then_ack", busy_times=1)
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="jaka jest pogoda"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)
            backend.emit_reply("utt-1", "Pada.")
            await hub.wait_n("speak", 1)
            await asyncio.sleep(0.05)
            clock.advance(1.0)
            speaks = await hub.wait_n("speak", 2)
            assert speaks[0]["data"]["text"] == "Pada."
            assert speaks[1]["data"]["text"] == "Pada."

    run(body())


def test_busy_for_twenty_seconds_drops_reply(caplog: pytest.LogCaptureFixture) -> None:
    async def body() -> None:
        caplog.set_level(logging.WARNING, logger="piotr_voice_agent_bridge.core")
        async with running_bridge() as (_bridge, hub, backend, clock):
            hub.set_speak_mode("busy")
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="jaka jest pogoda"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)
            backend.emit_reply("utt-1", "Pada.")
            await hub.wait_command("speak")
            await asyncio.sleep(0.05)
            clock.advance(BUSY_RETRY_S)
            await hub.wait_n("speak", 2)
            await asyncio.sleep(0.05)
            clock.advance(BUSY_RETRY_FOR_S)
            await asyncio.sleep(0.05)
            assert any("giving up speak" in rec.getMessage() for rec in caplog.records)
            count = len(hub.commands_of("speak"))
            assert count >= 2
            assert all(item["data"]["text"] == "Pada." for item in hub.commands_of("speak"))
            clock.advance(BUSY_RETRY_S)
            await asyncio.sleep(0.05)
            assert len(hub.commands_of("speak")) == count

    run(body())


def test_busy_cutoff_at_exactly_twenty_seconds(caplog: pytest.LogCaptureFixture) -> None:
    async def body() -> None:
        caplog.set_level(logging.WARNING, logger="piotr_voice_agent_bridge.core")
        async with running_bridge() as (_bridge, hub, backend, clock):
            hub.set_speak_mode("busy")
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="jaka jest pogoda"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)
            backend.emit_reply("utt-1", "Pada.")
            await hub.wait_command("speak")
            await asyncio.sleep(0.05)
            clock.advance(BUSY_RETRY_FOR_S)
            await asyncio.sleep(0.05)
            assert any("giving up speak" in rec.getMessage() for rec in caplog.records)
            assert len(hub.commands_of("speak")) == 1
            clock.advance(BUSY_RETRY_S)
            await asyncio.sleep(0.05)
            assert len(hub.commands_of("speak")) == 1

    run(body())


def test_rate_cap_skips_submit_but_still_releases() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, clock):
            await hub.send_satellite(SAT_A, AREA_A)
            for index in range(SUBMIT_RATE_PER_HOUR):
                uid = f"utt-{index}"
                await hub.send_transcript(
                    satellite=SAT_A, utterance_id=uid, text=f"pytanie {index}"
                )
                await hub.wait_n("release", index + 1)
                backend.server.wait_received(index + 1)
                backend.emit_failure(uid, "timeout")
                await hub.wait_n("speak", index + 1)
                await asyncio.sleep(0.05)
            await hub.send_transcript(satellite=SAT_A, utterance_id="utt-over", text="za duzo")
            await hub.wait_n("release", SUBMIT_RATE_PER_HOUR + 1)
            await asyncio.sleep(0.05)
            assert all(item.utterance_id != "utt-over" for item in backend.server.received)
            clock.advance(RATE_WINDOW_S + 0.1)
            await hub.send_transcript(satellite=SAT_A, utterance_id="utt-later", text="po godzinie")
            await hub.wait_n("release", SUBMIT_RATE_PER_HOUR + 2)
            backend.server.wait_received(SUBMIT_RATE_PER_HOUR + 1)
            assert backend.server.received[-1].utterance_id == "utt-later"

    run(body())


def test_reconnects_after_drop() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.drop_client()
            await asyncio.sleep(0.05)
            clock.advance(RECONNECT_INITIAL_S)
            await hub.wait_connected()
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="jaka jest pogoda"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)
            assert backend.server.received[0].utterance_id == "utt-1"

    run(body())


def test_worker_callback_is_marshalled_onto_the_loop() -> None:
    async def body() -> None:
        async with running_bridge() as (bridge, hub, backend, _clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="jaka jest pogoda"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)
            speak_threads: list[int] = []
            original = bridge._speak

            async def spy(satellite: str, text: str) -> bool:
                speak_threads.append(threading.get_ident())
                return await original(satellite, text)

            bridge._speak = spy  # type: ignore[method-assign]
            worker = threading.Thread(
                target=lambda: backend.emit_reply("utt-1", "Pada."), daemon=True
            )
            worker.start()
            await hub.wait_command("speak")
            worker.join(timeout=1)
            assert bridge.loop_thread_id is not None
            assert speak_threads == [bridge.loop_thread_id]

    run(body())


def test_full_handoff_drops_and_does_not_block(caplog: pytest.LogCaptureFixture) -> None:
    async def body() -> None:
        caplog.set_level(logging.WARNING)
        # Pause the loop long enough to fill the handoff, then emit from a worker.
        async with running_bridge(handoff_limit=1) as (bridge, hub, backend, _clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(satellite=SAT_A, utterance_id="utt-1", text="pierwsza")
            await hub.wait_command("release")
            backend.server.wait_received(1)
            await hub.send_transcript(satellite=SAT_A, utterance_id="utt-2", text="druga")
            await hub.wait_n("release", 2)
            backend.server.wait_received(2)
            assert bridge._handoff is not None
            # Hold the drain so the one queue slot stays occupied.
            bridge._handoff._ensure_drain = lambda: None
            elapsed_holder: dict[str, float] = {}

            def flood() -> None:
                backend.emit_reply("utt-1", "Pierwsza.")
                t0 = time.monotonic()
                backend.emit_reply("utt-2", "Druga.")
                elapsed_holder["elapsed"] = time.monotonic() - t0

            thread = threading.Thread(target=flood, daemon=True)
            thread.start()
            thread.join(timeout=1)
            assert elapsed_holder["elapsed"] < 0.5
            assert any("handoff full" in rec.getMessage() for rec in caplog.records)
            # Drop the queued item by closing; the dropped one must never be spoken.
            await bridge.close()
            await asyncio.sleep(0.05)
            assert hub.commands_of("speak") == []

    run(body())


def test_callbacks_after_close_are_ignored() -> None:
    async def body() -> None:
        async with running_bridge() as (bridge, hub, backend, _clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="jaka jest pogoda"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)
            assert bridge._handoff is not None
            spoken = _spy_speak(bridge)
            submit_results: list[bool] = []
            real_submit = bridge._handoff.submit

            def tracking_submit(item):  # type: ignore[no-untyped-def]
                result = real_submit(item)
                submit_results.append(result)
                return result

            bridge._handoff.submit = tracking_submit  # type: ignore[method-assign]
            on_reply = bridge._callback_holder["on_reply"]  # type: ignore[attr-defined]
            await bridge.close()

            def call() -> None:
                on_reply("utt-1", "Pada.")

            worker = threading.Thread(target=call, daemon=True)
            worker.start()
            worker.join(timeout=1)
            await asyncio.sleep(0.05)
            assert submit_results == [False]
            assert spoken == []

    run(body())


def test_reply_racing_with_close_is_not_spoken() -> None:
    async def body() -> None:
        async with running_bridge() as (bridge, hub, backend, _clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="jaka jest pogoda"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)
            assert bridge._handoff is not None
            spoken = _spy_speak(bridge)
            passed_check = threading.Event()
            allow_continue = threading.Event()

            def pause() -> None:
                passed_check.set()
                if not allow_continue.wait(timeout=1.0):
                    raise AssertionError("close() did not resume the racing submit")

            bridge._handoff._before_enqueue = pause
            on_reply = bridge._callback_holder["on_reply"]  # type: ignore[attr-defined]

            def call() -> None:
                on_reply("utt-1", "Pada.")

            worker = threading.Thread(target=call, daemon=True)
            worker.start()
            assert passed_check.wait(timeout=1.0)
            await bridge.close()
            allow_continue.set()
            worker.join(timeout=1)
            await asyncio.sleep(0.05)
            assert spoken == []

    run(body())


def test_refused_submit_is_deduped_for_a_second_satellite() -> None:
    class Refusing:
        def submit(self, utterance):  # type: ignore[no-untyped-def]
            raise BackendError("full")

        def close(self) -> None:
            return None

    async def body() -> None:
        async with running_bridge(backend_factory=lambda _r, _f: Refusing()) as (
            _bridge,
            hub,
            _backend,
            _clock,
        ):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_satellite(SAT_B, AREA_B)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="jaka jest pogoda"
            )
            await hub.wait_command("release")
            speak = await hub.wait_command("speak")
            assert speak["data"]["text"] == FALLBACK_FAILURE
            await hub.send_transcript(
                satellite=SAT_B, utterance_id="utt-2", text="jaka jest pogoda"
            )
            releases = await hub.wait_n("release", 2)
            assert {item["satellite"] for item in releases} == {SAT_A, SAT_B}
            await asyncio.sleep(0.05)
            assert [item["data"]["text"] for item in hub.commands_of("speak")] == [FALLBACK_FAILURE]

    run(body())


def test_busy_playback_does_not_trigger_other_satellite_silence_fallback() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, clock):
            hub.set_speak_mode("busy")
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_satellite(SAT_B, AREA_B)
            await hub.send_transcript(satellite=SAT_A, utterance_id="utt-a", text="pytanie a")
            await hub.wait_command("release")
            backend.server.wait_received(1)
            await hub.send_transcript(satellite=SAT_B, utterance_id="utt-b", text="pytanie b")
            await hub.wait_n("release", 2)
            backend.server.wait_received(2)
            backend.emit_reply("utt-a", "Odpowiedz A.")
            await hub.wait_command("speak")
            await asyncio.sleep(0.05)
            backend.emit_reply("utt-b", "Odpowiedz B.")
            await asyncio.sleep(0.05)
            speaks = hub.commands_of("speak")
            assert {"Odpowiedz A.", "Odpowiedz B."}.issubset(
                {item["data"]["text"] for item in speaks}
            )
            clock.advance(FALLBACK_S + 0.1)
            await asyncio.sleep(0.05)
            texts = [item["data"]["text"] for item in hub.commands_of("speak")]
            assert FALLBACK_NO_REPLY not in texts
            assert "Odpowiedz B." in texts

    run(body())


def test_secrets_are_never_logged(caplog: pytest.LogCaptureFixture, tmp_path) -> None:  # type: ignore[no-untyped-def]
    from piotr_voice_agent_bridge.config import load_config

    secret = "super-secret-value-xyz"
    caplog.set_level(logging.DEBUG)
    tmp_path.chmod(0o700)
    (tmp_path / "config.toml").write_text('backend = "fake"\n', encoding="utf-8")
    env = tmp_path / "secrets.env"
    env.write_text(f"GROK_WEBHOOK_KEY={secret}\n", encoding="utf-8")
    env.chmod(0o600)

    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, _clock):
            # Loading config happens in this test; the core must not log the value
            # even if a transcript happens to be processed afterwards.
            load_config(tmp_path)
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="jaka jest pogoda"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)
            backend.emit_reply("utt-1", "Pada.")
            await hub.wait_command("speak")

    run(body())
    combined = "\n".join(rec.getMessage() for rec in caplog.records)
    assert secret not in combined


def test_empty_text_is_released_not_submitted() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, _clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(satellite=SAT_A, utterance_id="utt-1", text="")
            await hub.wait_command("release")
            await asyncio.sleep(0.05)
            assert backend.server.received == []

    run(body())


def test_filler_plays_n_times_during_slow_request_and_stops_at_reply() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-slow", text="sprawdź coś długiego"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)

            for expected_count in (1, 2, 3):
                clock.advance(DEFAULT_FILLER_INTERVAL_S)
                await hub.wait_n("speak", expected_count)
                await asyncio.sleep(0.02)

            backend.emit_reply("utt-slow", "Gotowe.")
            speaks = await hub.wait_n("speak", 4)
            filler_speaks = speaks[:3]
            reply_speak = speaks[3]

            assert [s["data"]["text"] for s in filler_speaks] == list(DEFAULT_FILLER_PHRASES)
            assert all(s["data"]["listen_after"] is False for s in filler_speaks)
            assert reply_speak["data"]["text"] == "Gotowe."
            assert reply_speak["data"]["listen_after"] is True

            # Timer must stay stopped after reply.
            for _ in range(4):
                clock.advance(DEFAULT_FILLER_INTERVAL_S)
                await asyncio.sleep(0.02)
            assert len(hub.commands_of("speak")) == 4

    run(body())


def test_reply_waits_for_in_flight_filler_before_speaking() -> None:
    async def body() -> None:
        async with running_bridge(auto_finish_playback=False) as (_bridge, hub, backend, clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-race", text="długie zapytanie"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)

            # Trigger filler 1; playback_finished is held back by FakeHub.
            clock.advance(DEFAULT_FILLER_INTERVAL_S)
            speaks = await hub.wait_n("speak", 1)
            assert speaks[0]["data"]["text"] == DEFAULT_FILLER_PHRASES[0]
            assert speaks[0]["data"]["listen_after"] is False
            await asyncio.sleep(0.02)

            # Reply arrives while filler pb-1 is still playing.
            backend.emit_reply("utt-race", "Odpowiedź po fillerze.")
            await asyncio.sleep(0.05)
            # Reply must NOT be sent while filler is in flight.
            assert len(hub.commands_of("speak")) == 1
            assert hub.busy_rejections == []

            # Hub signals filler finished -> reply speaks immediately with zero busy rejections.
            await hub.send_playback_finished(SAT_A, "pb-1")
            speaks = await hub.wait_n("speak", 2)
            assert speaks[1]["data"]["text"] == "Odpowiedź po fillerze."
            assert speaks[1]["data"]["listen_after"] is True
            assert hub.busy_rejections == []

    run(body())


def test_no_filler_on_fast_reply() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-fast", text="która godzina"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)

            clock.advance(DEFAULT_FILLER_INTERVAL_S - 1.0)
            await asyncio.sleep(0.02)
            backend.emit_reply("utt-fast", "Jest dwunasta.")
            speak = await hub.wait_command("speak")
            assert speak["data"]["text"] == "Jest dwunasta."
            assert speak["data"]["listen_after"] is True

            for _ in range(3):
                clock.advance(DEFAULT_FILLER_INTERVAL_S)
                await asyncio.sleep(0.02)
            assert len(hub.commands_of("speak")) == 1

    run(body())


def test_filler_timer_cancelled_on_backend_failure_after_in_flight_filler() -> None:
    async def body() -> None:
        async with running_bridge(auto_finish_playback=False) as (_bridge, hub, backend, clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-err", text="nieudane zapytanie"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)

            clock.advance(DEFAULT_FILLER_INTERVAL_S)
            await hub.wait_n("speak", 1)
            await asyncio.sleep(0.02)

            backend.emit_failure("utt-err", "timeout")
            await asyncio.sleep(0.05)
            # Failure fallback waits for in-flight filler to finish.
            assert len(hub.commands_of("speak")) == 1

            await hub.send_playback_finished(SAT_A, "pb-1")
            speaks = await hub.wait_n("speak", 2)
            assert speaks[1]["data"]["text"] == FALLBACK_FAILURE
            assert speaks[1]["data"]["listen_after"] is True
            assert hub.busy_rejections == []

            for _ in range(3):
                clock.advance(DEFAULT_FILLER_INTERVAL_S)
                await asyncio.sleep(0.02)
            assert len(hub.commands_of("speak")) == 2

    run(body())


def test_filler_timer_cancelled_on_fast_backend_failure() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-fast-err", text="szybki błąd"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)

            clock.advance(1.0)
            backend.emit_failure("utt-fast-err", "unreachable")
            speak = await hub.wait_command("speak")
            assert speak["data"]["text"] == FALLBACK_FAILURE

            for _ in range(3):
                clock.advance(DEFAULT_FILLER_INTERVAL_S)
                await asyncio.sleep(0.02)
            assert len(hub.commands_of("speak")) == 1

    run(body())


def test_filler_disabled_when_interval_zero() -> None:
    async def body() -> None:
        async with running_bridge(filler_interval_s=0.0) as (_bridge, hub, backend, clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-nofiller", text="bez fillera"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)

            for _ in range(3):
                clock.advance(DEFAULT_FILLER_INTERVAL_S)
                await asyncio.sleep(0.02)
            assert hub.commands_of("speak") == []

            backend.emit_reply("utt-nofiller", "Odpowiedź.")
            speak = await hub.wait_command("speak")
            assert speak["data"]["text"] == "Odpowiedź."

    run(body())


def test_filler_playback_timeout_unblocks_reply() -> None:
    async def body() -> None:
        async with running_bridge(auto_finish_playback=False) as (_bridge, hub, backend, clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-stuck-pb", text="zawieszone audio"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)

            clock.advance(DEFAULT_FILLER_INTERVAL_S)
            await hub.wait_n("speak", 1)
            await asyncio.sleep(0.02)

            backend.emit_reply("utt-stuck-pb", "Po limicie.")
            await asyncio.sleep(0.05)
            assert len(hub.commands_of("speak")) == 1

            # playback_finished never arrives -> bounded timeout unblocks reply attempt.
            clock.advance(FILLER_PLAYBACK_TIMEOUT_S + 0.1)
            speaks = await hub.wait_n("speak", 2)
            assert speaks[1]["data"]["text"] == "Po limicie."

    run(body())


def test_filler_skipped_when_satellite_busy() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, clock):
            hub.set_speak_mode("busy_then_ack", busy_times=1)
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-busy-filler", text="zajęty głośnik"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)

            # First filler gets busy -> skipped without 20s retry.
            clock.advance(DEFAULT_FILLER_INTERVAL_S)
            await hub.wait_n("speak", 1)
            await asyncio.sleep(0.02)
            clock.advance(BUSY_RETRY_S)
            await asyncio.sleep(0.05)
            assert len(hub.commands_of("speak")) == 1

            # Next interval triggers filler 2, which succeeds.
            clock.advance(DEFAULT_FILLER_INTERVAL_S - BUSY_RETRY_S)
            speaks = await hub.wait_n("speak", 2)
            assert speaks[1]["data"]["text"] == DEFAULT_FILLER_PHRASES[1]
            assert speaks[1]["data"]["listen_after"] is False

            backend.emit_reply("utt-busy-filler", "Gotowe.")
            speaks = await hub.wait_n("speak", 3)
            assert speaks[2]["data"]["text"] == "Gotowe."

    run(body())


def test_late_reply_during_filler_after_fallback_deadline_is_dropped() -> None:
    async def body() -> None:
        async with running_bridge(
            filler_interval_s=FALLBACK_S - 1.0,
            auto_finish_playback=False,
        ) as (_bridge, hub, backend, clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-late", text="spóźniona odpowiedź"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)

            # Filler starts 1 s before the 90 s fallback deadline.
            clock.advance(FALLBACK_S - 1.0)
            await hub.wait_n("speak", 1)
            await asyncio.sleep(0.02)

            # Clock passes 90 s while filler pb-1 is still playing; reply arrives late.
            clock.advance(1.5)
            backend.emit_reply("utt-late", "Za późno.")
            await asyncio.sleep(0.05)
            assert len(hub.commands_of("speak")) == 1

            # Once filler finishes, the no-reply fallback speaks and the late reply is dropped.
            await hub.send_playback_finished(SAT_A, "pb-1")
            speaks = await hub.wait_n("speak", 2)
            assert speaks[1]["data"]["text"] == FALLBACK_NO_REPLY
            assert speaks[1]["data"]["listen_after"] is True

    run(body())


def test_filler_cadence_anchored_to_start_time() -> None:
    async def body() -> None:
        async with running_bridge(auto_finish_playback=False) as (_bridge, hub, backend, clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-cadence", text="wolne zapytanie"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)

            # Filler 1 starts at t=5 s and takes 2 s to play (finishes at t=7 s).
            clock.advance(DEFAULT_FILLER_INTERVAL_S)
            await hub.wait_n("speak", 1)
            await asyncio.sleep(0.02)
            clock.advance(2.0)
            await hub.send_playback_finished(SAT_A, "pb-1")
            await asyncio.sleep(0.02)

            # Filler 2 must start at t=10 s (3 s later), not t=12 s.
            clock.advance(DEFAULT_FILLER_INTERVAL_S - 2.0)
            speaks = await hub.wait_n("speak", 2)
            assert speaks[1]["data"]["text"] == DEFAULT_FILLER_PHRASES[1]
            await hub.send_playback_finished(SAT_A, "pb-2")

            backend.emit_reply("utt-cadence", "Gotowe.")
            speaks = await hub.wait_n("speak", 3)
            assert speaks[2]["data"]["text"] == "Gotowe."

    run(body())


def test_hub_disconnect_before_filler_ack_preserves_fallback() -> None:
    async def body() -> None:
        async with running_bridge() as (_bridge, hub, backend, clock):
            hub.set_speak_mode("silent")
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-disc", text="pytanie przed rozłączeniem"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)

            # Filler is sent; hub stays silent on ack and drops the connection.
            clock.advance(DEFAULT_FILLER_INTERVAL_S)
            await hub.wait_n("speak", 1)
            await asyncio.sleep(0.02)
            await hub.drop_client()
            await asyncio.sleep(0.05)

            # Reconnect and restore normal acks; silence fallback must still fire at 90 s.
            hub.set_speak_mode("ack")
            clock.advance(RECONNECT_INITIAL_S)
            await hub.wait_connected()
            await hub.send_satellite(SAT_A, AREA_A)

            clock.advance(FALLBACK_S)
            speaks = await hub.wait_n("speak", 2)
            assert speaks[-1]["data"]["text"] == FALLBACK_NO_REPLY
            assert speaks[-1]["data"]["listen_after"] is True

    run(body())


def test_two_pending_requests_same_satellite_reply_waits_for_other_filler() -> None:
    async def body() -> None:
        async with running_bridge(auto_finish_playback=False) as (_bridge, hub, backend, clock):
            await hub.send_satellite(SAT_A, AREA_A)
            await hub.send_transcript(
                satellite=SAT_A, utterance_id="utt-1", text="pierwsze pytanie"
            )
            await hub.wait_command("release")
            backend.server.wait_received(1)

            clock.advance(DEFAULT_FILLER_INTERVAL_S - 1.0)
            await hub.send_transcript(satellite=SAT_A, utterance_id="utt-2", text="drugie pytanie")
            await hub.wait_n("release", 2)
            backend.server.wait_received(2)

            # At t=5 s, utt-1 starts filler pb-1 on SAT_A.
            clock.advance(1.0)
            speaks = await hub.wait_n("speak", 1)
            assert speaks[0]["data"]["listen_after"] is False
            await asyncio.sleep(0.02)

            # utt-2 replies while utt-1's filler is still in flight on SAT_A.
            backend.emit_reply("utt-2", "Odpowiedź dwa.")
            await asyncio.sleep(0.05)
            assert len(hub.commands_of("speak")) == 1
            assert hub.busy_rejections == []

            # Once utt-1's filler finishes, utt-2's reply speaks with zero busy rejections.
            await hub.send_playback_finished(SAT_A, "pb-1")
            speaks = await hub.wait_n("speak", 2)
            assert speaks[1]["data"]["text"] == "Odpowiedź dwa."
            assert speaks[1]["data"]["listen_after"] is True
            assert hub.busy_rejections == []

            await hub.send_playback_finished(SAT_A, "pb-2", listening_for_follow_up=True)
            backend.emit_reply("utt-1", "Odpowiedź jeden.")
            speaks = await hub.wait_n("speak", 3)
            assert speaks[2]["data"]["text"] == "Odpowiedź jeden."
            assert hub.busy_rejections == []

    run(body())
