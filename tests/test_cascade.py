"""Unit and integration tests for T-016 voice escalation cascade and time injection."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import threading
import time
from typing import Any

import pytest
from contract_suite import collect_events, sample_utterance
from fake_hub import FakeHub
from fake_openclaw import FakeOpenclawServer, chat_completions_body
from fake_webhook import FakeWebhookServer

from piotr_voice_agent_bridge.backend import build_backend
from piotr_voice_agent_bridge.cascade import (
    DEFAULT_ERROR_MESSAGES,
    LEG1_RESPONSE_FORMAT,
    VOICE_CASCADE_INSTRUCTION,
    Leg1Decision,
    format_local_time_line,
    format_recent_context,
    is_refusal_phrase,
    parse_leg1_reply,
    resolve_error_speech,
)
from piotr_voice_agent_bridge.config import (
    AppConfig,
    GrokWebhookSettings,
    OpenclawSettings,
    Secret,
)
from piotr_voice_agent_bridge.core import Bridge
from piotr_voice_agent_bridge.openclaw_backend import OpenclawBackend
from piotr_voice_agent_bridge.testing import TestClock
from piotr_voice_agent_bridge.utterance import Utterance


def _utt(
    uid: str,
    text: str = "Cześć.",
    *,
    satellite: str = "pe-01",
    speaker: str | None = "Maciej",
) -> Utterance:
    return Utterance(
        utterance_id=uid,
        satellite=satellite,
        area="kitchen",
        text=text,
        speaker=speaker,
        follow_up=False,
        history=(),
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            json.dumps({"status": "ok", "speech": "Jest dwunasta.", "code": "", "reason": ""}),
            Leg1Decision(kind="ok", speech="Jest dwunasta."),
        ),
        (
            (
                "```json\n"
                '{"status": "ok", "speech": "Włączyłem światło.", "code": "", "reason": ""}\n'
                "```"
            ),
            Leg1Decision(kind="ok", speech="Włączyłem światło."),
        ),
        (
            json.dumps({"status": "escalate", "speech": "", "code": "", "reason": "calendar"}),
            Leg1Decision(kind="escalate", reason="calendar"),
        ),
        (
            json.dumps({"status": "error", "speech": "", "code": "no_tool", "reason": "gog"}),
            Leg1Decision(kind="escalate", code="no_tool", reason="gog"),
        ),
        (
            json.dumps({"status": "error", "speech": "", "code": "ha_unavailable", "reason": ""}),
            Leg1Decision(kind="error", code="ha_unavailable"),
        ),
        (
            json.dumps(
                {"status": "ok", "speech": "Nie mam dostępu do zegara.", "code": "", "reason": ""}
            ),
            Leg1Decision(kind="escalate", reason="refusal_phrase"),
        ),
        (
            json.dumps({"status": "ok", "speech": "   ", "code": "", "reason": ""}),
            Leg1Decision(kind="escalate", reason="empty_speech"),
        ),
        (
            "STATUS: ok\nJest słonecznie i dwadzieścia stopni.",
            Leg1Decision(kind="ok", speech="Jest słonecznie i dwadzieścia stopni."),
        ),
        (
            "STATUS: escalate\nPotrzebuję kalendarza.",
            Leg1Decision(kind="escalate", reason="model_escalate"),
        ),
        (
            "STATUS: error:no_tool\nBrak narzędzia.",
            Leg1Decision(kind="escalate", code="no_tool", reason="no_tool"),
        ),
        (
            "STATUS: error:timeout\n",
            Leg1Decision(kind="error", code="timeout"),
        ),
        (
            "STATUS: ok\nNie mogę tego sprawdzić bez narzędzia.",
            Leg1Decision(kind="escalate", reason="refusal_phrase"),
        ),
        (
            "Zwykły tekst bez formatu.",
            Leg1Decision(kind="ok", speech="Zwykły tekst bez formatu."),
        ),
        (
            "Przepraszam, nie mam dostępu do kalendarza.",
            Leg1Decision(kind="escalate", reason="refusal_phrase"),
        ),
        ("", Leg1Decision(kind="escalate", reason="empty")),
        ("{not-json", Leg1Decision(kind="escalate", reason="malformed")),
        ("```json\n{not-json\n```", Leg1Decision(kind="escalate", reason="malformed")),
        ("```json\nunclosed", Leg1Decision(kind="escalate", reason="malformed")),
        ("STATUS: bogus\nHalo", Leg1Decision(kind="escalate", reason="malformed")),
        ("STATUS:", Leg1Decision(kind="escalate", reason="malformed")),
    ],
)
def test_parse_leg1_reply(raw: str, expected: Leg1Decision) -> None:
    assert parse_leg1_reply(raw) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Przepraszam, nie mam dostępu do zegara.", True),
        ("Nie mam dostępu do kalendarza.", True),
        ("Nie mogę tego sprawdzić.", True),
        ("Nie mam narzędzia do kalendarza.", True),
        ("Nie posiadam dostępu do tych danych.", True),
        ("Nie jestem w stanie sprawdzić pogody.", True),
        ("Jest dwunasta trzydzieści.", False),
        ("Światło w salonie jest włączone.", False),
    ],
)
def test_is_refusal_phrase(text: str, expected: bool) -> None:
    assert is_refusal_phrase(text) is expected


def test_format_local_time_line_cet_and_cest() -> None:
    # 2026-12-22 11:45 UTC -> 12:45 CET (UTC+1, Tuesday)
    winter = format_local_time_line(1797939900.0)
    assert winter == "Current local date and time: 2026-12-22 12:45 (Europe/Warsaw, Tuesday)."
    # 2026-07-15 10:30 UTC -> 12:30 CEST (UTC+2, Wednesday)
    summer = format_local_time_line(1784111400.0)
    assert summer == "Current local date and time: 2026-07-15 12:30 (Europe/Warsaw, Wednesday)."


def test_format_recent_context_caps_at_three_turns() -> None:
    turns = [(f"q{i}", f"a{i}") for i in range(5)]
    block = format_recent_context(turns)
    assert block is not None
    assert "q0" not in block and "q1" not in block
    assert "User: q2" in block and "Assistant: a4" in block


def test_resolve_error_speech() -> None:
    assert resolve_error_speech("ha_unavailable", DEFAULT_ERROR_MESSAGES) == (
        "Home Assistant jest teraz niedostępny."
    )
    assert resolve_error_speech("timeout", DEFAULT_ERROR_MESSAGES) == (
        "Przekroczono czas odpowiedzi."
    )
    assert resolve_error_speech("unknown_code", DEFAULT_ERROR_MESSAGES) is None


def test_cascade_leg1_ok_speaks_immediately_without_leg2() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)
    server.reply_by_model = lambda p: (
        200,
        chat_completions_body(
            json.dumps({"status": "ok", "speech": "Jest dwunasta.", "code": "", "reason": ""})
        ),
    )
    clock = TestClock()
    backend = OpenclawBackend(
        on_reply,
        on_failure,
        base_url=server.url,
        api_key=Secret("tok"),
        model="openclaw/voice",
        escalate_model="openclaw/main",
        clock=clock,
        wall_start=1797939900.0,
    )
    try:
        backend.submit(_utt("u1", "Która jest godzina?"))
        server.wait_received(1)
        collected.wait_replies(1)
        assert collected.replies == [("u1", "Jest dwunasta.")]
        assert collected.failures == []
        assert len(server.payloads) == 1
        assert server.payloads[0]["model"] == "openclaw/voice"
        assert server.payloads[0]["response_format"] == LEG1_RESPONSE_FORMAT
        msgs: Any = server.payloads[0]["messages"]
        sys_msg = str(msgs[0]["content"])
        assert sys_msg.startswith(
            "Current local date and time: 2026-12-22 12:45 (Europe/Warsaw, Tuesday)."
        )
        assert VOICE_CASCADE_INSTRUCTION in sys_msg
    finally:
        backend.close()
        server.close()


def test_cascade_escalates_with_history_and_speaker_note_and_error_lines() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)

    def _handler(payload: dict[str, object]) -> tuple[int, bytes]:
        model = payload["model"]
        msgs: Any = payload["messages"]
        user_text = str(msgs[-1]["content"])
        if model == "openclaw/voice":
            if "światło" in user_text:
                return 200, chat_completions_body(
                    json.dumps(
                        {"status": "error", "speech": "", "code": "ha_unavailable", "reason": ""}
                    )
                )
            if "kalendarzu" in user_text:
                return 200, chat_completions_body(
                    json.dumps(
                        {"status": "error", "speech": "", "code": "no_tool", "reason": "calendar"}
                    )
                )
            return 200, chat_completions_body(
                json.dumps(
                    {
                        "status": "ok",
                        "speech": "W Warszawie jest pięć stopni.",
                        "code": "",
                        "reason": "",
                    }
                )
            )
        return 200, chat_completions_body("Jutro masz spotkanie o dziesiątej.")

    server.reply_by_model = _handler
    clock = TestClock()
    backend = OpenclawBackend(
        on_reply,
        on_failure,
        base_url=server.url,
        api_key=Secret("tok"),
        model="openclaw/voice",
        escalate_model="openclaw/main",
        error_messages={"ha_unavailable": "Dom chwilowo nie odpowiada."},
        clock=clock,
        wall_start=1797939900.0,
    )
    try:
        # Turn 1: answered by voice
        backend.submit(_utt("u1", "Jaka pogoda?", speaker="Maciej"))
        collected.wait_replies(1)
        # Turn 2: terminal error code handled directly by voice (no Leg 2)
        backend.submit(_utt("u2", "Włącz światło", speaker="Maciej"))
        collected.wait_replies(2)
        assert collected.replies[1] == ("u2", "Dom chwilowo nie odpowiada.")
        # Turn 3: speaker changes to Iza and voice returns no_tool -> escalates to main
        clock.advance(60)
        backend.submit(_utt("u3", "Co mam jutro w kalendarzu?", speaker="Iza"))
        collected.wait_replies(3)
        assert collected.replies[2] == ("u3", "Jutro masz spotkanie o dziesiątej.")
        assert len(server.payloads) == 4  # u1(v), u2(v), u3(v), u3(m)
        leg2 = server.payloads[3]
        assert leg2["model"] == "openclaw/main"
        assert leg2["user"] == server.payloads[2]["user"]
        assert "response_format" not in leg2
        leg2_msgs: Any = leg2["messages"]
        leg2_sys = str(leg2_msgs[0]["content"])
        assert leg2_sys.startswith(
            "Current local date and time: 2026-12-22 12:46 (Europe/Warsaw, Tuesday)."
        )
        assert "Speaker changed: now Iza (previously Maciej)." in leg2_sys
        assert "Recent context:" in leg2_sys
        assert "User: Jaka pogoda?" in leg2_sys
        assert "Assistant: W Warszawie jest pięć stopni." in leg2_sys
    finally:
        backend.close()
        server.close()


def test_cascade_response_format_400_falls_back_to_tagged_prefix() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)

    def _handler(payload: dict[str, object]) -> tuple[int, bytes]:
        if "response_format" in payload:
            return 400, b'{"error": {"message": "unsupported response_format"}}'
        return 200, chat_completions_body("STATUS: ok\nWszystko gotowe.")

    server.reply_by_model = _handler
    backend = OpenclawBackend(
        on_reply,
        on_failure,
        base_url=server.url,
        api_key=Secret("tok"),
        model="openclaw/voice",
        escalate_model="openclaw/main",
    )
    try:
        backend.submit(_utt("u1", "Hej"))
        collected.wait_replies(1)
        assert collected.replies == [("u1", "Wszystko gotowe.")]
        assert len(server.payloads) == 2
        assert "response_format" in server.payloads[0]
        assert "response_format" not in server.payloads[1]
        # Next turn remembers response_format is unsupported and skips the 400.
        backend.submit(_utt("u2", "Hej znowu"))
        collected.wait_replies(2)
        assert len(server.payloads) == 3
        assert "response_format" not in server.payloads[2]
    finally:
        backend.close()
        server.close()


def test_cascade_leg1_timeout_escalates_within_single_deadline() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)
    leg1_started = threading.Event()
    release_leg1 = threading.Event()

    def _handler(payload: dict[str, object]) -> tuple[int, bytes]:
        if payload["model"] == "openclaw/voice":
            leg1_started.set()
            release_leg1.wait(timeout=5.0)
            return 200, chat_completions_body("STATUS: ok\nZa późno.")
        return 200, chat_completions_body("Odpowiedź z głównego agenta.")

    server.reply_by_model = _handler
    clock = TestClock()
    backend = OpenclawBackend(
        on_reply,
        on_failure,
        base_url=server.url,
        api_key=Secret("tok"),
        model="openclaw/voice",
        escalate_model="openclaw/main",
        timeout_s=85.0,
        escalate_leg1_timeout_s=10.0,
        clock=clock,
    )
    try:
        backend.submit(_utt("u1", "Trudne pytanie"))
        assert leg1_started.wait(timeout=2.0)
        clock.advance(11.0)
        collected.wait_replies(1)
        assert collected.replies == [("u1", "Odpowiedź z głównego agenta.")]
        assert [p["model"] for p in server.payloads] == ["openclaw/voice", "openclaw/main"]
    finally:
        release_leg1.set()
        backend.close()
        server.close()


def test_cascade_grok_routing_still_runs_first() -> None:
    openclaw_server = FakeOpenclawServer(gate_open=True)
    webhook_server = FakeWebhookServer()
    on_reply, on_failure, _ = collect_events()
    config = AppConfig(
        backend="openclaw",
        openclaw=OpenclawSettings(
            base_url=openclaw_server.url,
            model="openclaw/voice",
            timeout_seconds=85.0,
            api_key=Secret("oc-tok"),
            escalate_model="openclaw/main",
        ),
        grok_webhook=GrokWebhookSettings(
            webhook_url=webhook_server.url,
            api_key=Secret("gr-tok"),
        ),
    )
    backend = build_backend(config, on_reply, on_failure, grok_reply_port=0)
    try:
        backend.submit(sample_utterance(utterance_id="g1", text="Zapytaj groka o pogodę"))
        webhook_server.wait_received(1)
        assert webhook_server.received[0].text == "o pogodę"
        assert openclaw_server.payloads == []
    finally:
        backend.close()
        openclaw_server.close()
        webhook_server.close()


def test_cascade_filler_plays_across_escalation() -> None:
    async def _run() -> None:
        server = FakeOpenclawServer(gate_open=True)
        leg2_started = threading.Event()
        release_leg2 = threading.Event()

        def _handler(payload: dict[str, object]) -> tuple[int, bytes]:
            if payload["model"] == "openclaw/voice":
                return 200, chat_completions_body(
                    json.dumps(
                        {"status": "escalate", "speech": "", "code": "", "reason": "complex"}
                    )
                )
            leg2_started.set()
            release_leg2.wait(timeout=5.0)
            return 200, chat_completions_body("Gotowa odpowiedź po eskalacji.")

        server.reply_by_model = _handler
        hub = FakeHub()
        await hub.start()
        bridge = Bridge(
            hub_url=hub.url,
            backend_factory=lambda on_reply, on_failure: OpenclawBackend(
                on_reply,
                on_failure,
                base_url=server.url,
                api_key=Secret("tok"),
                model="openclaw/voice",
                escalate_model="openclaw/main",
            ),
            filler_interval_s=0.15,
            filler_phrases=("Chwileczkę.",),
        )
        task = asyncio.create_task(bridge.run())
        try:
            await hub.wait_connected()
            await hub.send_satellite("pe-01", "kitchen")
            await hub.send_transcript(
                satellite="pe-01",
                utterance_id="u-fill",
                text="Co mam jutro w kalendarzu?",
            )
            await hub.wait_command("release")
            deadline = time.monotonic() + 3.0
            while not leg2_started.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            assert leg2_started.is_set()
            speaks = await hub.wait_n("speak", 1, timeout_s=2.0)
            assert speaks[0]["data"]["text"] == "Chwileczkę."
            assert speaks[0]["data"]["listen_after"] is False
            release_leg2.set()
            speaks = await hub.wait_n("speak", 2, timeout_s=2.0)
            assert speaks[-1]["data"]["text"] == "Gotowa odpowiedź po eskalacji."
            assert speaks[-1]["data"]["listen_after"] is True
            assert hub.busy_rejections == []
        finally:
            release_leg2.set()
            await bridge.close()
            await task
            server.close()
            await hub.aclose()

    asyncio.run(_run())


def test_cascade_does_not_replay_on_leg1_http_500() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)
    server.reply_by_model = lambda _p: (500, b'{"error": {"message": "boom"}}')
    backend = OpenclawBackend(
        on_reply,
        on_failure,
        base_url=server.url,
        api_key=Secret("tok"),
        model="openclaw/voice",
        escalate_model="openclaw/main",
    )
    try:
        backend.submit(_utt("u-500", "Przełącz światło"))
        collected.wait_failures(1)
        assert collected.failures == [("u-500", "refused")]
        assert collected.replies == []
        assert [p["model"] for p in server.payloads] == ["openclaw/voice"]
    finally:
        backend.close()
        server.close()


def test_cascade_info_log_excludes_model_reason(caplog: pytest.LogCaptureFixture) -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)
    secret_reason = "private-user-detail-never-at-info"
    server.reply_by_model = lambda p: (
        (
            200,
            chat_completions_body(
                json.dumps(
                    {"status": "escalate", "speech": "", "code": "", "reason": secret_reason}
                )
            ),
        )
        if p["model"] == "openclaw/voice"
        else (200, chat_completions_body("Gotowe."))
    )
    backend = OpenclawBackend(
        on_reply,
        on_failure,
        base_url=server.url,
        api_key=Secret("tok"),
        model="openclaw/voice",
        escalate_model="openclaw/main",
    )
    caplog.set_level(logging.INFO, logger="piotr_voice_agent_bridge.openclaw_backend")
    try:
        backend.submit(_utt("u-log", "Sprawdź kalendarz"))
        collected.wait_replies(1)
        info_text = " ".join(r.getMessage() for r in caplog.records if r.levelno >= logging.INFO)
        assert "model_escalate" in info_text
        assert secret_reason not in info_text
    finally:
        backend.close()
        server.close()


def test_cascade_empty_leg1_content_escalates_to_leg2() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)
    server.reply_by_model = lambda p: (
        (200, chat_completions_body(""))
        if p["model"] == "openclaw/voice"
        else (200, chat_completions_body("Odpowiedź po pustym Leg 1."))
    )
    backend = OpenclawBackend(
        on_reply,
        on_failure,
        base_url=server.url,
        api_key=Secret("tok"),
        model="openclaw/voice",
        escalate_model="openclaw/main",
    )
    try:
        backend.submit(_utt("u-empty", "Sprawdź kalendarz"))
        collected.wait_replies(1)
        assert collected.replies == [("u-empty", "Odpowiedź po pustym Leg 1.")]
        assert collected.failures == []
        assert [p["model"] for p in server.payloads] == ["openclaw/voice", "openclaw/main"]
    finally:
        backend.close()
        server.close()


def test_cascade_slow_body_leg1_aborts_at_deadline_and_escalates() -> None:
    """A Connection: close response that trickles body bytes must still abort at Leg 1 cap."""
    on_reply, on_failure, collected = collect_events()
    stop = threading.Event()
    models_seen: list[str] = []
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    port = int(listener.getsockname()[1])

    def _serve() -> None:
        listener.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            threading.Thread(target=_handle, args=(conn,), daemon=True).start()

    def _handle(conn: socket.socket) -> None:
        try:
            data = b""
            conn.settimeout(2.0)
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                data += chunk
            head, rest = data.split(b"\r\n\r\n", 1)
            cl = 0
            for line in head.decode("latin1").splitlines():
                if line.lower().startswith("content-length:"):
                    cl = int(line.split(":", 1)[1].strip())
            while len(rest) < cl:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                rest += chunk
            payload = json.loads(rest.decode("utf-8"))
            model = str(payload.get("model", ""))
            models_seen.append(model)
            if model == "openclaw/voice":
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b"Content-Length: 500\r\nConnection: close\r\n\r\n{"
                )
                for _ in range(100):
                    if stop.is_set():
                        break
                    time.sleep(0.05)
                    try:
                        conn.sendall(b" ")
                    except OSError:
                        break
            else:
                body = chat_completions_body("Odpowiedź po wolnym body.")
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                    + body
                )
        except OSError:
            pass
        finally:
            conn.close()

    srv = threading.Thread(target=_serve, daemon=True)
    srv.start()
    backend = OpenclawBackend(
        on_reply,
        on_failure,
        base_url=f"http://127.0.0.1:{port}/v1/chat/completions",
        api_key=Secret("tok"),
        model="openclaw/voice",
        escalate_model="openclaw/main",
        timeout_s=10.0,
        escalate_leg1_timeout_s=0.3,
    )
    try:
        backend.submit(_utt("u-slow-body", "Kalendarz"))
        collected.wait_replies(1, timeout_s=5.0)
        assert collected.replies == [("u-slow-body", "Odpowiedź po wolnym body.")]
        assert models_seen == ["openclaw/voice", "openclaw/main"]
    finally:
        stop.set()
        backend.close()
        listener.close()
        srv.join(timeout=1.0)


def test_cascade_defaults_and_settings_consistency() -> None:
    from piotr_voice_agent_bridge.cascade import DEFAULT_ESCALATE_LEG1_TIMEOUT_S

    assert DEFAULT_ESCALATE_LEG1_TIMEOUT_S == 25.0
    settings = OpenclawSettings(
        base_url="http://127.0.0.1:18789/v1/chat/completions",
        model="openclaw/voice",
        timeout_seconds=85.0,
        api_key=Secret("tok"),
    )
    assert settings.escalate_model == "openclaw/main"
    assert settings.escalate_leg1_timeout_s == 25.0


def test_cascade_plain_polish_leg1_speaks_without_escalating() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)
    server.reply_by_model = lambda _p: (
        200,
        chat_completions_body("Światło w kuchni zostało włączone."),
    )
    backend = OpenclawBackend(
        on_reply,
        on_failure,
        base_url=server.url,
        api_key=Secret("tok"),
        model="openclaw/voice",
        escalate_model="openclaw/main",
    )
    try:
        backend.submit(_utt("u-plain", "Włącz światło"))
        collected.wait_replies(1)
        assert collected.replies == [("u-plain", "Światło w kuchni zostało włączone.")]
        assert [p["model"] for p in server.payloads] == ["openclaw/voice"]
    finally:
        backend.close()
        server.close()


def test_post_with_deadline_returns_populated_result_at_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import piotr_voice_agent_bridge.openclaw_backend as oc_mod

    clock = TestClock()
    on_reply, on_failure, _collected = collect_events()
    backend = OpenclawBackend(
        on_reply,
        on_failure,
        base_url="http://127.0.0.1:18789/v1/chat/completions",
        api_key=Secret("tok"),
        model="openclaw/voice",
        escalate_model="openclaw/main",
        clock=clock,
    )

    def _fake_post_once(*_args: object, **_kwargs: object) -> tuple[int, bytes]:
        clock.advance(25.0)
        return 200, chat_completions_body("Gotowe.")

    monkeypatch.setattr(oc_mod, "post_chat_completions", _fake_post_once)
    try:
        status, raw = backend._post_with_deadline(
            _utt("u-race", "Test"),
            clock.now + 25.0,
            [],
            model="openclaw/voice",
            session_key="voice-pe-01-20261222T120000Z",
            speaker_change_note=None,
            wall_ts=1797939900.0,
            cascade_leg1=True,
            recent_turns=(),
            response_format=None,
            wall_deadline=time.monotonic() + 25.0,
            sent=[True],
            observed_status=[0],
        )
        assert status == 200
        assert b"Gotowe." in raw
    finally:
        backend.close()


def test_post_once_closes_response_on_non_200_and_oversize(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import http.client

    import piotr_voice_agent_bridge.openclaw_backend as oc_mod

    closed_flags: list[bool] = []

    class _FakeResponse:
        def __init__(self, status: int, chunks: list[bytes]) -> None:
            self.status = status
            self._chunks = list(chunks)
            self.fp = None

        def read(self, _n: int) -> bytes:
            return self._chunks.pop(0) if self._chunks else b""

        def getheader(self, _name: str) -> str | None:
            return None

        def close(self) -> None:
            closed_flags.append(True)

    responses: list[_FakeResponse] = [
        _FakeResponse(503, []),
        _FakeResponse(200, [b"x" * 2048]),
    ]

    class _FakeSock:
        def settimeout(self, _t: float) -> None:
            pass

    class _FakeConn:
        def __init__(self, *_a: object, **_kw: object) -> None:
            self.sock = _FakeSock()

        def connect(self) -> None:
            pass

        def request(self, *_a: object, **_kw: object) -> None:
            pass

        def getresponse(self) -> _FakeResponse:
            return responses.pop(0)

        def close(self) -> None:
            pass

    monkeypatch.setattr(http.client, "HTTPConnection", _FakeConn)
    clock = TestClock()
    st, body = oc_mod.post_chat_completions(
        "http://127.0.0.1:18789/v1/chat/completions",
        {"model": "openclaw/voice"},
        Secret("tok"),
        clock.now + 10.0,
        clock=clock,
        conn_holder=[],
    )
    assert (st, body) == (503, b"")
    assert len(closed_flags) == 1

    with pytest.raises(oc_mod._OversizeReply):
        oc_mod.post_chat_completions(
            "http://127.0.0.1:18789/v1/chat/completions",
            {"model": "openclaw/voice"},
            Secret("tok"),
            clock.now + 10.0,
            clock=clock,
            conn_holder=[],
            max_body=100,
        )
    assert len(closed_flags) == 2


def test_cascade_per_device_fifo_order_behind_escalation() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)
    events: list[str] = []
    leg2_started = threading.Event()
    release_leg2 = threading.Event()

    def _handler(payload: dict[str, object]) -> tuple[int, bytes]:
        model = str(payload["model"])
        msgs = payload["messages"]
        assert isinstance(msgs, list)
        user_text = str(msgs[-1]["content"])
        events.append(f"{user_text}:{model}")
        if user_text == "Pytanie 1" and model == "openclaw/voice":
            return 200, chat_completions_body(
                json.dumps({"status": "escalate", "speech": "", "code": "", "reason": "complex"})
            )
        if user_text == "Pytanie 1" and model == "openclaw/main":
            leg2_started.set()
            release_leg2.wait(timeout=5.0)
            return 200, chat_completions_body("Odpowiedź 1.")
        return 200, chat_completions_body(
            json.dumps({"status": "ok", "speech": "Odpowiedź 2.", "code": "", "reason": ""})
        )

    server.reply_by_model = _handler
    backend = OpenclawBackend(
        on_reply,
        on_failure,
        base_url=server.url,
        api_key=Secret("tok"),
        model="openclaw/voice",
        escalate_model="openclaw/main",
    )
    try:
        backend.submit(_utt("u1", "Pytanie 1"))
        assert leg2_started.wait(timeout=3.0)
        backend.submit(_utt("u2", "Pytanie 2"))
        time.sleep(0.1)
        assert events == ["Pytanie 1:openclaw/voice", "Pytanie 1:openclaw/main"]
        release_leg2.set()
        collected.wait_replies(2)
        assert collected.replies == [("u1", "Odpowiedź 1."), ("u2", "Odpowiedź 2.")]
        assert events == [
            "Pytanie 1:openclaw/voice",
            "Pytanie 1:openclaw/main",
            "Pytanie 2:openclaw/voice",
        ]
    finally:
        release_leg2.set()
        backend.close()
        server.close()


def test_cascade_session_rollback_undelivered_vs_leg1_timeout() -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)
    call_count = 0

    def _handler_a(payload: dict[str, object]) -> tuple[int, bytes]:
        nonlocal call_count
        call_count += 1
        if call_count <= 2:
            return 400, b'{"error": "bad request"}'
        return 200, chat_completions_body("Odpowiedź po rollbacku.")

    server.reply_by_model = _handler_a
    clock = TestClock()
    backend = OpenclawBackend(
        on_reply,
        on_failure,
        base_url=server.url,
        api_key=Secret("tok"),
        model="openclaw/voice",
        escalate_model="openclaw/main",
        clock=clock,
    )
    try:
        backend.submit(_utt("u-fail", "Hej", speaker="Maciek"))
        collected.wait_failures(1)
        assert collected.failures == [("u-fail", "refused")]
        clock.advance(5.0)
        backend.submit(_utt("u-next", "Hej znowu", speaker="Iza"))
        collected.wait_replies(1)
        assert server.payloads[2]["user"] != server.payloads[0]["user"]
        msgs_a = server.payloads[2]["messages"]
        assert isinstance(msgs_a, list)
        sys_msg = str(msgs_a[0]["content"])
        assert "Speaker changed:" not in sys_msg
    finally:
        backend.close()
        server.close()

    on_reply2, on_failure2, collected2 = collect_events()
    server2 = FakeOpenclawServer(gate_open=True)
    leg1_started = threading.Event()
    release_leg1 = threading.Event()

    def _handler_b(payload: dict[str, object]) -> tuple[int, bytes]:
        if payload["model"] == "openclaw/voice" and not leg1_started.is_set():
            leg1_started.set()
            release_leg1.wait(timeout=5.0)
            return 200, chat_completions_body("Za późno.")
        if payload["model"] == "openclaw/main":
            return 400, b'{"error": "bad request"}'
        return 200, chat_completions_body("Odpowiedź zachowanej sesji.")

    server2.reply_by_model = _handler_b
    clock2 = TestClock()
    backend2 = OpenclawBackend(
        on_reply2,
        on_failure2,
        base_url=server2.url,
        api_key=Secret("tok"),
        model="openclaw/voice",
        escalate_model="openclaw/main",
        timeout_s=85.0,
        escalate_leg1_timeout_s=10.0,
        clock=clock2,
    )
    try:
        backend2.submit(_utt("u-to", "Kalendarz", speaker="Maciek"))
        assert leg1_started.wait(timeout=2.0)
        clock2.advance(11.0)
        collected2.wait_failures(1)
        assert collected2.failures == [("u-to", "refused")]
        release_leg1.set()
        clock2.advance(5.0)
        backend2.submit(_utt("u-after", "Pogoda", speaker="Iza"))
        collected2.wait_replies(1)
        assert server2.payloads[-1]["user"] == server2.payloads[0]["user"]
        msgs_b = server2.payloads[-1]["messages"]
        assert isinstance(msgs_b, list)
        sys_msg2 = str(msgs_b[0]["content"])
        assert "Speaker changed: now Iza (previously Maciek)." in sys_msg2
    finally:
        release_leg1.set()
        backend2.close()
        server2.close()
