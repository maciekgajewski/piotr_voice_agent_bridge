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

- `PATH=$HOME/.local/bin:$PATH make check` is green on piotr (CPython 3.12.15):
  ruff check, ruff format --check, pyright (0 errors), pytest (1 passed).
- GitHub repository creation is blocked: the cursor-github tools have no
  `create_repository` (or create-file / add-deploy-key) endpoint. The local
  tree is ready on branch `t-001-skeleton`, waiting for an empty public repo
  to push to.
