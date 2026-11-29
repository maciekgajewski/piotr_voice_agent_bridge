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
