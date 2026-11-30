# T-008 — Production deploy of the bridge (grok_webhook)

## Goal

Ship a production runtime for `piotr_voice_agent_bridge` with
`backend = "grok_webhook"`: a systemd --user unit, a pinned
checkout, and a deploy how-to. `/reply` stays on `127.0.0.1:8752`.
This task's first PR is design plus files in the repo only. It
does not start the service, does not create a real env file, and
does not write a key.

## Constraints

- Do not touch the hub checkout or its containers, openclaw, or
  the firewall. No sudo in this task; any sudo is listed for the
  sysadmin.
- Secrets stay in `$HOME/.config/piotr_voice_agent_bridge/*.env`,
  mode 0600, typed by the owner. Never print, log, or commit them.
- The reply hop already exists and posts to
  `http://127.0.0.1:8752/reply`.
- Public docs and unit files use placeholders (`%h`, `$HOME`), not
  machine-specific usernames, hostnames, or home paths.

## Runtime decision

Use a **systemd --user** unit, not Docker.

`systemctl --user` already works over ssh when a user session is
present, but lingering is off, so the user manager is started for
the session and would not survive reboot until lingering is
enabled. That is one sysadmin sudo step:
`sudo loginctl enable-linger <runtime-user>`.

Docker is available and could use `--network host` with a pinned
image tag and `--restart unless-stopped`, but it is more moving
parts and shares the host network with the hub's existing ports.
systemd --user is the simpler reliable option.

The production process is
`.venv/bin/python -m piotr_voice_agent_bridge` from a dedicated
checkout `%h/src/piotr_voice_agent_bridge-prod`, pinned to a merge
SHA, not a development worktree. The venv is created at install
or rollback with `uv --directory <checkout> sync --frozen --no-dev`
(use `--directory`, not a short `-C` flag; uv 0.13 does not accept `-C`). Config
lives in `%h/.config/piotr_voice_agent_bridge/` (`config.toml` and
`secrets.env`).

## Fail-closed

The unit has `ConditionPathExists` on `config.toml` and
`secrets.env`. The app already raises `ConfigError("missing secret
GROK_WEBHOOK_KEY")` when the key is absent; the CLI catches
`ConfigError`, logs `config error: ...`, and exits 2.
`RestartPreventExitStatus=2` plus `RestartSec=5` and a start
limit of 5 in 60 s avoid a crash loop.

## Out of scope for this PR

- Actually installing the checkout, writing the env file, enabling
  lingering, or starting the unit (later phase, after this PR
  merges and M-2 is done).
- T-007 (openclaw dry run), T-005, T-009.
