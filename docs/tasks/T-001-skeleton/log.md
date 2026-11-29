# T-001 log

## 2026-11-29

- Maciej approved creating the public repo and starting the skeleton (15:40
  Europe/Warsaw).
- Python version matched to `piotr_voice_hub`: `requires-python = ">=3.12,<3.13"`,
  with the same ruff / pyright / pytest tools and the same CI action pins
  (checkout v7.0.1, setup-uv v10.3.0, uv 0.13.1, ubuntu-24.04).
- `docs/design.md` is a public-safe copy of the approved rev. 2 design.
  Private LAN addresses and personal filesystem paths from the working notes
  are omitted; behaviour, decisions and the task plan are unchanged.

- `PATH=$HOME/.local/bin:$PATH make check` is green on the development host (CPython 3.12.15):
  ruff check, ruff format --check, pyright (0 errors), pytest (1 passed).
- GitHub repository creation is blocked: the cursor-github tools have no
  `create_repository` (or create-file / add-deploy-key) endpoint. The local
  tree is ready on branch `t-001-skeleton`, waiting for an empty public repo
  to push to.

- Codex read-only review (`codex exec --sandbox read-only review --base main`)
  of the local branch, because the GitHub PR does not exist yet:
  - P3: moved the smoke-test import to module scope to match AGENTS.md.
  - P2: §8 decision 1 says only transcript text goes to the Grok cloud, while
    §4 and §7 say the full utterance (including speaker, room and history)
    is sent. This wording is already in the approved design. Left unchanged
    in T-001; confirm the field list with Maciej before T-004.

- The public repo now exists (empty, default branch `main`). Push uses a
  repo-specific write deploy key on the host. The hub repo's SSH config is
  unchanged.
- Codex P2 settled by the manager: §8 decision 1 now reads "text fields only
  (no audio): transcript, speaker name, room, recent history" and points at
  the utterance field list in §2 (see also §7). "Text only" means no audio
  ever leaves the host; the payload remains `utterance_id`, `satellite`,
  `area`, `text`, `speaker`, `follow_up` and `history`.

- Redacted the push-access note, which had named the host SSH setup and the
  deploy key path. Also replaced the development-host name and home checkout
  paths elsewhere in this PR.
- PR #1 review (CHANGES REQUESTED): fixed the two privacy blockers and the
  listed nits (loopback replies, M-3 wording, T-006/T-009 scope, openclaw
  latency 5–20 s in §5 and §6, and that Codex never runs with the bypass
  flag).
