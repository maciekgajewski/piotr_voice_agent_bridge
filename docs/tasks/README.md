# Tasks

Priority is the table order. Status is `planned`, `in progress`, `blocked` or
`done`.

| Task | Scope | Status |
|---|---|---|
| [T-001](T-001-skeleton/) | Repo skeleton: AGENTS.md, `make check`, CI | done |
| [T-002](T-002-backend/) | Backend interface, config selection, FakeBackend, contract tests | done |
| [T-003](T-003-bridge-core/) | Bridge core against a fake hub and the FakeBackend (see carry-forwards) | done |
| [T-004](T-004-grok-webhook/) | Grok webhook backend and the `/reply` endpoint (fake HTTP) | done |
| T-005 | Grok dry-run gate (waits for M-1/M-1b/M-1c/M-2; stop if the median is over 45 s) | planned |
| [T-006](T-006-openclaw-backend/) | openclaw adapter, tested only against a fake server and the contract suite | done |
| T-007 | openclaw dry run (waits for M-3) | planned |
| [T-008](T-008-deploy/) | Production deploy with backend grok_webhook (systemd --user; see docs/deploy.md) | in progress |
| T-009 | Hardware acceptance, run once per backend (needs Maciej's go) | planned |
| T-010 | Docs (needs Maciej's go) | planned |
| [T-014](T-014-grok-routing/) | Explicit prefix routing to Grok webhook alongside OpenClaw | in progress |

M-1 (Maciej: Ryszard bot, webhook routine, Auto-review rule), M-1b
(Piotr Sysadmin: dedicated reply account and forced-command
``authorized_keys``), M-1c (project manager bot: generate the reply key
pair on the box, store the private key, pin the host key, and hand the
public key to the sysadmin), and M-2 (Maciej: ``GROK_WEBHOOK_KEY`` in
the 0600 env file, and config) are
described in ``docs/grok-webhook-routine.md``. M-3 is done by Maciej or
the openclaw account owner (enable the openclaw endpoint, create the
restricted voice agent, and store the credential). They are not tasks in
this repo.

## Carry-forwards

- T-003: required tests:
  - a callback from a worker thread is marshalled onto the loop;
  - a full handoff drops the event and logs it without blocking;
  - callbacks after close() are ignored;
  - a reply that races with close is not spoken.
- Later: a synchronous ``BackendError`` fallback still runs on the hub
  event consumer, which can delay ``release`` for other satellites.
  Dispatch that fallback separately. If the hub disconnects after a
  ``speak`` send but before ``wait_reply()``, ``close()`` can drop a
  already-resolved acknowledgement and ``wait_reply()`` then raises
  ``RuntimeError``; keep the future with the caller across send and ack.
- Later: the CLI should send logs to stdout to match the logging contract.
  ``handoff_limit`` no longer caps concurrent handlers (the drain starts a
  task per item and frees the queue slot immediately). Reply futures leak
  if a hub send fails after the future is registered. The reconnect
  backoff sleep can be left pending if ``run()`` is cancelled. The
  two-satellite busy-playback test should confirm satellite B's playback
  more tightly. A speak retry started just before the 20 s deadline still
  gets the full send and acknowledgement timeouts; cap those waits at the
  time remaining under the deadline.
- Later: the Grok webhook POST deadline is still per socket operation, not
  a single end-to-end deadline from ``submit``. ``close()`` can take about
  192 s in the worst case (joining 32 hung POST workers, 6 s each). The
  pending-slot TTL is one timer per utterance id with a 50 ms poll, so a
  resubmit of the same id in that window can be discarded by the previous
  timer.
- Later: FakeBackend currently arms ``request_timeout_s`` after transport
  acceptance — do not grow that timer further in T-002. The openclaw
  adapter sends speaker and area as one sanitized line in the system
  message (newlines and control characters stripped, fields capped). It
  does not send satellite or follow_up. ``close()`` aborts in-flight connections and joins
  workers with a short timeout; if a worker ignores the close, that join
  can still block for about 2 s per worker.
