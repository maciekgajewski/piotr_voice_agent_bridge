# T-016 log

## 2026-12-22

- Created design-only task directory `docs/tasks/T-016-voice-cascade-design/` on
  branch `t016-voice-cascade-design` off `origin/main` (`55bde9c`).
- Checked public OpenClaw docs and upstream PRs:
  - Native `model.fallbacks` is provider/transport failover only, not semantic or
    cross-agent escalation.
  - `/v1/chat/completions` docs do not yet list `response_format`; upstream
    PR #82004 adds forwarding, so host support must be verified with a one-shot
    live probe before implementation (with tagged-prefix fallback ready).
  - `agents.entries.<id>` has no `systemPrompt` key; bridge's per-request
    `role: "system"` message cleanly holds the `voice` instruction, output
    contract, and Europe/Warsaw local time without touching shared `AGENTS.md`.
- Incorporated Maciej's 12:47 CET scope update: dropped security trade-off and
  speaker-gated escalation (escalation is unconditional), and added latency-only
  evaluation + live A/B proposal for restoring `exec`/`fs` tools on `voice`.
- Skipped editing `docs/tasks/README.md` to avoid conflicting with uncommitted
  T-011 changes in the main clone's working tree.
