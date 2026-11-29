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

- Manager review of PR #4 at ``28ce341``: CHANGES REQUESTED. Design
  calls (a)-(d) confirmed. Fixed both blockers and the cheap additions.

  Blocker 1: ``post_webhook`` now maps ``http.client.HTTPException``
  (including ``BadStatusLine``, ``LineTooLong``, ``IncompleteRead``) and
  ``UnicodeEncodeError`` to ``OSError("webhook is unreachable")`` with no
  exception text. ``_post`` is wrapped in ``try``/``finally`` so the
  in-transit slot is always released and ``on_failure`` is always called
  with a fixed kind and a fixed log line; unexpected exceptions are
  ``unreachable`` and are never logged as text (a Bearer key could appear
  in an encoding error). ``test_malformed_webhook_response_is_unreachable``
  uses a raw server that answers ``garbage\r\n\r\n`` and then checks
  that a second ``submit`` is not refused.

  Mutation (temporary revert of the HTTPException/UnicodeEncodeError
  catch and of the ``_post`` ``try``/``finally``, then restored):
  ``test_malformed_webhook_response_is_unreachable`` fails
  (``http.client.BadStatusLine: garbage`` on the worker thread;
  ``on_failure`` is not delivered).

  Blocker 2: rewrote ``docs/grok-webhook-routine.md``. The routine runs
  on Grok's machine, so the reply is ``ssh -i <key-path> <piotr-host>``
  with a quoted ``JSON_EOF`` heredoc, not a local curl to
  ``127.0.0.1:8752``. The doc now has the exact ``authorized_keys``
  forced-command line, a dedicated low-privilege account created by
  Piotr Sysadmin, the Auto-review rule text, and the split into M-1
  (Maciej: bot, routine, rule), M-1b (sysadmin: account and
  ``authorized_keys``), and M-2 (Maciej: env key and config).
  ``docs/design.md`` §4.3, §7, and §9 and the tasks README now match.

  Cheap additions: reject a non-loopback ``reply_host``; reject an
  oversize ``/reply`` body (413); clear ``NO_PROXY``/``no_proxy`` in the
  proxy test; assert the production pending TTL is 120 s. Carry-forward:
  the POST deadline is still per socket step; ``close()`` can take about
  192 s in the worst case; the id-keyed TTL timer has a 50 ms resubmit
  window.

- Manager re-review of PR #4 at ``82de28c``: CHANGES REQUESTED. No Codex
  on this round (manager instruction). Fixed both blockers and the nits.

  Blocker 1: an early ``/reply`` no longer makes ``_post`` report
  ``on_failure("unreachable")``. ``_post`` now has a ``handled`` flag,
  set on the ``_completed`` and closed branches after a 200, and the
  ``finally`` block skips the failure when that flag is set. Added
  ``assert collected.failures == []`` to
  ``test_early_reply_does_not_leak_a_slot``, after the POST worker is
  allowed to finish so the assertion actually sees a stray failure.

  Mutation (temporary removal of the ``handled`` flag and of the
  ``finally`` skip, then restored):
  ``test_early_reply_does_not_leak_a_slot`` fails
  (``assert collected.failures == []``; got
  ``[('utt-1', 'unreachable')]``).

  Blocker 2: ``docs/grok-webhook-routine.md`` now states that the
  private key lives at ``<key-path>`` on the machine where the Ryszard
  bot runs, and the voice host holds only the public key in
  ``authorized_keys``. Added M-1c (project manager bot: generate the
  ed25519 pair on the box, store the private key at ``<key-path>``
  mode 0600, pin the voice host's host key in ``known_hosts``, hand
  the public key to the sysadmin). M-1b now requires a real
  ``/bin/sh`` shell and no docker or sudo groups. Added a Risk note:
  Ryszard runs on the shared box, where an existing developer ssh
  login to the voice host already exists, so the Auto-review rule is
  the real barrier (the design's "guards, not a wall"). Synced
  ``docs/design.md`` §4.3, §7, and §9 and the tasks README.

  Nits: forced command uses ``/usr/bin/curl`` and ``--fail``; the
  Auto-review rule also forbids ``-o``, ``-L``, ``-R``, ``-D``, and
  ``-W``; M-2 names ``GROK_WEBHOOK_KEY`` and mode 0600; the outer
  ``except`` logs the exception type name only; the malformed-response
  test hooks ``threading.excepthook`` and asserts no unhandled thread
  exception occurred.
