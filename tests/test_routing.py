"""Tests for explicit Polish Grok prefix routing."""

from __future__ import annotations

import json
import logging
import threading
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from contract_suite import collect_events, sample_utterance
from fake_openclaw import FakeOpenclawServer
from fake_webhook import FakeWebhookServer
from test_config import _write_dir

from piotr_voice_agent_bridge import grok_webhook as grok_mod
from piotr_voice_agent_bridge import openclaw_backend as oc_mod
from piotr_voice_agent_bridge.backend import Backend, build_backend
from piotr_voice_agent_bridge.config import (
    AppConfig,
    GrokWebhookSettings,
    OpenclawSettings,
    Secret,
    load_config,
)
from piotr_voice_agent_bridge.grok_webhook import GrokWebhookBackend
from piotr_voice_agent_bridge.openclaw_backend import DEFAULT_MODEL, OPENCLAW_TIMEOUT_S
from piotr_voice_agent_bridge.routing import RoutingBackend, strip_grok_prefix
from piotr_voice_agent_bridge.utterance import HistoryTurn, Utterance


def _post_reply(reply_url: str, utterance_id: str, text: str) -> int:
    body = json.dumps({"utterance_id": utterance_id, "text": text}).encode("utf-8")
    req = urllib.request.Request(
        reply_url, data=body, method="POST", headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=5.0) as resp:
        return int(resp.status)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Positive: core Polish forms and punctuation
        ("powiedz grokowi, żeby sprawdził pogodę", "żeby sprawdził pogodę"),
        ("Powiedz Grokowi: jaka jest pogoda?", "jaka jest pogoda?"),
        ("POWIEDZ GROKOWI sprawę", "sprawę"),
        ("powiedz grok sprawdź pocztę", "sprawdź pocztę"),
        ("powiedz groku co nowego", "co nowego"),
        ("powiedź grokowi o spotkaniu", "o spotkaniu"),
        ("zapytaj groka jaka pogoda", "jaka pogoda"),
        ("Zapytaj Groka, czy jutro pada?", "czy jutro pada?"),
        ("zapytaj grok o kurs euro", "o kurs euro"),
        ("zapytaj groku ile to kosztuje", "ile to kosztuje"),
        ("spytaj groka o termin", "o termin"),
        # Positive: STT and loanword declension variants
        ("zapytaj grocka o wynik", "o wynik"),
        ("powiedz grockowi żeby zadzwonił", "żeby zadzwonił"),
        ("Zapytaj Grok-a o pogodę", "o pogodę"),
        ("Powiedz Grok'owi, żeby kupił mleko", "żeby kupił mleko"),
        # Positive: leading punctuation, whitespace, wake word, NFD
        ("  ... Zapytaj groka, jak się masz?  ", "jak się masz?"),
        ("- Powiedz grokowi — kup kawę", "kup kawę"),
        ("Zapytaj Groka, -5 czy -10 jest większe?", "-5 czy -10 jest większe?"),
        ("Zapytaj Groka -5 stopni", "-5 stopni"),
        ('Powiedz grokowi: "cześć"', '"cześć"'),
        ("Ryszardzie, zapytaj groka o pogodę", "o pogodę"),
        ("Ryszardzie, Ryszardzie! Powiedz grokowi, żeby przypomniał.", "żeby przypomniał."),
        ("Powiedz, grokowi, żeby sprawdził kalendarz", "żeby sprawdził kalendarz"),
        ("Powiedz grokowi, z\u0307eby sprawdził Ło\u0301dz\u0301.", "żeby sprawdził Łódź."),
        # Empty remainder falls through (None -> default backend)
        ("powiedz grokowi", None),
        ("Zapytaj Groka.", None),
        ("Powiedz grokowi...", None),
        ("Ryszardzie, zapytaj groka!", None),
        ("Zapytaj groka ?!", None),
        # Negatives: must not route
        ("", None),
        ("   ", None),
        ("...", None),
        ("Która jest godzina?", None),
        ("Co sądzisz o groku?", None),
        ("Jutro zapytaj groka o pogodę", None),
        ("Proszę, powiedz grokowi o spotkaniu", None),
        ("Nie zapytaj groka o to", None),
        ("Grokowi powiedz, żeby sprawdził pogodę", None),
        ("Zapytaj mamę o pogodę", None),
        ("Powiedz mi co to jest grok", None),
        ("Powiedz grokbotowi o tym", None),
        ("Zapytaj grok_bot o pogodę", None),
        ("Powiedz grok/bot o pogodę", None),
        ("Ryszardzie, która jest godzina?", None),
        ("Ryszardzie", None),
        ("# zapytaj groka o pogodę", None),
    ],
)
def test_strip_grok_prefix(text: str, expected: str | None) -> None:
    assert strip_grok_prefix(text) == expected


class _RecordingBackend:
    def __init__(self, *, fail_close: bool = False) -> None:
        self.submitted: list[Utterance] = []
        self.closed = False
        self._fail_close = fail_close

    def submit(self, utterance: Utterance) -> None:
        self.submitted.append(utterance)

    def close(self) -> None:
        self.closed = True
        if self._fail_close:
            raise RuntimeError("close failed")


def test_routing_backend_dispatches_and_preserves_metadata() -> None:
    default = _RecordingBackend()
    grok = _RecordingBackend()
    backend: Backend = RoutingBackend(default=default, grok=grok)

    normal = sample_utterance(utterance_id="u-1", text="Która jest godzina?")
    routed = Utterance(
        utterance_id="u-2",
        satellite="voice-pe-bedroom",
        area="bedroom",
        text="Powiedz grokowi, żeby sprawdził pogodę",
        speaker="Maciej",
        follow_up=True,
        history=(HistoryTurn(role="user", text="hej"),),
    )
    bare = sample_utterance(utterance_id="u-3", text="Zapytaj groka.")

    backend.submit(normal)
    backend.submit(routed)
    backend.submit(bare)

    assert [u.utterance_id for u in default.submitted] == ["u-1", "u-3"]
    assert default.submitted[1].text == "Zapytaj groka."
    assert len(grok.submitted) == 1
    forwarded = grok.submitted[0]
    assert forwarded.utterance_id == "u-2"
    assert forwarded.text == "żeby sprawdził pogodę"
    assert forwarded.satellite == "voice-pe-bedroom"
    assert forwarded.area == "bedroom"
    assert forwarded.speaker == "Maciej"
    assert forwarded.follow_up is True
    assert forwarded.history == ()


def test_routing_backend_closes_both_even_if_default_raises() -> None:
    default = _RecordingBackend(fail_close=True)
    grok = _RecordingBackend()
    backend = RoutingBackend(default=default, grok=grok)
    with pytest.raises(RuntimeError, match="close failed"):
        backend.close()
    assert default.closed is True
    assert grok.closed is True


def test_build_backend_without_grok_logs_once_and_forwards_to_openclaw(
    caplog: pytest.LogCaptureFixture,
) -> None:
    on_reply, on_failure, collected = collect_events()
    server = FakeOpenclawServer(gate_open=True)
    config = AppConfig(
        backend="openclaw",
        openclaw=OpenclawSettings(
            base_url=server.url,
            model=DEFAULT_MODEL,
            timeout_seconds=OPENCLAW_TIMEOUT_S,
            api_key=Secret("test-openclaw-token"),
        ),
    )
    caplog.set_level(logging.INFO, logger="piotr_voice_agent_bridge.backend")
    backend = build_backend(config, on_reply, on_failure)
    try:
        backend.submit(sample_utterance(utterance_id="u-1", text="Zapytaj groka o pogodę"))
        server.wait_received(1)
        collected.wait_replies(1)
        assert collected.failures == []
        messages: Any = server.payloads[0]["messages"]
        assert messages[-1]["content"] == "Zapytaj groka o pogodę"
        inactive_logs = [
            r for r in caplog.records if "explicit Grok routing is inactive" in r.getMessage()
        ]
        assert len(inactive_logs) == 1
    finally:
        backend.close()
        server.close()


def test_dual_backend_routes_and_isolates_openclaw_session(tmp_path: Path) -> None:
    openclaw_server = FakeOpenclawServer(gate_open=True)
    webhook_server = FakeWebhookServer()
    on_reply, on_failure, collected = collect_events()
    toml = f"""backend = "openclaw"

[openclaw]
base_url = "{openclaw_server.url}"
escalate_model = ""

[grok_webhook]
webhook_url = "https://example.invalid/webhook"
"""
    _write_dir(
        tmp_path,
        toml,
        "OPENCLAW_TOKEN=test-openclaw-token\nGROK_WEBHOOK_KEY=test-grok-key\n",
    )
    config = load_config(tmp_path)
    assert config.openclaw is not None
    assert config.grok_webhook is not None

    test_config = replace(
        config,
        grok_webhook=GrokWebhookSettings(
            webhook_url=webhook_server.url,
            api_key=config.grok_webhook.api_key,
        ),
    )
    backend = build_backend(test_config, on_reply, on_failure, grok_reply_port=0)
    assert isinstance(backend, RoutingBackend)
    grok_backend = backend._grok
    assert isinstance(grok_backend, GrokWebhookBackend)
    host, port = grok_backend.reply_address
    reply_url = f"http://{host}:{port}/reply"
    try:
        # 1. OpenClaw turn 1 on pe-01 (speaker Maciej)
        backend.submit(
            Utterance(
                utterance_id="oc-1",
                satellite="pe-01",
                area="living_room",
                text="Która jest godzina?",
                speaker="Maciej",
                follow_up=False,
                history=(),
            )
        )
        openclaw_server.wait_received(1)
        collected.wait_replies(1)
        session_key_1 = openclaw_server.payloads[0]["user"]

        # 2. Grok-routed turn on the SAME satellite with a DIFFERENT speaker
        backend.submit(
            Utterance(
                utterance_id="gr-1",
                satellite="pe-01",
                area="living_room",
                text="Powiedz grokowi, żeby sprawdził pogodę",
                speaker="Iza",
                follow_up=False,
                history=(
                    HistoryTurn(role="user", text="Prywatna rozmowa z OpenClaw"),
                    HistoryTurn(role="assistant", text="Prywatna odpowiedź OpenClaw"),
                ),
            )
        )
        webhook_server.wait_received(1)
        assert webhook_server.received[0].utterance_id == "gr-1"
        assert webhook_server.received[0].text == "żeby sprawdził pogodę"
        assert webhook_server.received[0].history == ()
        assert len(openclaw_server.payloads) == 1

        # A /reply carrying an OpenClaw utterance_id must be ignored by the reply gate.
        spoof_status = _post_reply(reply_url, "oc-1", "Podszyta odpowiedź z webhooka.")
        assert spoof_status == 200
        assert ("oc-1", "Podszyta odpowiedź z webhooka.") not in collected.replies

        # Deliver asynchronous Grok reply on /reply
        status = _post_reply(reply_url, "gr-1", "Jutro będzie słonecznie.")
        assert status == 200
        collected.wait_replies(2)

        # 3. OpenClaw turn 2 on pe-01 (speaker Maciej again) — session untouched
        backend.submit(
            Utterance(
                utterance_id="oc-2",
                satellite="pe-01",
                area="living_room",
                text="Dzięki.",
                speaker="Maciej",
                follow_up=False,
                history=(),
            )
        )
        openclaw_server.wait_received(2)
        collected.wait_replies(3)
        assert openclaw_server.payloads[1]["user"] == session_key_1
        messages_2: Any = openclaw_server.payloads[1]["messages"]
        system_msg_2 = str(messages_2[0]["content"])
        assert "changed" not in system_msg_2.lower()
        assert collected.failures == []
        assert ("gr-1", "Jutro będzie słonecznie.") in collected.replies
    finally:
        backend.close()
        openclaw_server.close()
        webhook_server.close()


def test_build_backend_closes_openclaw_if_grok_init_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    on_reply, on_failure, _ = collect_events()
    closed = threading.Event()

    orig_close = oc_mod.OpenclawBackend.close

    def _tracked_close(self: oc_mod.OpenclawBackend) -> None:
        closed.set()
        orig_close(self)

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise OSError("port in use")

    monkeypatch.setattr(oc_mod.OpenclawBackend, "close", _tracked_close)
    monkeypatch.setattr(grok_mod, "GrokWebhookBackend", _boom)

    config = AppConfig(
        backend="openclaw",
        openclaw=OpenclawSettings(
            base_url="http://127.0.0.1:18789/v1/chat/completions",
            model=DEFAULT_MODEL,
            timeout_seconds=OPENCLAW_TIMEOUT_S,
            api_key=Secret("test-openclaw-token"),
        ),
        grok_webhook=GrokWebhookSettings(
            webhook_url="https://example.invalid/webhook",
            api_key=Secret("test-grok-key"),
        ),
    )
    with pytest.raises(OSError, match="port in use"):
        build_backend(config, on_reply, on_failure, grok_reply_port=0)
    assert closed.is_set()
