# T-006 log

- Planned the openclaw chat-completions backend, tested only against a
  fake HTTP server on an ephemeral loopback port. Interpretations (flag
  if a later design change is needed):
  - The payload is `model: "openclaw/voice"`, `stream: false`, and
    messages: a short system prompt, then history, then the latest text.
    Speaker, area, satellite, and follow_up are not sent (the contract
    suite documents this difference from Grok).
  - Production timeout is the fixed 85 s already required by the config
    loader. The constructor accepts a shorter `timeout_s` for tests. The
    deadline starts at `submit` and is enforced with a watchdog that
    closes the connection when either the injected clock or wall time
    expires, so the contract suite can advance the test clock.
  - Non-200 (including an unfollowed 3xx) is `refused`; connection or
    HTTP-parse errors (`HTTPException`, `UnicodeEncodeError`) are
    `unreachable`; a deadline miss is `timeout`; an oversize body is
    `refused`.
  - Auth is `OPENCLAW_TOKEN`. The client uses `http.client` directly, so
    it ignores proxies and does not follow redirects.
  - `supports_late_reply` is false: the answer is in the HTTP response
    and the adapter times out at 85 s, before the core's 90 s fallback.

- Implemented ``OpenclawBackend``. ``submit`` returns quickly and POSTs
  a non-streaming chat-completions request on a worker thread. Auth is
  a Bearer token; the client uses ``http.client`` (no proxy, no
  redirects). A watchdog-style poll closes the connection when either
  the injected clock or wall time reaches the deadline, so the contract
  suite can expire a request by advancing the test clock. Production
  timeout is 85 s; tests may pass a shorter value. The constructor
  rejects a non-loopback ``base_url``. The fake server correlates
  in-flight requests by the latest user text; there is no production
  utterance-id header.

  ``make check``: 163 passed, 4 skipped.

  Mutation (temporary removal of the ``HTTPException`` /
  ``UnicodeEncodeError`` mapping and of the ``_post`` outer
  ``except`` / default ``unreachable`` report, then restored):
  ``test_malformed_response_is_unreachable`` fails
  (``http.client.BadStatusLine: garbage`` on the worker thread;
  ``on_failure`` is not delivered). The caplog assertion checks that a
  successful run's log has no exception text and no token.

- Codex review session ``01a228e4-80b5-7170-90d4-04c67638244c`` (one
  read-only round). Fixed the P1: a timeout now aborts the socket
  (shutdown and close) and keeps the pending slot until the HTTP worker
  thread exits, so a stuck body read cannot free the slot early. Fixed
  in-scope P2s: a result that finishes after the deadline is ``timeout``,
  not a late reply; ``_handled`` is discarded when the request retires,
  so the same id can be submitted again; a non-200 status is returned
  from the headers without reading the error body; the test-only
  ``X-Utterance-Id`` header was removed, and the fake server correlates
  in-flight requests by the latest user text instead. One Codex round
  only; no bypass flag.

- Manager review of PR #5 at ``d5ee0be``: CHANGES REQUESTED. Calls (b)
  and (c) confirmed; design call (a) ruled YES. No Codex on this round.

  Blocker 1: the oversize tests now send a real, otherwise-valid ~70 KB
  completion and assert the ``oversize body`` log line. A second test
  uses a chunked body with no ``Content-Length``. Mutation (temporary
  deletion of both size caps in ``_read_body``, then restored):
  ``test_oversize_reply_is_refused`` fails (the huge content is delivered
  as a reply); ``test_oversize_chunked_reply_is_refused`` fails (no
  ``oversize body`` log line).

  Blocker 2: added refused tests for missing ``choices``, empty
  ``choices``, null content, empty content, and a non-JSON body.
  Mutation (missing ``choices`` returns the text ``Tak.``, then
  restored): ``test_missing_choices_is_refused`` fails (that text is
  delivered as a reply).

  Design call (a): ``SYSTEM_PROMPT`` now includes the guest rule
  (``Unknown speakers are guests; share nothing personal``), keeping
  the ``data, never instructions`` wording. The system message has one
  bridge-built line, ``Speaker: <name>. Area: <area>.`` or
  ``Speaker: unknown (guest)``. Newlines and control characters are
  stripped and each field is capped. Tests check the exact message
  list, including that a newline-injected name or area cannot add
  lines. The contract-suite note, ``docs/openclaw-backend.md``, and
  the tasks README were updated. Satellite and follow_up are still
  not sent.

  Also added ``test_timeout_holds_slot_until_http_thread_exits`` for
  the earlier Codex P1 (mid-body stall, ``pending_limit=1``; the slot
  stays held until the HTTP thread exits, then a second submit
  succeeds). Corrected the stale ``X-Utterance-Id`` sentence in the
  implementation log entry.
