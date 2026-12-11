# T-012 — Configurable `openclaw.model`

## Goal

Let the host `config.toml` choose which openclaw agent the bridge
targets, so the live bridge can use the Richard/Ryszard agent instead
of the dedicated `voice` agent. Requested by the project manager on
Maciej's behalf (11 Dec 2026).

## Scope

- `openclaw.model` becomes optional in `config.toml`. The default
  stays `"openclaw/voice"`.
- The value must be a string matching, with `re.fullmatch` and
  `re.ASCII`:

  ```
  openclaw/[A-Za-z0-9][A-Za-z0-9_-]{0,63}
  ```

  That is `openclaw/<agentId>`, where the agent id is 1–64 ASCII
  letters, digits, `_` or `-`, and starts with a letter or digit.
  Anything else raises `ConfigError`. The error does not echo the
  value.
- `openclaw.timeout_seconds` stays rejected (fixed at 85).
  `openclaw.base_url` stays loopback-only. Neither check changes.
- The backend already sends `settings.model`; add a test that a
  configured custom model reaches the request payload.
- Update `tests/test_config.py`, `docs/openclaw-backend.md` and
  `deploy/config.toml.example`.

## Out of scope

- Any deploy, config change on the host, or openclaw change.
- `docs/design.md` (it describes `model: "openclaw/voice"`, the
  default; a design edit, if wanted, goes in its own PR).
- Other model spellings that openclaw accepts (`openclaw:<id>`, bare
  ids, `default`); only `openclaw/<agentId>` is allowed.

## Steps

1. Allow and validate `openclaw.model` in `config.py`.
2. Add config tests and a backend payload test.
3. Update the docs and the config example.
4. `make check`, Codex read-only review, push, open the PR.

## Acceptance criteria

- No `model` key gives `openclaw/voice`.
- Valid values such as `openclaw/ryszard` are kept as given.
- Invalid values fail with `ConfigError`.
- `timeout_seconds` and non-loopback `base_url` are still rejected.
- `make check` passes.
