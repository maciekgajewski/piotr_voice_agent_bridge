# T-008 log

- Phase 1 (design and PR only). Investigated how to run the
  bridge without sudo. A systemd --user manager is reachable over
  ssh (`systemctl --user is-system-running` reports running when
  a session exists), but lingering is off, so the user manager is
  created for the login and would not survive reboot. Docker is
  installed and the account is in the `docker` group; it was not
  chosen. Decision: systemd --user unit, with lingering listed as
  the only sysadmin sudo step. No service was started, no env
  file was created, and no key was written.

- Fail-closed: `load_config` already raises
  `ConfigError("missing secret GROK_WEBHOOK_KEY")`. The CLI now
  logs that as `config error: ...` and exits 2, which the unit
  treats as a non-restarting failure. Missing `config.toml` or
  `secrets.env` is also a systemd start-condition failure.

- A `POST /reply` with an unknown `utterance_id` returns HTTP 200
  and an empty JSON body. The core logs `dropping late or unknown
  event for <id>` and does not speak. That is the expected smoke
  result; the handler was not changed.

- This is not a Compose deploy. The design bullet for T-008 is
  updated to say systemd --user; see `docs/deploy.md`.
