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
- Follow-up research (read-only): ModelRouter PR #54562 closed unmerged
  (2026-04-28), so not in 2026.12.15 (`5a832c2` = tag `v2026.12.15`); its signals
  are retries/tool calls/context/errors and it swaps models within one agent.
  claw-llm-router is a prompt pre-classifier provider proxy (port 8401) that edits
  openclaw.json. Issue #4658 closed not_planned. None covers a fluent refusal or
  cross-agent tools; kept the bridge cascade. `openclaw` CLI is not on
  grok-developer's PATH, so no local version check. Recorded manager defaults
  for Q2–Q4; Q1 open.
- Maciej approved the T-016 design (12:58 CET) with Q2-Q4 defaults. Implemented cascade.py, config.py, backend.py, openclaw_backend.py, docs/example config updates, and unit/integration tests in test_cascade.py.
- Codex review round 1 found P1 (replaying HTTP 5xx from Leg 1 onto Leg 2 could double-execute side-effecting tool calls) and P2 (logging model-supplied reason verbatim at INFO). Fixed both: HTTP 5xx now fails without replay, INFO logs only fixed escalation categories with sanitized detail at DEBUG, and regression tests added.
- Voice exec/fs A/B result (Sysadmin CLI test, 24 calls/variant; config-only, no code impact):
  deny-as-is median 7.41 s vs. runtime+fs allowed median 7.47 s (no meaningful overall latency
  difference). Calendar was refused 3/3 in both variants, and in B voice spent up to ~11 s
  (one run 22.8 s) before refusing. Recommendation: allow runtime+fs on voice, pending Maciej's OK.
  The 15 s Leg 1 cap bounds the slow-refusal-then-escalate path while the 5 s busy filler covers it.
- Codex review round 2 found 0 P1 and 2 P2s: (1) empty string content on Leg 1 was rejected before parse_leg1_reply() could escalate it (fixed with allow_empty=cascade_leg1); (2) slow-trickling Connection: close response bodies could outlive Leg 1 deadline because http.client detaches conn.sock (fixed by tracking the response socket and bounding chunked reads by remaining deadline). Added regression tests for both.

### 2026-12-22 13:35 CET — Independent review fixes (5 findings, 0 P1)
- P2 (`_post_with_deadline` boundary race + cap): return an already-populated result when no abort was requested instead of raising `TimeoutError`; raised `DEFAULT_ESCALATE_LEG1_TIMEOUT_S` from `15.0` to `25.0` s so HA lights (11–13 s) and weather (14 s) stay on Leg 1 while slow calendar refusals still escalate; documented the remaining Leg 1 timeout double-execution trade-off in `plan.md` and `docs/openclaw-backend.md`.
- P2 (`parse_leg1_reply` plain text): only syntactically broken structured output (starting with `{`, a code fence, or `STATUS:` that fails to parse) counts as `malformed` and escalates; plain Polish text is spoken as `ok` unless `is_refusal_phrase` matches. Updated `plan.md` and tests.
- P2 (`_post_once` response leak): bound `response = None` before `try:` and closed it in `finally:` so non-200 and `_OversizeReply` paths do not leak responses.
- P3 (docs & `OpenclawSettings`): updated `plan.md` status and `escalate_model` default description; made `OpenclawSettings.escalate_model` default to `DEFAULT_OPENCLAW_ESCALATE_MODEL` (`"openclaw/main"`).
- P3 (refusal list & tests): dropped redundant `"nie mam narzedzia"` from `_REFUSAL_PHRASES`; added tests for boundary race, response close, plain-text Leg 1, per-device FIFO behind escalation, and session rollback (both legs undelivered vs. Leg 1 timeout).
