# T-004: Grok webhook backend and the /reply endpoint

## Goal

Implement the Grok Bot webhook backend and its loopback `/reply` endpoint,
tested only against a fake HTTP server on an ephemeral `127.0.0.1` port. The
backend must pass `BackendContractSuite`. No request is made to the real Grok
webhook, and tests never read the production config directory or real secrets.

## Scope

- `submit` POSTs the utterance JSON (the §2 / §7 text fields) to the
  configured webhook URL with `Authorization: Bearer <key>`. A 200 means the
  run started; the call itself returns quickly.
- Non-200, unreachable, and a webhook POST timeout are reported with
  `on_failure` after `submit` returns (`refused`, `unreachable`, and
  `timeout` respectively).
- The backend serves `POST /reply` on `127.0.0.1:8752` only, accepting
  `{utterance_id, text}` and delivering `on_reply` correlated by
  `utterance_id`.
- The HTTP client ignores proxy environment variables and does not follow
  redirects, so the Bearer key cannot be sent to a different host.
- The webhook POST deadline starts when `submit` begins (connect time counts).
- Config already requires `grok_webhook.webhook_url` and `GROK_WEBHOOK_KEY`.
  Loopback `http`/`https` URLs are allowed so tests can inject a transport;
  non-loopback URLs stay HTTPS-only.
- A drafted routine prompt for M-1, with no secrets, usernames, hostnames, or
  home paths.

## Out of scope

- Talking to the real Grok webhook or reading the production `*.env` files.
- M-1 / M-2 (Maciej creates the bot and stores the key) and T-005 (the
  dry-run gate).
- The openclaw adapter (T-006).
- Deploy, firewall, and hardware.

## Steps

1. Write this plan, then implement the backend, `/reply` server, tests and
   prompt on branch `t-004-grok-webhook`.
2. Run `make check` until it is green, including a couple of mutation checks
   that prove the new tests catch removed behaviour.
3. Open a PR with a summary and a manual test checklist, and wait for CI.
4. Run one Codex review in read-only mode (two rounds at most); fix P1 and
   in-scope P2s and defer the rest.
5. Leave the PR open. Do not merge. Do not start T-005.

## Acceptance criteria

- `make check` and CI are green.
- `BackendContractSuite` passes against the Grok backend.
- Tests use only fake HTTP on ephemeral loopback ports.
- `/reply` binds `127.0.0.1` only; production default port is 8752.
- Secrets never appear in logs, `str`/`repr`, or the git tree.
- Mutation checks show the new tests fail when the guarded behaviour is
  removed, then the production code is restored.
