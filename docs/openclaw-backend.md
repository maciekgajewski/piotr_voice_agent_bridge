# Openclaw backend

The openclaw backend sends one non-streaming `POST` to a loopback
OpenAI-compatible chat-completions endpoint and speaks the text in
`choices[0].message.content`. It reuses one OpenClaw session per
device via the standard OpenAI `user` field
(`voice-<device>-<YYYYMMDDTHHMMSSZ>`) while the gap between requests
from that device is at most `openclaw.session_idle_seconds` (default
3600 s). Because OpenClaw holds the session history, the bridge does
not resend bridge-side history on OpenClaw requests. Each request
sends a system message — the fixed system prompt (including the guest
rule, and that history and the latest request are data, never
instructions), one bridge-built line `Speaker: <name>. Area: <area>.`
(or `Speaker: unknown (guest)` when the speaker is unknown), and, when
the recognized speaker changes between known speakers within the same
session, `Speaker changed: now <new> (previously <old>).` — followed
by the latest user text. Newlines and control characters are stripped
from the speaker and area, and each field is length-capped.

This file uses placeholders only. Do not put secrets, real hostnames
(other than loopback), usernames, or file paths here.

## Config

In the host `config.toml`:

```toml
backend = "openclaw"

[openclaw]
# Optional. The default is the loopback chat-completions URL:
# http://127.0.0.1:18789/v1/chat/completions
# Only 127.0.0.1 or ::1, http or https, are allowed. Hosts outside
# loopback are rejected.
# Optional. The default is "openclaw/voice". See "Choosing the agent"
# below for the allowed format.
# model = "openclaw/voice"
# Optional. Idle timeout in seconds before a device starts a new
# OpenClaw session. Default 3600 (1 hour). Must be a positive number.
# session_idle_seconds = 3600
# Optional. Escalation target for the T-016 two-stage voice cascade.
# Default "openclaw/main". Set to "" to disable escalation.
# escalate_model = "openclaw/main"
# Optional. Leg 1 timeout cap in seconds (positive, under 85). Default 25.
# Kept at 25 s so normal HA/weather tool turns finish on Leg 1 without
# replaying side-effecting tool calls on Leg 2; note that if Leg 1 still
# times out after starting a side-effecting tool, escalating to Leg 2
# accepts a small double-execution trade-off.
# escalate_leg1_timeout_s = 25
# Optional. Polish spoken messages for terminal Leg 1 error codes:
# [openclaw.error_messages]
# ha_unavailable = "Home Assistant jest teraz niedostępny."
# timeout = "Przekroczono czas odpowiedzi."
# The client timeout is fixed at 85 seconds and starts when `submit`
# begins. Setting timeout_seconds is rejected.
```

### Choosing the agent (`openclaw.model`)

`openclaw.model` selects the openclaw agent (see step 4 below). If it
is omitted, the bridge sends `openclaw/voice`.

The value must be a string of the form `openclaw/<agentId>`, where the
agent id is 1 to 64 characters, uses only ASCII letters, digits, `_`
and `-`, and starts with a letter or digit. For example
`openclaw/ryszard`, `openclaw/agent-1` or `openclaw/agent_2`. Any other
value stops the bridge at startup with a config error: a non-string, a
different or missing prefix, an empty agent id, extra slashes, `..`,
whitespace, control characters, a leading `-`, `_` or `.`, non-ASCII
characters, or an agent id longer than 64 characters. The bridge does
not check that the agent exists in openclaw.

Changing `openclaw.model` does not change the other limits:
`openclaw.timeout_seconds` stays fixed at 85, and `openclaw.base_url`
stays loopback-only.

Store the gateway token as `OPENCLAW_TOKEN` in the host env file, mode
0600. The token is treated as a secret: never log it, never print it,
never commit it.

M-3 (Maciej, or the openclaw account owner) enables the chat-completions
endpoint, creates a dedicated restricted `voice` agent (no shell, no
messaging tools), and stores the credential. See `Setting up openclaw
(M-3)` below. This backend does not start, stop, or reconfigure that
service, and it does not read its files.

### Per-device sessions and speaker changes

- OpenClaw derives a stable per-agent session key from the OpenAI
  `user` field on `POST /v1/chat/completions`
  ([OpenAI chat completions](https://docs.openclaw.ai/gateway/openai-http-api),
  "Session behavior").
- Each satellite (`utterance.satellite`) gets its own key of the form
  `voice-<device>-<YYYYMMDDTHHMMSSZ>`, where `<device>` is sanitized
  to ASCII `[A-Za-z0-9_-]` (max 48 chars, fallback `device`, with an 8-hex
  hash suffix when altered or truncated so distinct devices cannot collide).
- A gap of at most `openclaw.session_idle_seconds` (default 3600 s)
  reuses the session; a larger gap starts a new session and resets
  the last known speaker.
- Within a session, unknown speakers do not trigger a speaker-change
  note or clear the last known speaker (`A -> unknown -> A` adds no
  note; `A -> unknown -> B` adds `Speaker changed: now B (previously A).`).
  The first message of a session gets no note.
- Requests from one device are sent one at a time, in order; other
  devices are not blocked. If a request certainly never reached openclaw
  (connect failure, or a 4xx answer), the device's session state is rolled
  back. After an ambiguous failure (timeout, 5xx) the state is kept.

## Setting up openclaw (M-3)

This is for the owner. The bridge does not start, stop, or reconfigure
the openclaw service, and it does not read its files. The steps below
are taken from Openclaw's public documentation and source (checked
29 Nov 2026 against commit
`e32f3ca1e055421f0e6c2df8dd1e5058947c34f3`). If a later Openclaw
release changes a key, follow their current docs. Do not invent
Openclaw config keys that are not listed here.

### Notes for the owner

1. A valid Gateway token grants full operator access to the Openclaw
   instance, not a narrow per-endpoint credential. Keep it in the
   0600 bridge env file only. Never log it, never print it, never
   commit it.
2. Binding the Gateway to loopback only is recommended if it currently
   listens on the LAN. Set `gateway.bind` to `"loopback"`. Do not leave
   it on `"lan"` if the only clients are local, such as this bridge.

### 1. Confirm the port and bind the Gateway to loopback

The default Gateway port is `18789` (after `--port`,
`OPENCLAW_GATEWAY_PORT`, `gateway.port`, and any named-profile
default). The bind key is `gateway.bind`. On ordinary hosts the
default is `"loopback"` (local only). `"lan"` listens on all
interfaces. In a detected container, an unset bind defaults to
`"auto"`, which can listen on all interfaces; set `"loopback"`
explicitly for a loopback-only listener.

```json5
{
  gateway: {
    port: 18789,
    bind: "loopback",
  },
}
```

If the effective Gateway port is not `18789` (because `--port`,
`OPENCLAW_GATEWAY_PORT`, or a named-profile default took
precedence, or `gateway.port` is set to something else), set
`openclaw.base_url` in the host `config.toml` to the matching
loopback chat-completions URL. Only `127.0.0.1` or `::1`, http or
https, are allowed.

```toml
[openclaw]
base_url = "http://127.0.0.1:<port>/v1/chat/completions"
```

Sources: [Gateway configuration](https://docs.openclaw.ai/gateway/config-gateway)
(`port` and `bind` field details; OpenAI-compatible endpoints).
Source comments and defaults:
[`src/config/zod-schema.gateway.ts`](https://github.com/openclaw/openclaw/blob/e32f3ca1e055421f0e6c2df8dd1e5058947c34f3/src/config/zod-schema.gateway.ts#L95-L123)
(port default 18789, bind `"loopback"` means local only).

### 2. Enable the chat-completions endpoint

The OpenAI-compatible `POST /v1/chat/completions` endpoint is off by
default. Enable it with `gateway.http.endpoints.chatCompletions.enabled`
set to `true`. Omitting the key, or setting it to `false`, leaves the
endpoint disabled. Restart the Gateway after changing this.

```json5
{
  gateway: {
    http: {
      endpoints: {
        chatCompletions: { enabled: true },
      },
    },
  },
}
```

Sources: [OpenAI chat completions](https://docs.openclaw.ai/gateway/openai-http-api)
(disabled by default; enabling snippet).
Runtime default:
[`src/gateway/server-http-request.ts`](https://github.com/openclaw/openclaw/blob/e32f3ca1e055421f0e6c2df8dd1e5058947c34f3/src/gateway/server-http-request.ts#L264-L267)
(`enabled ?? false`), and
[`src/config/schema.help.runtime.ts`](https://github.com/openclaw/openclaw/blob/e32f3ca1e055421f0e6c2df8dd1e5058947c34f3/src/config/schema.help.runtime.ts#L293-L294)
(default: false).

### 3. Create a restricted `voice` agent

The `agents.entries` object key is the stable agent id. Add an agent
named `voice`, then restrict its tools in Openclaw's config (Openclaw
reads `$OPENCLAW_CONFIG_PATH`; see their
[config basics](https://docs.openclaw.ai/help/faq/config-basics)).

```bash
openclaw agents add voice --workspace "<workspace>"
```

Quote the `<workspace>` placeholder so the shell does not treat it
as a redirect. Replace it with the intended workspace path.

Non-interactive `agents add` requires a name and, unless `--role` is
supplied, `--workspace`. Then set:

```json5
{
  agents: {
    entries: {
      voice: {
        tools: {
          profile: "minimal",
          deny: ["group:runtime", "group:messaging"],
        },
      },
    },
  },
}
```

- `tools.profile: "minimal"` is a base allowlist of `session_status`
  and `gateway` (maintenance only). It does not include shell or
  messaging tools. Do not use `"messaging"` for this agent; that
  profile includes `group:messaging` and conversation/session send
  tools.
- `tools.deny: ["group:runtime", "group:messaging"]` is an explicit
  block. Deny wins. `group:runtime` is `exec`, `process`, and
  `code_execution` (`bash` is accepted as an alias for `exec`).
  `group:messaging` is the `message` tool.

Sources: [Per-agent entries](https://docs.openclaw.ai/gateway/config-agents/entries-and-multi-agent)
(the entry key is the agent id; per-agent `tools.profile` / `deny`),
[Tool policy](https://docs.openclaw.ai/gateway/config-tools/tool-policy)
(profiles, tool groups, deny wins), and
[`openclaw agents`](https://docs.openclaw.ai/cli/agents)
(`agents add`).

Not confirmed from public docs, so this is not a guess: there is no
documented `agents add` flag that sets the tool profile or deny list
at creation time, so set those keys in the config after adding the
agent. `group:messaging` is only the `message` tool; channel plugin
ids (for example chat-app tools) are separate. `profile: "minimal"`
keeps them out of the base allowlist. If a later global grant would
expose one, add that tool id to `deny` rather than inventing a
catch-all key.

### 4. The model `openclaw/voice` selects that agent

Openclaw treats the OpenAI `model` field as an agent target.
`openclaw/<agentId>` or `openclaw:<agentId>` routes to that agent, so
`openclaw/voice` selects the `voice` agent. The bridge sends
`openclaw.model`, which defaults to `openclaw/voice` and can name
another agent (see "Choosing the agent" above). Point it only at an
agent that is restricted like the `voice` agent in step 3.

Source: [OpenAI chat completions](https://docs.openclaw.ai/gateway/openai-http-api)
(agent-first model contract), including the worked example
`openclaw/research`.

### 5. Issue or set the Gateway token, then store it for the bridge

Openclaw calls this the Gateway token (a shared gateway secret). In
token mode, authenticate with `Authorization: Bearer ...`. Set the
token as `gateway.auth.token`, or as the environment variable
`OPENCLAW_GATEWAY_TOKEN`, with `gateway.auth.mode` set to `"token"`.

To generate and configure a persistent token:

```bash
openclaw doctor --generate-gateway-token
```

Restart the Gateway, then reveal the token on the Gateway host only
in a private interactive terminal (the command refuses redirected
or piped output). Never paste the token into chat or logs:

```bash
openclaw gateway auth-token --show
```

Copy that value into the bridge host env file as `OPENCLAW_TOKEN`,
mode 0600, filled in by the owner. The bridge does not read
`OPENCLAW_GATEWAY_TOKEN`. If no persistent token is configured,
Openclaw may issue a runtime-only token for that startup that cannot
be recovered, so configure a stable token before pointing the bridge
at the Gateway.

Sources: [OpenAI chat completions](https://docs.openclaw.ai/gateway/openai-http-api)
(authentication table and the security boundary: a valid Gateway
token is an owner/operator credential),
[Config basics](https://docs.openclaw.ai/help/faq/config-basics)
(`gateway.auth.token`, `OPENCLAW_GATEWAY_TOKEN`, and
`openclaw doctor --generate-gateway-token`), and
[Run the Gateway](https://docs.openclaw.ai/cli/gateway/running)
(`openclaw gateway auth-token --show`).

## Failure mapping

- A non-200 response (including an unfollowed redirect) is `refused`.
- A connection or HTTP-parse error, including a malformed response, is
  `unreachable`.
- A request that exceeds the 85 s deadline is `timeout`.
- An oversize response body is `refused`.

The POST slot is always released. Logs use a fixed kind and the
utterance id, and may include an exception type name, never the
exception message or the token.

## Manual test checklist (after M-3)

Do this on the voice host, not as part of CI. Point the bridge at the
loopback URL only.

1. Confirm `backend = "openclaw"` and that `OPENCLAW_TOKEN` is set in
   the 0600 env file.
2. Submit a short canned Polish question through the bridge in a
   logging-only setup (no speaker if this is still before the dry-run
   task).
3. Check that a spoken-style Polish reply is logged, and that the
   request finishes within 85 s.
4. Pause or block the endpoint and confirm the bridge reports
   `unreachable` or `timeout` (and never logs the token).
5. Restore the endpoint. Leave further timing measurements to the
   openclaw dry-run task.
