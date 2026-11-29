# T-002 log

## 2026-11-29

- Started T-002 from main after T-001 merged.
- Interface is synchronous: `submit` returns quickly and a reply callback is
  invoked later. No asyncio yet; T-003 or T-004 can change that if the core
  or a network client needs it.
- Config is TOML (`config.toml`) plus `*.env` in a caller-supplied directory,
  so tests can use a temporary directory. TOML is in the standard library, so
  no new dependency. History turns are `role` (`user` or `assistant`) plus
  `text`; the design does not specify the turn shape.
- FakeBackend holds pending replies until `emit_replies()` so tests stay
  deterministic (no sleeps or threads).

- Codex read-only review (`codex exec --sandbox read-only review --base main`):
  - P2: reject symlinked `*.env` files so secrets are read only from the
    supplied config directory.
  - P2: a non-string `backend` value is a `ConfigError`, not `TypeError`.
  - P2: Grok `webhook_url` must be https (loopback HTTP is not allowed).
  - P2: the openclaw client timeout is fixed at 85 s and is not configurable.
  - P2: the late-reply contract now delivers with `after_s=90` so a backend
    that dropped replies at the fallback deadline would fail.
  - P3: FakeBackend's pending reply queue is bounded and further submits are
    refused rather than growing without limit.

- PR #2 review (CHANGES REQUESTED): async `on_failure(utterance_id, kind)`
  for refused, unreachable and timeout after `submit` returns; threading and
  `close()` contract documented on the Backend interface (the core marshals
  callbacks, for example with `call_soon_threadsafe`; a full handoff is
  dropped and logged; `close` abandons pending work and must not invoke
  callbacks after it returns). Contract suite now covers two in-flight
  utterances with out-of-order replies, a gated transport that asserts
  `submit` returns before the gate opens, a late reply after an injected
  clock is advanced past 90 s, a fake-server hook for history and speaker,
  and a caller-supplied expected reply text. Negative tests record that
  the four cheating adapters now fail the suite. Config nits folded in
  (`O_NOFOLLOW` + `fstat` 0600, config dir not group/world-writable, URL
  hardening, openclaw limited to `127.0.0.1` and `::1`, inline `#` in
  `.env` rejected, `conftest.py` instead of `pythonpath`).
- Correction: the earlier late-reply contract (emit with `after_s=90` while
  `FakeBackend.emit_replies` discarded `after_s`) would not have caught a
  backend that dropped replies at the fallback deadline. The suite now
  injects a clock, advances it past 90 s, and then releases the reply.

- Codex read-only review of the PR #2 follow-up (`codex exec --sandbox
  read-only review --base main`):
  - P2: open ``*.env`` with ``O_NONBLOCK`` as well as ``O_NOFOLLOW`` so a
    named pipe cannot hang config loading.
  - P2: the history/speaker contract opens the transport gate and waits for
    the payload, so an adapter that delivers asynchronously can still pass.
  - P2: ``openclaw.model`` is fixed at ``openclaw/voice``. ``base_url`` stays
    configurable but only for literal ``127.0.0.1`` and ``::1``, as required
    by the PR review.
  - P3: ``emit_replies`` checks ``close()`` before each delivery so a
    callback that closes the backend abandons the rest of the flush.
  - P3: the full-queue contract now configures ``pending_limit=2`` on the
    harness instead of skipping adapters that omit the attribute.

- PR #2 re-review: the transport gate now blocks on a ``threading.Event``
  (with a timeout); ``submit`` is exercised on a thread and must return
  within 0.5 s while the gate is closed; FakeBackend's worker waits on the
  gate and worker exceptions are surfaced to the test. Test doubles moved
  to ``piotr_voice_agent_bridge.testing``. T-003 carry-forward lists the
  marshalling, full-handoff, post-close, and close-race tests.
- Close wording (aligned with the Backend interface): ``close`` stops
  accepting work. Pending replies and failures are abandoned and must not
  be delivered; ``close`` must not invoke callbacks after it returns. A
  callback that the backend has already handed to the core's marshal may
  still run; the core must ignore callbacks after it has closed the
  backend.

- Codex read-only review of the re-review follow-up:
  - P2: in-flight transport workers count toward ``pending_limit``, and
    finished workers are not retained.
  - P2: contract tests open the gate and wait for the request before
    injecting a reply or failure.
  - P3: a present but non-table ``openclaw`` section is a ConfigError,
    instead of silently using defaults.

- Codex review (second pass on the re-review):
  - P2: emitters synchronize with ``close()`` so a callback not yet invoked
    cannot run after ``close`` returns; a callback may still call ``close``.
  - P2: ``FakeServer`` / ``Gate`` start open, so ordinary FakeBackend use
    does not block transport workers. Contract tests pass a closed gate.
  - P2: the contract suite waits for reply and failure callbacks instead of
    asserting immediately after inject.

- Codex review (third pass):
  - P2: ``submit`` registers and starts the transport worker under the lock
    so ``close()`` cannot miss it.
  - P2: the out-of-order test waits for the ``utt-2`` callback before
    injecting ``utt-1``, and does not assume callback scheduling order.
  - P3: contract tests now close the backend in a ``finally`` / context
    manager even when an assertion fails.

- Codex review (fourth pass):
  - P2: `close()` called from a callback does not wait for other
    callback threads (avoids a deadlock); the wait for external callers
    is bounded.
  - P3: the history/speaker test uses the harness yielded by `_running()`
    instead of opening a second one.

- Codex review (fifth pass):
  - P2: emitters check a close-returned flag after a test hook and skip
    starting a callback once `close()` has returned; covered by a
    deterministic race test.
  - P2: the gated contract test waits until a caller is held at the gate
    before opening it, so a backend that records the request immediately
    does not pass.

- Codex review (sixth pass):
  - P2: callback invocation runs under an RLock shared with `close()`,
    so a new callback cannot start after shutdown; a callback may still
    call `close()`.
  - P2: a transport-gate timeout completes the utterance with
    `on_failure(..., timeout)` instead of leaving it pending.
  - P3: the close-abandons test uses two in-flight IDs, one for a reply
    and one for a failure.

- Codex review (seventh pass):
  - P2: `close()` skips joining the current thread so a timeout callback
    can close the backend without a RuntimeError.
  - P2: IDs become eligible for `emit_replies` only after the transport
    has accepted them; a gate timeout still reports `on_failure`.
  - P3: the payload test compares the full utterance, including distinct
    area and satellite values and `follow_up=True`.

- Codex review (eighth pass):
  - P2: the close-during-flush test asserts that exactly one reply is
    delivered, regardless of which ID arrived first.
  - P2: the late-reply test advances the injected `server.clock` before
    emit, and adapters are required to use that clock.

- Codex review (ninth pass):
  - P2: the in-flight slot is released in the same locked step that moves
    a request to pending, before `record_received` exposes it.
  - P2: `close()` skips worker joins from any callback context, not only
    from worker threads.
  - P3: unterminated quoted values in `.env` files are rejected without
    echoing the secret.

- Codex review (tenth pass):
  - P2: `emit_replies` keeps undelivered IDs in a flushing count so
    overlapping submits cannot exceed `pending_limit`.
  - P2: the late-reply contract can be skipped by adapters that time out
    before the 90 s core deadline (`supports_late_reply = False`); those
    adapters cover the deadline with `on_failure(..., timeout)`.

- Codex review (eleventh pass):
  - P2: `emit_reply`, `emit_failure`, and a gate timeout keep the
    request in the flushing count until the callback returns or is
    abandoned, so overlapping submits still hit the pending limit.
  - P2: adapters that set `supports_late_reply = False` must also set
    `adapter_timeout_s`; the suite leaves a request unanswered, advances
    the injected clock, and asserts `on_failure(..., timeout)` with no
    harness-injected failure. FakeBackend covers this with a second
    contract class. `FakeServer.accept` honours both the injected clock
    and wall time.
  - P3: a quoted env credential with trailing content (including a
    comment that itself contains quotes) is rejected.

- Codex review (twelfth pass):
  - P2: a transport timeout now leaves `_in_transit` and enters
    `_flushing` in the same locked step, so the occupied count never
    drops in a gap. A unit test covers pending + timeout-transition
    with `pending_limit=2`.
  - P2: the unanswered-timeout contract waits until the request is
    held (deadline armed), asserts no callback yet, then advances the
    clock past the deadline.

- Codex review (thirteenth pass):
  - P2: `assert_received_payload is a hook so openclaw can check the
    messages it actually posts instead of a full Utterance equality.
  - P2: unreachable is armed before submit and must fire without the
    remote receiving a payload; refused and timeout stay post-receive.
  - P2: the unanswered-timeout contract advances to just before the
    deadline, waits for the adapter to process the clock, asserts
    silence, then crosses the deadline.

- Codex review (fourteenth pass):
  - P2: the unreachable contract now also asserts the server received
    nothing.
  - P2: the unanswered-timeout contract opens the gate, confirms receipt,
    withholds the reply, then advances the clock across the deadline.
    FakeBackend honours an optional request_timeout_s after acceptance.
  - P2: FakeServer.accept rechecks the deadline before treating a late
    gate open as acceptance, with a regression test.

- Codex review (fifteenth pass):
  - P2: the request deadline is armed under the same lock that moves the
    id to pending, before `record_received`.
  - P2: `emit_reply` / `emit_failure` / `emit_replies` check the stored
    deadline when they claim a pending id and deliver `timeout` instead
    of a late reply.
  - P2: a duplicate outstanding utterance id is refused so the in-transit
    set cannot collapse two workers into one slot.
  - P3: `arm_error` is consumed under the server lock.

- Codex review (sixteenth pass):
  - P2: each timeout worker carries a submit token and only claims the
    pending request if that token still matches, so a reused id cannot
    inherit the previous wall deadline.
  - P2: `_claim_pending_reply` uses the same stored clock and wall
    deadlines as the timeout worker.
  - P3: transport-failure ids are added to `_flushing_ids` until the
    callback finishes.

- Documented the approved `openclaw.base_url` rule in `docs/design.md`:
  the default is `http://127.0.0.1:18789/v1/chat/completions`; a loopback
  `127.0.0.1` or `::1` override is allowed; model and the 85 s timeout
  stay fixed. Further timeout/deadline hardening of FakeBackend is out of
  T-002 scope and will be deferred if a later review still asks for it.

- Final Codex read-only review (session 01a22840-ee3f-7b43-b964-7ceed990e6ad):
  no P1. In-scope P2: the default ``openclaw.base_url`` is now the full
  documented endpoint, and a custom path is preserved.
  Out-of-scope P2 (deferred to the T-006 carry-forward): the 85 s client
  timeout should start at ``submit`` and count connection time; FakeBackend
  still arms ``request_timeout_s`` after acceptance. No further deadline
  machinery will be added in T-002.

