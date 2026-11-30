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

- Manager review of PR #7 at ``b6e76d0``: CHANGES REQUESTED.
  ``uv -C`` is not accepted by uv 0.13.1 on the voice host; install
  and rollback now use ``uv --directory``. A repo-wide search found
  no remaining ``uv -C`` invocations.

  Unit hardening was tested with a throwaway user unit named
  ``t008-hardening-test`` (``systemd-run --user``, ``/bin/true`` and
  a system ``python3`` import only; not the bridge, and not binding
  8752). The unit was stopped and reset afterwards.

  Results: ``NoNewPrivileges=yes``, ``UMask=0077`` (umask inside the
  unit was ``0077``), and ``RestrictAddressFamilies=AF_UNIX AF_INET``
  started successfully and are in the unit. ``PrivateTmp=yes`` did
  not isolate ``/tmp`` (a host file stayed visible, and a file the
  unit wrote appeared on the host), so it was not added.
  ``ProtectSystem=yes`` and ``ProtectSystem=strict`` also started,
  but they did not remount ``/usr`` read-only (no ``/usr`` entry in
  ``mountinfo``, and a write to ``/usr`` failed with the same
  permission error as without the setting, because the user is not
  root). They were not added.

  ``systemd-analyze --user verify`` on the final unit reported that
  the venv interpreter path is not executable, which is expected
  in this phase because the production checkout has not been
  installed. There were no unknown-directive errors.

  ``ExecStart`` now uses ``.venv/bin/python -m piotr_voice_agent_bridge``
  so start does not run ``uv sync`` or ``uv run``.

  ``OSError`` while reading the config directory or its files, and
  ``OverflowError`` or ``ValueError`` from ``tomllib.loads`` (CPython
  3.12 raises ``ValueError`` for a TOML integer of more than 4300
  digits), are mapped to ``ConfigError`` and exit 2. Tests cover an
  unreadable directory, a huge integer, and a monkeypatched
  ``OverflowError``. Mutation checks: removing the ``OSError``
  handler around the config file stat makes the unreadable-directory
  test fail; removing ``OverflowError`` from the ``tomllib.loads``
  handler makes the overflow test fail.

  Docs: create ``secrets.env`` under ``umask 077`` before the key is
  typed; stop the service before switching the checkout on rollback;
  added the Risk note (deploy user / docker group, no usernames);
  acceptance step is the owner's real end-to-end utterance.

- Pre-merge follow-up on the approved head: loopback URLs in
  ``docs/deploy.md`` and ``deploy/config.toml.example`` now tell
  the owner to use ``127.0.0.1`` for the hub WebSocket and for
  ``openclaw.base_url``, not ``localhost`` or ``::1``. The unit's
  ``RestrictAddressFamilies=AF_UNIX AF_INET`` blocks IPv6, and
  ``localhost`` may resolve to ``::1``. The example sets
  ``hub.websocket_url`` explicitly. ``/reply`` remains a fixed
  bind of ``127.0.0.1:8752`` (not a config key).

- Added ``test_config_directory_stat_oserror_is_config_error``,
  which monkeypatches ``Path.stat`` on the config directory so the
  folder-stat ``OSError`` handler is actually reached. Mutation:
  removing that handler makes this test fail with ``OSError``;
  production code was restored.
