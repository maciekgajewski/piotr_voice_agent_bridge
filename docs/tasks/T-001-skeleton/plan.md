# T-001: Repo skeleton

## Goal

Create the public MIT repository `maciekgajewski/piotr_voice_agent_bridge` and
land a reviewable skeleton: project rules, tooling, CI, and a minimal package.
No bridge logic.

## Scope

- README, LICENSE (MIT, Copyright 2026 Maciej Gajewski) and `.gitignore`.
- uv-managed `pyproject.toml`: ruff, pytest, pyright, Python 3.12 (same bound
  as `piotr_voice_hub`).
- `Makefile` with `make check` (ruff check, ruff format --check, pyright,
  pytest).
- GitHub Actions CI running `make check` on `pull_request` and on push to
  `main`.
- Minimal package `src/piotr_voice_agent_bridge/` and a trivial test.
- `AGENTS.md` with SIMPLICITY, NARROW SCOPE, RELIABILITY, the 11 engineering
  principles, and the project rules (task directories, one branch and one PR
  per task, Codex read-only review, secrets, loopback-only binds, no firewall
  changes, no deploys without Maciej's own words).
- `docs/tasks/README.md` listing T-001..T-010.
- This `plan.md` and an append-only `log.md`.
- A public-safe `docs/design.md`.

## Out of scope

- Backend interface, FakeBackend, bridge core, webhook, `/reply`, openclaw
  adapter, dry runs, deploys, hardware acceptance, and any speaking or
  production change.

## Steps

1. Create the public MIT repository under `maciekgajewski`.
2. Seed `main` with README and LICENSE.
3. Implement the skeleton on branch `t-001-skeleton`.
4. Run `PATH=$HOME/.local/bin:$PATH make check` until it is green.
5. Open a PR and wait for CI to go green.
6. Run a Codex review in read-only mode on the PR diff; fix what it finds.
7. Leave the PR open for independent review. Do not merge.

## Acceptance criteria

- The repository is public, MIT-licensed, and named
  `maciekgajewski/piotr_voice_agent_bridge`.
- `make check` is green on the development host.
- CI is green on the PR.
- `AGENTS.md` contains the project rule, the 11 engineering principles, and
  the project rules listed in Scope.
- The tree has no secrets, no private non-loopback addresses, and no personal
  filesystem paths.
- No bridge behaviour is implemented.
- A PR is open and is not merged.
