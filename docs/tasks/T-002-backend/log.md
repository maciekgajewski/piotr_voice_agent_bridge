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
