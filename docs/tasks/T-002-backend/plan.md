# T-002: Backend interface, config selection, FakeBackend

## Goal

Define the pluggable Backend interface, load backend selection from config,
provide a FakeBackend, and land a reusable contract test suite. No bridge
core, and no Grok or openclaw implementation.

## Scope

- An `Utterance` payload with the text fields from design.md §2 / §7:
  `utterance_id`, `satellite`, `area`, `text`, `speaker`, `follow_up` and
  `history`.
- A `Backend` interface: `submit(utterance)` returns quickly; a reply is
  delivered later through a callback as `reply(utterance_id, text)`.
- Backend errors: refused, unreachable, and timeout (the cases the design
  gives for the core's spoken fallback). Late replies are still delivered to
  the callback; dropping them after 90 s stays with the core (T-003).
- Config selection of `fake`, `grok_webhook` or `openclaw`, with non-secret
  settings in `config.toml` and secrets in `*.env` files in the same
  directory. Production uses the host config directory named in AGENTS.md.
  Callers pass the directory in; tests use a temporary directory and never
  read the production directory or real secrets.
- Secrets are never printed, logged, committed, or interpolated into
  `str`/`repr`. `*.env` files must not be group- or world-accessible.
- `FakeBackend`, with a reusable contract suite (submit, async reply, late
  reply, refusing / unreachable / timeout backends) that later backends can
  subclass.

## Out of scope

- Bridge core (release, dedupe, history expiry, fallback timers, busy retry,
  rate cap, speaking).
- The Grok webhook backend, the `/reply` endpoint, and the openclaw adapter.
- Network access, deploys, and hardware.

## Steps

1. Write this plan, then implement the types, interface, config loader,
   FakeBackend and tests on branch `t-002-backend`.
2. Run `make check` until it is green.
3. Open a PR and wait for CI.
4. Run a Codex review in read-only mode on the PR diff; fix what it finds.
5. Leave the PR open for independent review. Do not merge.

## Acceptance criteria

- `make check` and CI are green.
- The contract suite covers submit, async reply, late reply, and a refusing
  backend (plus unreachable and timeout).
- Tests never read the production config directory or real secrets.
- No secrets appear in logs, `str`/`repr`, or the git tree.
- `build_backend` constructs FakeBackend and rejects the not-yet-implemented
  Grok and openclaw backends clearly.
- No bridge core and no network client.
