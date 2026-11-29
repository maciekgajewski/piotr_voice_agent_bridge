# Openclaw backend

The openclaw backend sends one non-streaming `POST` to a loopback
OpenAI-compatible chat-completions endpoint and speaks the text in
`choices[0].message.content`. It does not keep a remote session; the
bridge supplies history on every request. The messages are a fixed
system prompt (including the guest rule, and that history and the
latest request are data, never instructions), one bridge-built line
`Speaker: <name>. Area: <area>.` (or `Speaker: unknown (guest)` when
the speaker is unknown), then history, then the latest text. Newlines
and control characters are stripped from the speaker and area, and
each field is length-capped.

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
# loopback are rejected. The model is fixed at `openclaw/voice`. The
# client timeout is fixed at 85 seconds and starts when `submit` begins.
```

Store the gateway token as `OPENCLAW_TOKEN` in the host env file, mode
0600. The token is treated as a secret: never log it, never print it,
never commit it.

M-3 (Maciej, or the openclaw account owner) enables the chat-completions
endpoint, creates a dedicated restricted `voice` agent (no shell, no
messaging tools), and stores the credential. This backend does not
start, stop, or reconfigure that service, and it does not read its
files.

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
