# Agent instructions

## Rule 1: SIMPLICITY, NARROW SCOPE, RELIABILITY

> **SIMPLICITY, NARROW SCOPE, RELIABILITY.** The bridge is a small consumer of
> the voice hub and nothing more. Prefer the smallest mechanism that works. Do
> not add features, options or integrations that are not in
> [docs/design.md](docs/design.md). The hub stays unchanged.

This rule overrides everything below.

## Engineering principles

These 11 principles apply to all work in this repository. "Build the lever" is
first; the other ten are the pstack principles.

1. **Build the lever.** For non-trivial work, write the smallest rerunnable
   script, codemod or check that does the job or proves it. Do not do it by
   hand, and do not start a framework. Do the first unit by hand, prove the
   tool on that unit, and commit the tool.
2. **Encode lessons in structure.** When a mistake repeats, add a check or a
   tool that prevents it. Do not just write another instruction.
3. **Attack the premise.** After two failed fixes that share the same premise,
   write that premise down and test it before trying another fix.
4. **Boundary discipline.** Validate at system boundaries. Trust the types
   inside. Keep logic in pure functions behind a thin shell.
5. **Laziness.** Keep one source of truth for each decision, and make the
   smallest diff that solves the problem.
6. **Test behaviour, not implementation.** A test must fail when the behaviour
   breaks, and it must survive a refactor that does not change behaviour.
7. **Subtract before you add.** Remove first. Do not add speculative code,
   validators or features.
8. **Redesign from first principles.** When a new requirement arrives,
   integrate it as if it had always been there, and propagate it everywhere it
   belongs. Do not bolt it on.
9. **Outcome-oriented execution.** Planned, scoped intermediate breakage is
   fine. Verify fully at the end, rather than preserving every intermediate
   state with throwaway compatibility code.
10. **Model the domain.** Use data structures and state machines, not scattered
    conditionals.
11. **Minimise reader load.** Remove pass-through layers. Keep mutable state
    small.

## Sources of truth

- [docs/design.md](docs/design.md) defines scope, architecture, API, config and
  plan. Work outside it needs a design change approved by Maciej first.
- This repository must never modify `piotr_voice_hub` or `piotr_the_ai_server`.

## Task directories

Every task lives in `docs/tasks/T-NNN-slug/` (for example
`docs/tasks/T-001-skeleton/`):

- `plan.md`: goal, scope, out of scope, steps, acceptance criteria. Small and
  focused.
- `log.md`: **append-only** log with dated entries (`## YYYY-MM-DD`). Record
  decisions, findings, review results and status changes. Never rewrite earlier
  entries.
- Any other working files the task needs (measurements, notes, scratch
  scripts).

Task numbers are sequential and never reused. A task split off gets a new
number.

## Workflow

1. One task = one branch (`t-NNN-slug`) + one PR, with tests.
2. Write `plan.md` before code; keep `log.md` updated as you go.
3. Run `make check` locally before pushing.
4. Every PR gets a Codex review in read-only mode
   (`codex exec --sandbox read-only`) on the PR diff. Codex never commits or
   pushes, and never runs with the bypass flag. Fix what it finds.
5. Every PR is then reviewed by a fresh, independent, one-off reviewer agent
   that has not worked on the task. Fix all findings and re-review until clean.
   Record the outcome in `log.md`.
6. Merge only after the review is clean and CI is green. Do not merge without
   that review.
7. Every PR description includes a short **manual test checklist** where the
   task has something Maciej can run. T-001 has no hardware steps.
8. Maciej reviews design and behaviour, not code. Design changes go into
   `docs/design.md` in their own PR, or are clearly called out in the task PR.
9. Production deploys of the bridge, and any change to the running hub, need
   Maciej's own words. An agent's say-so is not approval.

## Checks

Requires [uv](https://docs.astral.sh/uv/). From the repo root:

```sh
make check         # ruff check, ruff format --check, pyright, pytest
make format        # auto-format and apply safe lint fixes
uv run pytest -k x # run a subset of tests
```

CI (`.github/workflows/ci.yml`) runs `make check` on every pull request and on
pushes to `main`.

## Secrets and network

- Secrets (the webhook key and the openclaw credential) live only in
  `~/.config/piotr_voice_agent_bridge/*.env` on the host, mode 0600, filled in
  by Maciej himself. They are never printed, logged or committed.
- The hub and the bridge are never exposed to the internet. The reply endpoint
  binds to `127.0.0.1` only. All other listener binds are loopback-only.
- No firewall changes. Any future change would go through Maciej and the
  sysadmin.
- A leaked key or credential should be rotated, not pasted into chat or logs.

## Hard limits

- Do not modify the voice hub or AI server checkouts, or the hub's running
  containers.
- Do not start, stop or reconfigure openclaw, and do not read its files. It is
  a separate service under a separate account.
- Do not record audio. Never change volume.
- Do not write in Maciej's home directory.
- Do not run `sudo`. If a task needs it, ask Maciej to run the exact command.
- Do not run host-wide Docker cleanup. Do not use `docker compose down` on
  other projects.

## Python

- Python 3.12, `src/` layout, package `piotr_voice_agent_bridge`. Dependencies
  are managed with uv; commit `uv.lock`.
- Add a dependency only when the current task needs it.
- Keep `__init__.py` minimal, preferably empty.
- Imports go at the top of the file; no imports inside functions.

## Error handling

- When in doubt, kill the process; Docker restarts it. Use asserts for
  invariants.
- Catch only exceptions you know how to handle.
- Every await on I/O or another task has a timeout. Every queue is bounded.

## Logging

- Include a stable per-instance prefix when work can interleave, for example
  `Satellite[voice-pe-bedroom]`.
- Never log secrets, tokens, or full env-file contents.
- INFO is user interface: brief, the important events only (connections,
  accepted utterances, backend submits, spoken replies, fallbacks). Abbreviate
  big objects.
- DEBUG covers interactions between components and state changes, with enough
  detail to debug.
