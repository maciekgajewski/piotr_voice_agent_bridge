# T-006: openclaw backend

## Goal

Implement the openclaw `Backend` against its OpenAI-compatible loopback
`/v1/chat/completions` endpoint, tested only with a fake HTTP server on
an ephemeral `127.0.0.1` port. The backend must pass
`BackendContractSuite`. Never contact the real openclaw, never bind or
call port 18789, and never read files owned by that service's account.

## Scope

- `submit` returns quickly and POSTs the system prompt, history, and
  latest text as chat messages with `model: "openclaw/voice"`.
- The reply is `choices[0].message.content` in the HTTP response.
- Non-200 is `refused`; connection errors (including
  `http.client.HTTPException` and `UnicodeEncodeError`) are
  `unreachable`; a deadline miss is `timeout`. The worker uses the same
  try/finally slot-release and fixed-message logging as the Grok
  webhook backend.
- Auth is `Authorization: Bearer` from `OPENCLAW_TOKEN`. No proxy, no
  redirects. The deadline is a single total timeout from `submit`
  (production default 85 s; tests may pass a shorter value).
- Config already requires a loopback `openclaw.base_url` (default
  `http://127.0.0.1:18789/v1/chat/completions`), a fixed model, and a
  fixed 85 s timeout. The backend constructor also rejects a
  non-loopback URL.
- Docs: `docs/openclaw-backend.md` with placeholders only, plus a
  manual test checklist in the PR.

## Out of scope

- Talking to the real openclaw endpoint or reading its files.
- M-3 and T-007 (the dry-run).
- Deploy, firewall, and hardware.
- T-005 (Grok dry-run).

## Steps

1. Write this plan, then implement the backend, fake server, tests and
   docs on branch `t-006-openclaw-backend` in a worktree.
2. Run `make check`, including a mutation check that the malformed-
   response test fails without the guarded behaviour.
3. Open a PR with a summary and the manual test checklist, and wait
   for CI.
4. Try one Codex review in read-only mode; skip it if quota is
   exhausted. Do not use the bypass flag.
5. Leave the PR open. Do not merge.

## Acceptance criteria

- `make check` and CI are green.
- `BackendContractSuite` passes with `supports_late_reply = False`.
- Tests use only fake HTTP on ephemeral loopback ports, never port
  18789.
- Secrets never appear in logs, `str`/`repr`, or the git tree.
- A mutation check shows the malformed-response test fails when the
  guarded behaviour is removed, then the production code is restored.
