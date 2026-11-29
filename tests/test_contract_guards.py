"""Negative tests: the contract suite must fail adapters that cheat."""

from dataclasses import replace

import pytest
from contract_suite import BackendContractSuite, BackendHarness

from piotr_voice_agent_bridge.backend import FailureCallback, FailureKind, ReplyCallback
from piotr_voice_agent_bridge.testing import FakeServer
from piotr_voice_agent_bridge.utterance import Utterance


class _BadSuite(BackendContractSuite):
    __test__ = False
    backend_cls: type

    def make_harness(
        self,
        on_reply: ReplyCallback,
        on_failure: FailureCallback,
        reply_text: str,
        *,
        pending_limit: int = 32,
    ) -> BackendHarness:
        del pending_limit
        server = FakeServer(gate_open=False)
        backend = self.backend_cls(on_reply, on_failure, reply_text, server)
        return BackendHarness(
            backend=backend,
            server=server,
            emit_reply=backend.emit_reply,
            emit_failure=backend.emit_failure,
            arm_transport_error=server.arm_error,
        )


# The cheats live in the harness emitters (emit_reply / emit_failure),
# except WaitsInSubmit, which blocks on the transport inside submit, and
# StripsContext, which drops history and speaker before they reach the server.
class AlwaysUtt1:
    def __init__(
        self,
        on_reply: ReplyCallback,
        on_failure: FailureCallback,
        reply_text: str,
        server: FakeServer,
    ) -> None:
        self._on_reply = on_reply
        self._on_failure = on_failure
        self.server = server
        self._pending: list[str] = []
        self._closed = False

    def submit(self, utterance: Utterance) -> None:
        self.server.received.append(utterance)
        self._pending.append(utterance.utterance_id)

    def emit_reply(self, utterance_id: str, text: str, *, after_s: float = 0) -> None:
        if after_s:
            self.server.clock.advance(after_s)
        if self._closed or not self._pending:
            return
        self._pending.pop(0)
        self._on_reply("utt-1", text)

    def emit_failure(self, utterance_id: str, kind: FailureKind, *, after_s: float = 0) -> None:
        if after_s:
            self.server.clock.advance(after_s)
        if self._closed or utterance_id not in self._pending:
            return
        self._pending.remove(utterance_id)
        self._on_failure(utterance_id, kind)

    def close(self) -> None:
        self._closed = True
        self._pending.clear()


class WaitsInSubmit:
    def __init__(
        self,
        on_reply: ReplyCallback,
        on_failure: FailureCallback,
        reply_text: str,
        server: FakeServer,
    ) -> None:
        self._on_reply = on_reply
        self.server = server
        self._reply_text = reply_text
        self._closed = False

    def submit(self, utterance: Utterance) -> None:
        self.server.gate.wait()
        self.server.received.append(utterance)
        self._on_reply(utterance.utterance_id, self._reply_text)

    def emit_reply(self, utterance_id: str, text: str, *, after_s: float = 0) -> None:
        if after_s:
            self.server.clock.advance(after_s)
        self._on_reply(utterance_id, text)

    def emit_failure(self, utterance_id: str, kind: FailureKind, *, after_s: float = 0) -> None:
        del utterance_id, kind, after_s

    def close(self) -> None:
        self._closed = True


class DropsLate:
    def __init__(
        self,
        on_reply: ReplyCallback,
        on_failure: FailureCallback,
        reply_text: str,
        server: FakeServer,
    ) -> None:
        self._on_reply = on_reply
        self._on_failure = on_failure
        self.server = server
        self._pending: list[str] = []
        self._closed = False

    def submit(self, utterance: Utterance) -> None:
        self.server.received.append(utterance)
        self._pending.append(utterance.utterance_id)

    def emit_reply(self, utterance_id: str, text: str, *, after_s: float = 0) -> None:
        if after_s:
            self.server.clock.advance(after_s)
        if self._closed or utterance_id not in self._pending:
            return
        if self.server.clock.now >= 90:
            self._pending.remove(utterance_id)
            return
        self._pending.remove(utterance_id)
        self._on_reply(utterance_id, text)

    def emit_failure(self, utterance_id: str, kind: FailureKind, *, after_s: float = 0) -> None:
        if after_s:
            self.server.clock.advance(after_s)
        if self._closed or utterance_id not in self._pending:
            return
        self._pending.remove(utterance_id)
        self._on_failure(utterance_id, kind)

    def close(self) -> None:
        self._closed = True
        self._pending.clear()


class StripsContext:
    def __init__(
        self,
        on_reply: ReplyCallback,
        on_failure: FailureCallback,
        reply_text: str,
        server: FakeServer,
    ) -> None:
        self._on_reply = on_reply
        self._on_failure = on_failure
        self.server = server
        self._pending: list[str] = []
        self._closed = False

    def submit(self, utterance: Utterance) -> None:
        self.server.received.append(replace(utterance, speaker=None, history=()))
        self._pending.append(utterance.utterance_id)

    def emit_reply(self, utterance_id: str, text: str, *, after_s: float = 0) -> None:
        if after_s:
            self.server.clock.advance(after_s)
        if self._closed or utterance_id not in self._pending:
            return
        self._pending.remove(utterance_id)
        self._on_reply(utterance_id, text)

    def emit_failure(self, utterance_id: str, kind: FailureKind, *, after_s: float = 0) -> None:
        if after_s:
            self.server.clock.advance(after_s)
        if self._closed or utterance_id not in self._pending:
            return
        self._pending.remove(utterance_id)
        self._on_failure(utterance_id, kind)

    def close(self) -> None:
        self._closed = True
        self._pending.clear()


class _AlwaysUtt1Suite(_BadSuite):
    backend_cls = AlwaysUtt1


class _WaitsInSubmitSuite(_BadSuite):
    backend_cls = WaitsInSubmit


class _DropsLateSuite(_BadSuite):
    backend_cls = DropsLate


class _StripsContextSuite(_BadSuite):
    backend_cls = StripsContext


def test_always_utt1_fails_out_of_order() -> None:
    with pytest.raises(AssertionError, match="utt-2"):
        _AlwaysUtt1Suite().test_out_of_order_replies_keep_their_ids()


def test_wait_in_submit_fails_the_gate() -> None:
    with pytest.raises(AssertionError, match="gate was closed"):
        _WaitsInSubmitSuite().test_submit_returns_before_gate_opens()


def test_drops_late_fails_late_reply() -> None:
    with pytest.raises(AssertionError, match="callback"):
        _DropsLateSuite().test_late_reply_is_still_delivered_past_fallback()


def test_strips_context_fails_payload_hook() -> None:
    with pytest.raises(AssertionError, match="Anna"):
        _StripsContextSuite().test_history_and_speaker_reach_the_transport()
