# T-015: Periodic busy filler while backend request is pending

## Goal

Restore the periodic Polish busy filler (e.g. "Chwileczkę.", "Już się robi.",
"Momencik.") played roughly every 5 s while any backend request is pending,
stopping as soon as the reply (or failure/fallback) arrives and never
overlapping the reply audio.

## Confirmed root cause

1. In the old `piotr_the_ai_server`, `await_with_processing_updates` ran a
   periodic 5 s heartbeat (`processing_updates.interval_seconds = 5.0`) that
   spoke short Polish cues while awaiting the model.
2. In `piotr_voice_agent_bridge`, busy fillers were never implemented: original
   `docs/design.md` §8 Decision 5 (29 Nov 2026) chose silence after the
   accepted cue. Neither `openclaw` (`/v1/chat/completions`, `stream: False`)
   nor `grok_webhook` emits progress events, and `Bridge` only started the 90 s
   `_silence_watch` fallback timer.

## Scope

- Add `bridge.filler_interval_s` to `config.toml` (`BridgeSettings`, default
  `5.0`; `0` disables fillers; negative or non-finite values rejected).
- Wire `filler_interval_s` from `__main__.py` into `Bridge`.
- Replace `_silence_watch` in `core.py` with a unified per-pending
  `_pending_watch` task that schedules fillers every `filler_interval_s` while
  the backend request is pending and falls back at `FALLBACK_S` (90 s).
- Fillers use `speak` with `listen_after: False`, single attempt (no 20 s busy
  retry), and wait for the hub's `playback_finished` event (bounded by
  `FILLER_PLAYBACK_TIMEOUT_S = 10.0` and woken on hub disconnect or bridge
  close).
- On reply or backend failure, `_on_handoff` signals the watcher to stop
  scheduling new fillers and awaits any in-flight filler playback to finish
  before speaking the reply/fallback, preventing audio overlap or hub `busy`
  rejection.
- Update `docs/design.md` §3 and §8 Decision 5.
- Add unit tests covering: slow backend playing N fillers, stopping at reply,
  reply waiting for an in-flight filler to finish before `speak`, fast reply
  playing zero fillers, timer cancellation on error/timeout/fallback,
  `listen_after: False` on fillers, and `bridge.filler_interval_s` config
  parsing.

## Out of scope

- Any change to `piotr_voice_hub` or `piotr_the_ai_server`.
- Deploying to production or restarting any running service.
- Changing live `config.toml` or secrets.

## Acceptance criteria

- `make check` (ruff, format, pyright, pytest) passes.
- Read-only Codex review is clean (P1 and in-scope P2 fixed).
- Manual hardware test checklist included in the PR.
