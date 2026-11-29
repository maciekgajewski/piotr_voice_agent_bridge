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
