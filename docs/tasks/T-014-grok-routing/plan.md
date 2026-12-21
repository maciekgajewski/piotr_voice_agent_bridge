# T-014: Explicit routing to Grok Bot

## Goal

When `backend = "openclaw"` and `[grok_webhook]` is also configured, route
utterances that start with an explicit Polish trigger phrase (`powiedz grokowi…`
or `zapytaj groka…`, plus common inflections and STT variants) to
`grok_webhook` with the trigger phrase stripped. All other utterances continue
to go to OpenClaw unchanged.

## Scope

- Allow `config.toml` to configure `[grok_webhook]` alongside
  `backend = "openclaw"` (requiring `GROK_WEBHOOK_KEY` only when
  `[grok_webhook]` is present).
- Pure, deterministic prefix matcher `strip_grok_prefix(text)` in
  `routing.py`:
  - Matches only at the start of the utterance (after optional leading
    punctuation/whitespace and an optional leading wake word `Ryszardzie`).
  - Handles Polish verbs (`powiedz`, `zapytaj`, `spytaj`, diacritic-folded)
    paired with Grok forms (`grok`, `groka`, `grokowi`, `groku` and close STT
    variants `grock*`, including hyphen/apostrophe loanword forms such as
    `Grok-a`, `Grok'owi`).
  - Strips the trigger phrase and separator punctuation while preserving the
    remainder's original casing, diacritics, and trailing punctuation.
  - Empty remainder (no alphanumeric character left) returns `None` so the
    original utterance falls through to OpenClaw rather than sending an empty
    prompt or speaking a connection-failure fallback.
- `RoutingBackend` implementing `Backend`, wired in `build_backend` when
  `backend == "openclaw"` and `config.grok_webhook is not None`.
  - When `backend == "openclaw"` and `config.grok_webhook is None`, log once
    and return `OpenclawBackend` directly (exact previous behaviour).
  - Grok-routed utterances bypass `OpenclawBackend` completely, leaving
    per-device OpenClaw session state and FIFO queues untouched.
- Table-driven unit tests for phrase variants and negatives, config tests for
  dual-backend configs, and integration tests verifying OpenClaw session
  isolation and end-to-end routing.
- Update `deploy/config.toml.example`.

## Out of scope

- Changes to `piotr_voice_hub`, OpenClaw, or the live production config/service.
- Mid-sentence routing, intent classification, or routing for other backends.
- Busy-filler playback (handled in a separate task).

## Steps

1. Write `plan.md` and `log.md`, register T-014 in `docs/tasks/README.md`.
2. Add `src/piotr_voice_agent_bridge/routing.py` (`strip_grok_prefix`,
   `RoutingBackend`).
3. Extend `config.py` (`load_config`) and `backend.py` (`build_backend`) to
   support optional `[grok_webhook]` alongside `backend = "openclaw"`.
4. Update `deploy/config.toml.example`.
5. Add table-driven phrase tests, config tests, and dual-backend integration
   tests; run `make check`.
6. Open PR, wait for CI, run Codex review, fix P1/in-scope P2 findings, merge
   onto `main` via squash merge, and verify `main` CI.

## Acceptance criteria

- `make check` (ruff, pyright, pytest) passes cleanly.
- Table-driven tests cover Polish inflections, STT variants, leading
  punctuation/case, optional leading wake word, empty remainder fallback, and
  negatives (mid-sentence `grok`, reversed word order, non-Grok targets).
- Dual-backend config loads both OpenClaw and Grok webhook settings; missing
  `[grok_webhook]` keeps existing OpenClaw-only behaviour and logs once.
- Grok-routed utterances do not alter OpenClaw per-device session keys or
  speaker tracking.
- Codex review is clean and CI is green on PR and `main`.
