# T-013 log

## 2026-12-19

- Created branch `t013-openclaw-device-sessions` in a fresh worktree off
  `origin/main` (`aec0b57`). Left the main clone and its uncommitted T-011
  files untouched.
- Checked OpenClaw documentation
  (`https://docs.openclaw.ai/gateway/openai-http-api`) and upstream gateway
  implementation (`src/gateway/http-utils.ts`): `POST /v1/chat/completions`
  supports the OpenAI `user` field to derive a stable per-agent session key
  (`agent:<agentId>:openai-user:<user>`).
- Probed `http://127.0.0.1:18789/health` (`200 {"ok":true,"status":"live"}`)
  and `/v1/models` (`401 Unauthorized` without a bearer token). Authenticated
  live verification against the local gateway was skipped because obtaining a
  token would require reading forbidden secret files.
- Wrote `plan.md`.

- Implemented per-device OpenClaw session reuse via OpenAI `user` field
  (`voice-<device>-<YYYYMMDDTHHMMSSZ>`), configurable
  `openclaw.session_idle_seconds` (default 3600 s), sanitized
  speaker-change system note, and omission of duplicate bridge-side history
  on OpenClaw requests.
- Updated `docs/openclaw-backend.md`, `deploy/config.toml.example`, and
  `docs/design.md`.
- `make check` passed: ruff check clean, ruff format clean (48 files),
  pyright 0 errors, pytest 247 passed, 4 skipped.

- Codex read-only review round 1 (on `a183931`): found P1 (sanitized/truncated
  distinct satellites starting in the same UTC second could collide on `user`
  key) and P3 (400-digit TOML integer in `session_idle_seconds` raised
  `OverflowError` on `float()`).
- Fixed both: added deterministic 8-hex SHA-256 disambiguation when a device id
  is altered/truncated/fallback plus active-key collision guard; caught
  `OverflowError` in `_parse_openclaw`; added tests for both.

- Codex read-only review round 2 (on `65c7040`): found one P2 (with a
  subsecond idle timeout, evicting an expired session within the same UTC
  second could recreate its old `user` key). Fixed by tracking per-second
  base-key counts independently of `_sessions` (and removing `base_key` /
  `collision_seq` from `_DeviceSession`), plus a unit test covering same-second
  eviction.
- Re-ran `make check` and pushed `t013-openclaw-device-sessions` for PR.

## 2026-12-19 (follow-up)

- PR #9 was merged as `35f58ec` and deployed by the manager. Its live check
  passed: two requests with the same `user` value, and the second remembered
  the first.
- Follow-up branch `t013-followup-review-fixes` (worktree off `35f58ec`).
  Session state is now prepared in the worker, with a rollback for
  undelivered requests (connect failure or 4xx). Requests are serialized
  per device with a reference-counted lock. The restart nit is documented as
  accepted. See the plan addendum.
- Tests: rollback after a connect-refused POST and after a 4xx; state kept
  after an ambiguous 5xx; same-device ordering with no blocking across
  devices, and the lock table empties afterwards. The two contract tests
  that need two requests in flight now use two satellites.
- `make check`: 252 passed, 4 skipped; ruff and pyright clean.

- Codex read-only review, round 1 (`81ac27b`). P1: a `threading.Lock` is
  not FIFO, so same-device turns could be reordered. P2: a waiter that got
  the lock after `close()` could still send. Fixed both: a per-device FIFO
  queue filled in `submit()` order plus a condition variable, and close is
  checked before a waiter's turn starts. Tests: three back-to-back
  same-device requests (two waiters) arrive in order, and a queued request
  is not sent after `close()`. `make check`: 253 passed, 4 skipped.

- Codex read-only review, round 2 (`129acf2`). Two P2s, both fixed. A 4xx that
  lands in the same tick as the deadline is now returned as a rejection, so
  rollback still applies. The ordering test now waits for the workers to
  clean up their queues instead of racing them. Stopped after the second
  round, as agreed.

- Manager review of PR #10 approved it with two should-fixes, both done:
  - close() race: the queue wait loop now also checks `_closed`, and
    close() sets `_abort` while holding the lock.
  - Queue leak: `_post` always leaves its device queue in `finally`. If
    `worker.start()` fails, `submit` undoes the `_workers`, `_in_transit`
    and queue entries, then raises `BackendError`.
- Nits: close() clears `_device_queues`.
- New tests:
  - no send after close has started (the `_closed`-before-`_abort`
    interleaving);
  - an unexpected error in acquire, then in thread start, each followed by
    a successful next turn from the same device;
  - a queued timeout rolls back while a timeout after send keeps the state;
  - a read failure after send keeps the state (speaker note and session key
    checked on the next turn).
- `make check`: 258 passed, 4 skipped; ruff and pyright clean.

- Codex read-only review (`e35b45d`) found two P2s, both fixed:
  - With a frozen injected clock, waiting in the queue could restart the
    wall-time budget. One wall deadline is now captured at submit and used
    for both the queue wait and the POST.
  - A 4xx at the deadline was reported as `refused`. It is reported as
    `timeout` again; the observed status is kept separately so rollback
    still applies.
