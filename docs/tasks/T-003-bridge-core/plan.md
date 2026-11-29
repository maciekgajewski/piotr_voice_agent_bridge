# T-003: Bridge core

## Goal

Implement the bridge core against a local fake hub WebSocket server and
`FakeBackend`. The core is a normal hub consumer: it releases accepted
utterances, submits them to the backend, speaks replies, and applies the
guards in `docs/design.md` §3.

## Scope

- Subscribe to the hub WS API and reconnect with backoff.
- On `transcript_final`, send `release` at once, build the `Utterance`, and
  `submit` it.
- Speak a reply with `listen_after: true`.
- Dedupe (normalised text, configurable window, default 3 s), history of
  6 question-and-answer pairs per satellite with 5-minute expiry,
  90 s silence fallback, immediate failure fallback, busy retry (1 s, up to
  20 s), 30 submits/hour.
- Thread-safe marshalling wrapper and `close()` behaviour from T-002
  (including the T-003 carry-forward tests in `docs/tasks/README.md`).
- Optional loopback-only `hub.websocket_url` in config, default
  `ws://127.0.0.1:8750/ws`.
- A test that secret values are never logged.
- Injected clock; tests do not sleep more than about 1 s of wall time.

## Out of scope

- Real hub, Grok, or openclaw connections.
- The Grok `/reply` HTTP endpoint (T-004).
- Deploy, Docker Compose, systemd.
- Changing the hub repo.

## Steps

1. Read the hub WS protocol (message names and fields) from the hub's public
   design and API code, without modifying that repo.
2. Add a `websockets` dependency and a small hub client.
3. Implement the core (handoff, history, dedupe, rate cap, fallbacks, speak
   retry, reconnect).
4. Test against a fake hub bound to an ephemeral `127.0.0.1` port.
5. `make check`, Codex read-only review (at most two rounds), PR.

## Acceptance

- The behaviours in Scope are covered by tests, including the four T-003
  carry-forward tests.
- `make check` is green.
- No usernames, hostnames, home or key paths in the docs.
