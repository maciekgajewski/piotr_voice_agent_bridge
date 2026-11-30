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

- Codex read-only review (session ``01a22d02-cfd8-79c1-bd62-092bb9624f2a``).
  P1: removed ``After=default.target`` from the user unit so it does
  not form an ordering cycle with ``WantedBy=default.target``.
  P2: the deploy how-to now says the owner must explicitly approve
  the production install and start; a merged PR or a finished M-2
  is not enough. P2: a non-UTF-8 ``config.toml`` or ``*.env`` is a
  ``ConfigError`` (filename only, no file contents) and the CLI
  still exits 2. P3: CLI tests assert exit status 2 directly.

- Second Codex read-only review (session
  ``01a22d05-3bec-78a0-848a-8ba066fde0d5``). P2: install copies the
  example ``config.toml`` only when that file does not already
  exist. P2: the design overview now matches the systemd --user
  runtime. P3: rollback uses ``git -C`` and ``uv -C`` on the
  production checkout. No third Codex round.
