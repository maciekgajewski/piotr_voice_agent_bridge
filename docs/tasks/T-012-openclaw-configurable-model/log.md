# T-012 log

## 2026-12-11

- Started from `origin/main` at 12cd7ae in a new worktree on branch
  `t-012-openclaw-configurable-model`. Task number: `docs/tasks/README.md`
  lists T-001 to T-011 (T-011 is an uncommitted local proposal in the
  main clone), so the next unused number is T-012.
- The repo had no existing agent-id pattern, so the pattern from the
  task brief is used: `openclaw/[A-Za-z0-9][A-Za-z0-9_-]{0,63}`,
  matched with `re.fullmatch` and `re.ASCII`.
- `backend.py` passes `settings.model` to `OpenclawBackend`, and the
  backend puts `self._model` into the payload, so no backend code
  change is needed.
- Implemented: `config.py` accepts an optional `openclaw.model`, default
  `openclaw/voice`, validated with
  `re.compile(r"openclaw/[A-Za-z0-9][A-Za-z0-9_-]{0,63}", re.ASCII)` and
  `fullmatch`. The `timeout_seconds` rejection and the loopback-only
  `base_url` check are unchanged.
- Tests: `tests/test_config.py` covers the default, 8 valid values and
  29 invalid values, and checks that `timeout_seconds` and a
  non-loopback `base_url` are still rejected with a custom model set.
  `tests/test_openclaw_backend.py` loads `model = "openclaw/ryszard"`
  from a temp config dir, builds the backend with `build_backend`, and
  checks that the fake server receives `model: "openclaw/ryszard"`.
- Docs: `docs/openclaw-backend.md` (new "Choosing the agent" section,
  step 4 updated) and `deploy/config.toml.example`.
- `make check`: ruff, format check and pyright clean; pytest 218 passed,
  4 skipped.
- Codex read-only review (`codex exec --sandbox read-only review --base main`,
  session 01a26463-ae88-7fc2-96e2-17fb61cdab66) on ccbdd6f: one P2, no P1.
  - P2: "Update the approved design before allowing agent overrides".
    `docs/design.md` §5 says `submit` posts `model: "openclaw/voice"` and
    lists a dedicated, restricted `voice` agent, while the format check
    cannot verify an agent's permissions.
  - Not changed in this PR. The manager asked for this change on Maciej's
    behalf, and `docs/design.md` was kept out of scope. The PR description
    calls out the design difference, as AGENTS.md allows, and asks for
    Maciej's decision on a design update. The docs now say to point
    `openclaw.model` only at an agent restricted like `voice`.
  - Codex could not run pytest inside its read-only sandbox (no writable
    temporary directory). `make check` passes outside the sandbox.
- Manager review of PR #8 at 36ab3f4: approved, with two small follow-ups.
  - `docs/design.md` §5 now notes that `openclaw.model` in `config.toml`
    can select another agent as `openclaw/<agentId>`, defaulting to
    `"openclaw/voice"`.
  - `tests/test_config.py`: the invalid-model test now asserts that the
    `ConfigError` message equals the fixed text exactly, for every
    parametrized invalid value. A `value not in message` check was tried
    first, but `"openclaw/"` and `"openclaw"` are substrings of the fixed
    message itself, so it failed for those two cases. Exact equality
    covers all cases, short values included.
- `make check`: ruff, format check and pyright clean; pytest 218 passed,
  4 skipped.
