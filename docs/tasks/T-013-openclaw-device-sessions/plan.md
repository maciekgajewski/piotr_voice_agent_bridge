# T-013 — OpenClaw per-device session reuse and speaker-change notes

## Goal

Keep one OpenClaw `/v1/chat/completions` session per voice satellite while
requests arrive within an idle timeout (default 1 hour), stop resending
duplicate bridge-side conversation history when OpenClaw holds session
history, and add a sanitized system note whenever the recognized speaker
changes within a session. OpenClaw backend only.

## Design notes

1. **Session mechanism.** OpenClaw documents the standard OpenAI `user`
   request-body field on `POST /v1/chat/completions`
   (`https://docs.openclaw.ai/gateway/openai-http-api`, "Session behavior").
   When `user` is present, the gateway derives a stable agent-scoped session
   key (`agent:<agentId>:openai-user:<user>`). This requires no custom
   headers and avoids reserved internal session-key namespaces.
2. **Per-device key and idle window.**
   - Device identity comes from `utterance.satellite`.
   - Session keys have the form `voice-<device>-<YYYYMMDDTHHMMSSZ>`, where
     `<device>` is `utterance.satellite` sanitized to ASCII
     `[A-Za-z0-9_-]` (runs of other characters replaced with `_`, leading and
     trailing `_`/`-` stripped, capped at 48 chars, fallback `"device"`) and
     `<YYYYMMDDTHHMMSSZ>` is the session start time in UTC derived from a
     `(wall_start, clock_start)` anchor plus monotonic elapsed time so fake
     clocks advance timestamps deterministically. If a new session starts
     within the same formatted second as the previous session on that device,
     a numeric suffix (`-2`, `-3`, ...) guarantees a distinct key.
   - Reused when `now - last_request_at <= session_idle_seconds`; rotated
     when `now - last_request_at > session_idle_seconds`.
   - State is an in-memory per-device dict bounded at 128 devices (evicting
     expired entries first, then least recently used).
3. **Configuration.** Optional `openclaw.session_idle_seconds` in
   `config.toml` (default `3600.0`). Strictly validated as a finite positive
   number (rejecting booleans, non-numbers, `<= 0`, `NaN`, and `Inf` without
   echoing the rejected value).
4. **History.** Because OpenClaw retains session history under the `user`
   key, `openclaw_backend` sends only `[system, user]` and does not resend
   `utterance.history` (preventing duplicated turns). Core history for other
   backends (`grok_webhook`, `fake`) is untouched.
5. **Speaker-change note.**
   - Within a session, track `last_known_speaker` (the sanitized speaker
     name, or `None` when unknown).
   - Keep `Speaker: <speaker>. Area: <area>.` on every request.
   - On the first message of a session, emit no speaker-change note.
   - When the current speaker is unknown (`None` or empty after
     sanitization), emit no note and leave `last_known_speaker` unchanged.
   - When the current speaker is known and differs from a non-`None`
     `last_known_speaker`, append a sanitized system line:
     `Speaker changed: now <current> (previously <previous>).`
   - Update `last_known_speaker` to the current known speaker. A new session
     resets `last_known_speaker`.

## Scope

- `src/piotr_voice_agent_bridge/config.py`
- `src/piotr_voice_agent_bridge/backend.py`
- `src/piotr_voice_agent_bridge/openclaw_backend.py`
- `tests/test_config.py`, `tests/test_openclaw_backend.py`,
  `tests/contract_suite.py` (docstring)
- `docs/openclaw-backend.md`, `deploy/config.toml.example`, `docs/design.md`

## Out of scope

- Any changes to `core.py`, `grok_webhook.py`, `hub_client.py`, or other
  backends.
- Production deployment, host config changes, systemd, or OpenClaw config.
- Persisting session state across bridge restarts.

## Acceptance criteria

- Fake-clock tests cover reuse at 59 min (and exact 60 min boundary), new
  session at 61 min, independent devices, every speaker transition
  (first message, same, A->B, A->unknown, A->unknown->A, A->unknown->B,
  unknown->A, reset on new session), history not resent, and config
  validation.
- `make check` passes (ruff check, ruff format, pyright, pytest).
- Independent read-only Codex review completed and P1/in-scope P2 fixed.
