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
