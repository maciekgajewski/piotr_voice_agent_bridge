# Deploying the bridge

This is the production runtime for `backend = "grok_webhook"`.
The `/reply` endpoint binds `127.0.0.1:8752` only. Nothing is
exposed to the LAN or the internet.

Loopback URLs in the config (the hub WebSocket and, if used,
`openclaw.base_url`) must use `127.0.0.1`, not `localhost` or
`::1`. The unit sets `RestrictAddressFamilies=AF_UNIX AF_INET`,
which blocks IPv6, and `localhost` may resolve to `::1`.

The bridge does not modify the voice hub, does not change the
firewall, and does not start or reconfigure openclaw.

This file uses placeholders only (`%h`, `$HOME`). Do not put
secrets, real hostnames, usernames, or machine-specific home
paths here. The official secrets location is
`$HOME/.config/piotr_voice_agent_bridge/*.env` (mode 0600),
filled in by the owner.

## Runtime

The service runs as a **systemd --user** unit under the account
that owns the production checkout and the config directory. That
is the simplest reliable option that survives reboot once lingering
is enabled (see Sysadmin steps). A Docker host-network container
was considered and rejected: it is more moving parts, needs an
image tag other than `:latest`, and would share the host network
with the hub's existing ports.

| Item | Path |
|---|---|
| Production checkout (pinned to a merge SHA) | `%h/src/piotr_voice_agent_bridge-prod` |
| Config directory (mode 0700) | `%h/.config/piotr_voice_agent_bridge` |
| Config | `%h/.config/piotr_voice_agent_bridge/config.toml` |
| Secrets env (mode 0600) | `%h/.config/piotr_voice_agent_bridge/secrets.env` |
| Unit file (installed) | `%h/.config/systemd/user/piotr-voice-agent-bridge.service` |
| Unit file (in the repo) | `deploy/piotr-voice-agent-bridge.service` |

The app is started with the project venv interpreter,
`%h/src/piotr_voice_agent_bridge-prod/.venv/bin/python -m piotr_voice_agent_bridge`.
That venv is created at install or rollback with
`uv --directory ... sync --frozen --no-dev`. The unit does not run
`uv sync` or `uv run` at start, so boot does not need network.
Do not use the system `python3`.

The unit does not load the env file itself. The app reads `*.env`
from the config directory.

## Risk

The webhook key in the 0600 env file is readable by every process
running as the deploy user, and by processes in the docker group
on this host. If the key may have leaked, rotate it. If the
webhook platform allows a usage cap on the routine, set one.
Moving the service to a dedicated user should wait until docker
is removed from the agents on this host. Running as the deploy
user is accepted for now.

## Fail-closed start

- If `config.toml` or `secrets.env` is missing, systemd skips the
  start (`ConditionPathExists`) and does not restart-loop. The
  status shows that a start condition failed.
- If the files exist but a required secret or setting is missing
  or invalid (including an unreadable config directory, a
  non-UTF-8 file, or a huge TOML number), the app logs
  `config error: ...` (for example
  `config error: missing secret GROK_WEBHOOK_KEY`) and exits 2.
  `RestartPreventExitStatus=2` stops a crash-loop. Other crashes
  still restart, with `RestartSec=5` and a start limit of 5 tries
  in 60 seconds.

## Sysadmin steps (need sudo)

These are the only sudo steps. They are listed so they can be
routed to the sysadmin. Do not run them without that approval.

1. Enable lingering so the user systemd instance starts at boot
   and stays up without a login:

   ```sh
   sudo loginctl enable-linger <runtime-user>
   ```

   Confirm with `loginctl show-user <runtime-user> -p Linger`
   (`Linger=yes`). Until this is set, `systemctl --user` may work
   over an interactive ssh session but the user manager goes away
   when the last session ends, and it will not start at reboot.

No firewall changes. No changes to the hub or to openclaw.

## Install (no start until the key is present)

Do not install or start the production service just because this
PR has merged, or just because M-2 is done. The owner (Maciej)
must explicitly approve that production deployment first. An
agent's say-so is not approval.

After that approval, do this on the voice host, as the runtime
user. Pin the production checkout to the approved merge SHA; do
not use a development worktree.

```sh
# Production checkout, pinned to the merge SHA (replace <sha>):
git clone <repo-url> "$HOME/src/piotr_voice_agent_bridge-prod"
git -C "$HOME/src/piotr_voice_agent_bridge-prod" checkout --detach <sha>

export PATH="$HOME/.local/bin:$PATH"
uv --directory "$HOME/src/piotr_voice_agent_bridge-prod" sync --frozen --no-dev

umask 077
mkdir -p "$HOME/.config/piotr_voice_agent_bridge"
chmod 700 "$HOME/.config/piotr_voice_agent_bridge"
if [ ! -e "$HOME/.config/piotr_voice_agent_bridge/config.toml" ]; then
  cp "$HOME/src/piotr_voice_agent_bridge-prod/deploy/config.toml.example" \
    "$HOME/.config/piotr_voice_agent_bridge/config.toml"
fi
# Leave secrets.env to the owner (M-2). Do not create it with a key.
# Do not overwrite an existing config.toml (it may already have the
# owner's webhook URL).

mkdir -p "$HOME/.config/systemd/user"
cp "$HOME/src/piotr_voice_agent_bridge-prod/deploy/piotr-voice-agent-bridge.service" \
  "$HOME/.config/systemd/user/piotr-voice-agent-bridge.service"
systemctl --user daemon-reload
```

Do not `enable --now` until M-2 is done. If you enable before the
env file exists, systemd will leave the unit in a "condition failed"
state until the file is present and the service is started.

## M-2 (the owner)

1. Edit `$HOME/.config/piotr_voice_agent_bridge/config.toml`
   (or copy `deploy/config.toml.example` if the file is not there
   yet). Set `backend = "grok_webhook"` and set
   `grok_webhook.webhook_url` to the HTTPS webhook URL (the owner
   provides this URL). Set `hub.websocket_url` to
   `ws://127.0.0.1:8750/ws`. Use `127.0.0.1` only, not
   `localhost` or `::1` (see the IPv6 note above). The same rule
   applies to `openclaw.base_url` if that backend is used later.
2. Create the env file first, empty, with mode 0600, before
   typing the key:

   ```sh
   (umask 077; : > "$HOME/.config/piotr_voice_agent_bridge/secrets.env")
   ```

3. Then type only the following into that file yourself:

   ```sh
   GROK_WEBHOOK_KEY=<the-key>
   ```

   Do not ask an agent to paste it. Never print it, log it, or
   commit it. Confirm the file is mode 0600 and the config
   directory is mode 0700 and owned by the deploy user.
4. Start the service:

   ```sh
   systemctl --user enable --now piotr-voice-agent-bridge.service
   ```

## Start, status, logs

```sh
systemctl --user start piotr-voice-agent-bridge.service
systemctl --user status piotr-voice-agent-bridge.service --no-pager
journalctl --user -u piotr-voice-agent-bridge.service -e --no-pager
```

A healthy start logs the usual info lines and binds `/reply` on
`127.0.0.1:8752`. Confirm with `ss -ltn`; the new listener must be
`127.0.0.1:8752` only. Do not print config or env contents.

If the key is missing, expect either a start-condition failure
(no `secrets.env`) or a single `config error: missing secret
GROK_WEBHOOK_KEY` line and exit 2 (file present but the key is
not). The unit must not flap.

## Rollback and stop

```sh
systemctl --user stop piotr-voice-agent-bridge.service
# To prevent a start at boot:
systemctl --user disable piotr-voice-agent-bridge.service
```

To roll back the code, stop the service first, then switch the
checkout:

```sh
systemctl --user stop piotr-voice-agent-bridge.service
git -C "$HOME/src/piotr_voice_agent_bridge-prod" fetch
git -C "$HOME/src/piotr_voice_agent_bridge-prod" checkout --detach <sha>
uv --directory "$HOME/src/piotr_voice_agent_bridge-prod" sync --frozen --no-dev
systemctl --user start piotr-voice-agent-bridge.service
```

To roll back the unit file, copy the previous `deploy/piotr-voice-agent-bridge.service`
into `%h/.config/systemd/user/`, then `daemon-reload` and restart.

Stopping the bridge does not stop the hub or openclaw.

## Manual checks (after a start)

1. Without `secrets.env` (or without `GROK_WEBHOOK_KEY`): start
   fails closed as above, with no restart loop.
2. With the key present: the unit is `active`.
3. `ss -ltn` shows `127.0.0.1:8752` and does not add any new
   non-loopback listener.
4. A smoke `POST /reply` with a fake `utterance_id` is ignored
   cleanly: the endpoint returns HTTP 200 with an empty JSON
   body, the core logs `dropping late or unknown event for ...`,
   nothing is spoken, and the process stays up. (A 200 is
   expected; the handler accepts a well-formed body and the core
   drops an id that is not pending.)
5. Acceptance: the owner says the real end-to-end utterance
   ("Ryszardzie, ile jest dwa plus dwa?") and hears a spoken
   answer. This is the production acceptance step; the fake
   `/reply` smoke test above only checks that the hop and the
   endpoint stay up.
