# T-003 log

## 2026-11-29

- Started T-003 on branch `t-003-bridge-core`.
- Hub WS protocol (read-only, from the hub design §6 and API command
  router; the hub repo was not modified):
  - Endpoint path `/ws`. Envelope: `type`, `satellite`, `ts`, `data`.
  - `transcript_final` data: `utterance_id`, `text`, `raw_text`,
    `follow_up`, `speaker` (`{name, confidence}` or `null`), `audio_ms`.
    Area comes from a `satellite` event (`area`, `connected`, `state`).
  - Commands: `{type, id, satellite, data}`. `release` has empty data.
    `speak` data is `text` plus optional `listen_after` (default false).
  - Replies: `ack` / `error` with `reply_to`. Error codes include `busy`.
- Interpretations (flagged in the PR if a later design change is needed):
  - Dedupe key is the `text` field (post-phrase transcript), first wins
    inside 3 s. The duplicate still gets `release`, so that satellite does
    not sit in `processing`.
  - The 30/hour cap also skips `submit` but still sends `release`. No
    extra spoken phrase is defined for a cap hit, so none is spoken.
  - Empty `text` or an unknown satellite area: `release` only, no submit.
  - Spoken fallbacks are stored in history as assistant turns.

- Implemented the core, hub client, `Clock` / `SystemClock`, optional
  `[hub] websocket_url` (loopback `ws`/`wss` only), a local fake hub on an
  ephemeral `127.0.0.1` port, and `python -m piotr_voice_agent_bridge`.
- Extended `TestClock` with an injected async `sleep` woken by `advance`,
  and set `__test__ = False` so pytest does not collect it.
- `make check` is green (102 passed, 2 skipped). Busy-retry tests yield
  briefly so the core is inside `clock.sleep` before `advance`.

- Codex review session ``01a22850-e53a-7192-a598-b0350106d401`` (round 1).
  Fixed both P1s: do not cancel a silence-fallback task once it has
  started speaking; signal hub-reader termination with an event so a full
  event queue cannot drop the only disconnect notification.
  Fixed in-scope P2s: retry ``speak`` only after an explicit ``busy`` (do
  not replay after an acknowledgement timeout); count refused submits
  toward the hourly cap; bound command sends; register reply futures only
  when the caller will wait; back off on a normal hub close; exit the CLI
  if the bridge task fails.
  Deferred: dispatch playback off the handoff drain / event consumer, and
  hub-client proxy plus off-loopback redirect rejection (see the
  carry-forward list).

- Codex review session ``01a22857-3b1b-79d0-bdf6-2e08565ced33`` (round 2,
  last). Fixed the P1: connect with ``proxy=None`` and reject
  off-loopback handshake redirects. Fixed small in-scope P2s: close a
  handshake that finishes after shutdown; ignore a non-string event
  ``type`` without killing the reader, and always close the socket if
  the reader fails; recheck the busy-retry deadline after sleeping.
  Deferred playback dispatch (already listed) and the two P3s (test
  thread-id list, CLI logs to stdout). No third review round.

- Manager review of PR #3 at ``0fee445``: CHANGES REQUESTED. Implemented
  the blockers, the further rulings, and the nits. Rulings (b), (c) and
  (d) were already as required; dedupe still uses a short window, first
  wins, duplicates are released, and a later identical question goes
  through.

  Blocker 1: dedupe now normalises with casefold, punctuation stripped
  and whitespace collapsed, and the window is ``bridge.dedupe_window_s``
  (default 3 s) instead of a core constant.

  Blocker 2: ``test_callbacks_after_close_are_ignored`` now invokes the
  captured core callback from a ``threading.Thread`` after ``close()``.
  ``test_reply_racing_with_close_is_not_spoken`` emits from a worker
  thread and pauses after the handoff closed-check so ``close()`` can
  run in the race window.

  Blocker 3: ``test_busy_for_twenty_seconds_drops_reply`` asserts the
  give-up warning and that a later clock advance sends no further speak.
  ``test_speak_ack_timeout_does_not_retry`` advances the injected clock
  past a retry interval before asserting.

  Mutation checks (temporary core edits, then restored; all failed as
  required):
  - After-close and close-race: making ``Bridge.close()`` a no-op caused
    both tests to fail because ``Pada.`` was spoken.
  - Busy 20 s: removing the give-up deadline caused the test to fail on
    the missing "giving up speak" warning.
  - Ack timeout: changing the timeout path to ``continue`` caused the
    test to fail (a second speak after the clock advance).

  Rulings: history keeps 6 question-and-answer pairs (12 messages);
  design.md wording updated. Each handoff item runs as its own task so
  satellite B cannot hear the 90 s fallback because A is busy-retrying;
  the remaining carry-forward is only the synchronous ``BackendError``
  fallback on the event consumer.

  Nits: a single ``validate_hub_url`` in config; a refused submit
  records the dedupe entry; reconnect backoff resets only after the
  connection has been up for 5 s; ``except Exception`` in the core is
  narrowed to hub transport errors; the weaker
  ``test_submit_returns_before_reply`` was dropped; the reconnect test
  waits for ``clock.sleep`` before advancing. No safe T-002 FakeBackend
  bookkeeping trim was obvious without adding more, so that was left
  alone.

- Codex review session ``01a2286b-bdbe-7351-8ba2-2fb184475fe6`` (round 1
  of this review cycle). No P1s. Fixed in-scope P2s: a send on a cleared
  connection now raises ``ConnectionError`` so reconnect can handle it;
  ``_connected_at`` is cleared before each handshake so a later failed
  connect cannot inherit a previous stable session; reconnect backoff
  sleep is interrupted by ``close()``. Deferred: the synchronous
  ``BackendError`` fallback on the event consumer (already carried
  forward). Deferred P3s: the close-race test still copies
  ``Handoff.submit``; the speak thread-id list; CLI logs to stdout.

- Codex review session ``01a2286e-c990-7a42-a267-2d1d7dbd9b72`` (round 2,
  last). No P1s. Deferred the remaining P2s: the synchronous
  ``BackendError`` fallback on the event consumer, and the
  ``wait_reply()``/``close()`` race that can drop an already-resolved
  acknowledgement. Deferred the same P3s as round 1. No third review
  round.
