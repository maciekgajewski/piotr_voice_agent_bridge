# T-015 log

## 2026-12-21

- Confirmed root cause from `piotr_voice_agent_bridge` (`core.py`, `docs/design.md`
  §8 Decision 5, git history) and `piotr_the_ai_server`
  (`ai_server/utils/processing.py`, `config.example.yaml`): busy fillers were
  never implemented in the bridge (original design chose silence), and neither
  backend emits progress events.
- Confirmed hub playback lifecycle in `piotr_voice_hub` (`hub/commands.py`,
  `hub/session.py`, `docs/design.md`): `speak` returns `ack` with `playback_id`
  and guarantees one `playback_finished` event per acked playback while the hub
  runs; any `speak` during an open playback is rejected with `busy`.
- Task assigned T-015 (`t015-busy-filler`) because T-014 is taken by the
  parallel Grok routing task (`t014-grok-routing`). PR #10 is already merged on
  `origin/main` (`3cd4a06`).
- Created worktree and wrote `plan.md`.
- Implemented `bridge.filler_interval_s` (`BridgeSettings`, default `5.0`, `0`
  disables), wired into `Bridge` from `__main__.py`.
- Replaced `_silence_watch` in `core.py` with `_pending_watch`, `_play_filler`,
  `_wait_playback_finished`, and `_wait_clock_or_events`. Fillers use
  `listen_after: False`, skip without retry on `busy`, and wait for the hub's
  `playback_finished` event (bounded by `FILLER_PLAYBACK_TIMEOUT_S = 10.0`).
  `_on_handoff` stops new fillers and awaits any in-flight filler before
  speaking the reply or failure fallback.
- Updated `docs/design.md` §3 and §8 Decision 5.
- Added 17 unit tests across `tests/test_config.py` and `tests/test_core.py`
  (plus `auto_finish_playback` and real-hub `busy` tracking in `FakeHub`).
- `make check` passed: ruff, format, pyright (0 errors), pytest (275 passed,
  4 skipped).
- Opened PR #11 (`t015-busy-filler`).
- Codex read-only review round 1 found:
  - P1: `_on_handoff` could accept a late reply arriving past the 90 s
    fallback deadline while `_pending_watch` was blocked inside `_play_filler`.
    Fixed by storing `fallback_deadline` on `_Pending` and checking
    `self._clock.now >= pending.fallback_deadline` in `_on_handoff`.
  - P2: `next_filler_at` was computed from filler completion rather than
    start, drifting the cadence by playback duration. Fixed by advancing
    `next_filler_at` in O(1) multiples of `filler_interval_s` from the
    previous tick (skipping missed ticks).
- Added unit tests for both findings (`test_late_reply_during_filler_after_fallback_deadline_is_dropped`,
  `test_filler_cadence_anchored_to_start_time`).
- Codex read-only review round 2 found:
  - P1: hub disconnect before filler ACK caused `HubClient.close()` to cancel
    the `wait_reply` future, raising `CancelledError` and killing
    `_pending_watch` (losing the 90 s fallback). Fixed by catching
    `CancelledError` around `wait_reply` and re-raising only when
    `self._closed` or `current_task().cancelling() > 0`.
  - P2: two concurrent pending requests on the same satellite could let one
    request's filler collide with the other's reply. Fixed with a per-satellite
    `asyncio.Lock` and reply-priority waiter counter so replies/fallbacks wait
    for any in-flight filler on that satellite and suppress new fillers until
    spoken.
- Added unit tests for both (`test_hub_disconnect_before_filler_ack_preserves_fallback`,
  `test_two_pending_requests_same_satellite_reply_waits_for_other_filler`).
