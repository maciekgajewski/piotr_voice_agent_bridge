# T-004 log

- Planned the Grok webhook backend and the loopback `/reply` endpoint.
  Interpretations (flag if a later design change is needed):
  - The webhook payload is the utterance text fields from design.md §2 / §7
    (`utterance_id`, `satellite`, `area`, `text`, `speaker`, `follow_up`,
    `history`).
  - A non-200 webhook response (including an unfollowed 3xx) is `refused`;
    a connection error is `unreachable`; a POST that exceeds the deadline
    is `timeout`.
  - The webhook POST deadline is a fixed 5 s and starts when `submit`
    begins, because a 200 only means the run started. The 85 s figure in
    the design is for the openclaw adapter, which waits for the reply in
    the HTTP response.
  - `/reply` accepts a JSON body `{utterance_id, text}` even without a
    particular `Content-Type`, so a simple `curl -d` works. It binds
    `127.0.0.1` only; tests use an ephemeral port.
  - `grok_webhook.webhook_url` may be loopback `http` or `https` so tests
    can point at a fake server; any non-loopback URL must still be HTTPS.

- Implemented ``GrokWebhookBackend`` and ``POST /reply`` on ``127.0.0.1``.
  Production binds port 8752; tests use an ephemeral port. ``submit``
  returns quickly and POSTs the utterance JSON with a Bearer key on a
  worker thread. The client uses an empty proxy handler and does not
  follow redirects. The POST deadline is 5 s and starts at ``submit``.
  ``build_backend`` constructs this backend from config; tests may pass
  ``grok_reply_port=0``. Loopback ``http`` webhook URLs are allowed for
  the fake server. The drafted routine prompt is in
  ``docs/grok-webhook-routine.md``.

  ``make check``: 137 passed, 3 skipped.

  Mutation checks (temporary edits to ``grok_webhook.py``, then restored):
  - Delete the ``Authorization`` header:
    ``test_webhook_sends_bearer_and_utterance_fields`` fails.
  - Treat every webhook status as 200:
    ``test_non_200_is_refused_via_on_failure`` fails.
  - Drop ``_NoRedirect`` so urllib follows a 302:
    ``test_redirect_is_not_followed`` fails.

- Codex review session ``01a2288c-05ef-7b73-8fd9-32f81f4a8f10`` (round 1).
  Fixed the P1: an accepted webhook run now releases its pending slot after
  120 s (configurable in tests) so unanswered runs cannot fill the queue;
  a late ``/reply`` is still delivered. Fixed in-scope P2s: an early
  ``/reply`` cannot leave a stale pending entry; the webhook deadline is
  measured from ``submit`` and only the HTTP status is read; accepted
  ``/reply`` sockets have a timeout and a bound on concurrent handlers;
  the drafted prompt sends JSON on stdin to a fixed ``curl`` command
  rather than interpolating the answer into the shell; the config loader
  stays HTTPS-only (tests construct settings directly for the fake
  loopback server). Fixed the P3: the fake webhook publishes the
  Authorization header before recording receipt.

- Codex review session ``01a22891-0336-73b3-a648-22b0ecdecb24`` (round 2,
  last). No P1s. Deferred the remaining P2s: an early ``/reply`` should
  not drop the in-transit entry until the POST worker finishes; ``close()``
  should not return while a ``/reply`` handler can still start a callback;
  the pending-slot TTL thread can raise ``ValueError`` if ``sleep`` is
  given a negative duration after a late wake. No third review round.

- CI on d0247b1 failed once: test_async_failure_after_submit raced
  because emit_failure could run before the POST worker recorded the
  pending slot. The test hook now waits briefly for that slot. While
  fixing that, also applied the three P2s deferred in round 2: an early
  /reply no longer drops the in-transit entry; close() joins
  /reply handlers before it returns; the pending-TTL thread computes
  remaining time once per iteration so sleep cannot get a negative
  duration. No third Codex round.
