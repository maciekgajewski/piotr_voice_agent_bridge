# Voice hub ↔ agent connector: design (rev. 2)

**Status:** approved by Maciej on 29 Nov 2026 15:06 (Europe/Warsaw).

This is a public-safe copy of the approved design. Private LAN addresses,
personal filesystem paths and other host-only details from the working notes
are omitted. The behaviour, decisions and task plan are unchanged.

**Rule:** SIMPLICITY, NARROW SCOPE, RELIABILITY. The hub stays unchanged. The
connector is a separate consumer.

## 1. What it does

You say "Ryszardzie, …" to a Voice PE. The hub sends the text (never the audio)
to a bridge, and the bridge passes it to an AI agent. The agent's answer is
spoken on the same box. You can answer back within the hub's 8 s follow-up
window without saying the wake phrase.

## 2. Requirement: pluggable backend (firm)

The bridge talks to agents only through one small **Backend** interface:

- `submit(utterance)`. The utterance holds `utterance_id`, `text`, `speaker`
  (or `null`), `area`, `satellite`, `follow_up` and `history`. The call returns
  quickly.
- **Async reply path:** the backend delivers `reply(utterance_id, text)` to the
  bridge core whenever the answer is ready, from a callback, an HTTP call or
  anything else.
- **Async failure path:** failures found after `submit` returns (refused,
  unreachable, or timeout) are delivered as `on_failure(utterance_id, kind)`
  so the core can speak the immediate Polish fallback in §3.6. Conditions
  known at submit time, such as a full queue, are raised from `submit`.
- Callbacks may arrive from other threads. The core marshals them onto its
  own thread or loop (for example `call_soon_threadsafe`). If that handoff
  is full, the core drops the event and logs it; it must not block, and the
  backend does not retry. `close()` stops accepting work and abandons
  pending replies and failures. A callback already handed to the core may
  still run; the core ignores callbacks after it has closed the backend.
- The backend is **chosen in config**, for example `backend: grok_webhook` or
  `backend: openclaw`, each with its own settings section.
- **The hub and the rest of the bridge stay backend-agnostic.** The core owns
  everything else, so every backend gets the same behaviour: dedupe, `release`,
  history, fallback timers, busy retry and speaking.
- **Backend 1:** a Grok Bot webhook routine (§4).
- **Backend 2:** the local openclaw on the same host (§5).
- One backend runs at a time. Switching means changing the config and
  restarting the bridge.

## 3. Bridge core

New repo **`piotr_voice_agent_bridge`**.

- The name is backend-agnostic. It is preferred over
  `piotr_voice_grok_bridge`, which would be wrong as soon as openclaw lands.
- Public, MIT licence. One small Python package, run as a systemd --user
  unit that starts at boot once lingering is enabled (see `docs/deploy.md`).

What the core does:

1. Connects to the hub API (`ws://127.0.0.1:8750/ws`) as a normal consumer, and
   reconnects with backoff.
2. On `transcript_final`, sends `release` at once, so the hub does not play its
   30 s timeout cue. The accepted cue is the acknowledgement. Then it calls
   `backend.submit()` with the utterance defined in §2.
3. **Dedupe:** when several satellites hear the same request, only the first is
   submitted within a short configurable window (default 3 s). The comparison
   is normalised (casefold, strip punctuation, collapse whitespace). Duplicates
   are still released. A later identical question after the window is submitted.
4. **History:** keeps the last 6 turns per satellite (6 question-and-answer
   pairs, 12 messages), in memory only. They expire 5 minutes after the last
   turn and are passed in each utterance, so every backend can run fresh and
   still get the context.
5. **Busy filler:** while a backend request is pending, plays a short
   Polish filler (e.g. "Chwileczkę.", "Już się robi.", "Momencik.") with
   `listen_after: false` every `bridge.filler_interval_s` seconds (default
   5 s; `0` disables). Each filler waits for the hub's `playback_finished`
   event (bounded timeout) so a reply or fallback never overlaps an
   in-flight filler.
6. **On a reply,** stops the filler timer, waits for any in-flight filler
   to finish, and sends `speak` with `listen_after: true`. If the hub says
   `busy`, it retries every 1 s for up to 20 s, then drops the reply and logs
   it.
7. **Fallback, spoken in Polish:**
   - backend refuses, is unreachable, or times out (`on_failure`):
     "Nie mogę teraz połączyć się z asystentem."
   - no reply and no failure within **90 s:**
     "Przepraszam, nie dostałem odpowiedzi."
   - a reply that arrives after the fallback is logged and dropped.
8. **Guards:** at most 30 submits an hour, a timeout on every wait, bounded
   queues, logs to stdout, and no state on disk besides config. Secrets live in
   a 0600 env file and are never logged.

## 4. Backend 1: Grok Bot webhook routine

1. `submit` POSTs the utterance as JSON to the routine's webhook URL (HTTPS
   out, `Authorization: Bearer <key>`). A 200 response only means a run
   started.
2. The run is fresh: its saved prompt plus the payload. It answers in 1–3
   spoken Polish sentences.
3. The run replies over ssh to the voice host (`ssh -i <key-path>
   <piotr-host>`) and sends `{utterance_id, text}` on standard input. The
   private key stays at `<key-path>` on the machine where the routine
   runs; the voice host holds only the public key. A forced command on a
   dedicated low-privilege account POSTs that body to
   `http://127.0.0.1:8752/reply`. The exact invocation, `authorized_keys`
   line, Auto-review rule, and who installs each part (M-1, M-1b, M-1c,
   M-2) are in `docs/grok-webhook-routine.md`. The bridge serves `/reply`
   on `127.0.0.1` only.
4. The bot is a new dedicated **"Ryszard"** bot with no connectors.

**Verified** in the Grok Bot docs (19 Nov 2026): the Bearer key, 200 = run
started, at most 200 runs/hour per routine and 300/hour across all routines.

## 5. Backend 2: local openclaw

openclaw already runs on the same host as a separate service under a separate
account. This project must not start, stop or reconfigure it, and must not
read its files.

Public docs (docs.openclaw.ai, read 29 Nov 2026):

- The gateway serves WebSocket and HTTP on one port.
- **`POST /v1/chat/completions`** is OpenAI-compatible.
  - It is **disabled by default** and turned on with
    `gateway.http.endpoints.chatCompletions.enabled`.
  - It runs a normal agent turn. `model: "openclaw/<agentId>"` picks the
    agent, and the reply text comes back in the HTTP response.
  - Auth is `Authorization: Bearer <gateway token>`. The docs warn that this
    token is **full operator access**, and that the endpoint must stay on
    loopback, the tailnet or a private network.
  - It is stateless per request by default; an OpenAI `user` value gives a
    sticky session.
- **`POST /hooks/agent`** (webhooks) uses a narrower, dedicated hook token. It
  returns only a run id and status, **never the reply text**, so it can't feed
  a speaker.

### Design

1. `submit` makes one non-streaming chat-completions POST with
   `model: "openclaw/voice"` and the messages: a short system prompt, then the
   history, then the latest text. `openclaw.model` in `config.toml` can
   select another agent as `openclaw/<agentId>`; it defaults to
   `"openclaw/voice"`. The default URL is
   `http://127.0.0.1:18789/v1/chat/completions`. `openclaw.base_url` may be set
   to another loopback `http` or `https` URL whose host is `127.0.0.1` or
   `::1` (port and path may differ), so tests can inject a transport. Hosts
   outside loopback are rejected.
2. The client timeout is fixed at 85 s and starts when `submit` begins, so
   time spent connecting counts toward the deadline. On 200,
   `choices[0].message.content` goes to `reply()`.
3. It reuses one OpenClaw session per device via the OpenAI `user` field
   (`voice-<device>-<YYYYMMDDTHHMMSSZ>`) while requests arrive within
   `openclaw.session_idle_seconds` (default 3600 s), and stops resending
   bridge-side history so turns are not duplicated. Within a session, a
   sanitized `Speaker changed: now <new> (previously <old>).` system line is
   added when the recognized speaker changes between known speakers.
4. It uses loopback only. No new port, no firewall change.

### Assumed or unknown

- whether the chat-completions endpoint is enabled now (probably not, since
  it's off by default);
- the gateway's auth mode;
- the agent ids, and which model the agents use. If the agent uses a cloud
  model, text still leaves the host, which is a privacy point for Maciej;
- the latency, which depends on the model: an estimate of 5–20 s, versus
  20–60 s for Grok;
- the version.

### Needs Maciej or the openclaw account owner

- enable the endpoint;
- create a dedicated, restricted `voice` agent (no shell, no messaging tools);
- store a gateway credential in the bridge's env file.

Because that credential is full operator access, a narrower option is worth
checking at T-005: trusted-proxy auth with reduced scopes.

## 6. Latency and cost

**Grok backend:**

| Step | Time | Basis |
|---|---|---|
| End of speech → `transcript_final` | 2–3 s | hub design |
| Bridge → webhook 200 | <0.5 s | measured outbound HTTPS |
| Run start | 10–40 s | assumption |
| Model thinks and calls one Shell command | 5–20 s | assumption |
| ssh + forced curl to `/reply` | about 1.2 s | measured |
| Piper + playback start | about 1 s | hub design |
| **Total** | **20–60 s, typically about 30 s** | |

**Grok cost:** about 0.01–0.03 % of the weekly limit per utterance, so 20 a day
is about 1.5–4 % a week. This is estimated from the size of existing small
routine runs.

**Openclaw backend:** no Grok usage. Its cost is whatever openclaw's own model
provider charges. Latency: an estimate of 5–20 s end to end.

## 7. Privacy and security

- **Grok:** the utterance fields in §2 — transcript, speaker name, room and
  recent history — go to the Grok Bot cloud and stay in the bot's chat. Audio
  never leaves the host.
- **Openclaw:** the text stays on the host only if its agent uses a local
  model; otherwise it goes to that agent's provider.
- **No inbound exposure:**
  - the bridge only makes outbound calls, plus loopback-only replies;
  - the reply endpoint is `127.0.0.1`;
  - the hub stays private and is never exposed to the internet;
  - **no firewall changes**, and any future one goes through Maciej and the
    sysadmin.
- **Secrets:** the webhook key and the openclaw credential live only in
  `~/.config/piotr_voice_agent_bridge/*.env` (0600) on the host. They are never
  in git, logs or chat. A leaked key or credential should be rotated.
- **Shell weak spot (Grok, accepted):** the webhook run reaches the host
  over ssh as a dedicated low-privilege account, not a developer or
  administrator login. The private key stays on the machine where the
  routine runs; the voice host holds only the public key. Two guards
  reduce the risk:
  - a separate ssh key with a forced command, so it can only POST the
    stdin body to loopback `/reply`;
  - an Auto-review rule on the Ryszard bot that allows only that ssh
    invocation (see `docs/grok-webhook-routine.md`).

  The routine runs on the shared box, where an existing developer ssh
  login to the voice host already exists, so the Auto-review rule is the
  real barrier. These are guards, not a hard wall.

## 8. Decisions (resolved 29 Nov 2026; Maciej can change any of them)

1. Privacy: text fields only (no audio): transcript, speaker name, room,
   recent history. The field list is the utterance in §2 (see also §7).
2. Webhook plus bridge, behind the pluggable backend. Slack is dropped.
3. A new dedicated "Ryszard" bot with no connectors.
4. Answer every wake-phrase request. Unknown speakers are treated as guests,
   with nothing personal shared.
5. ~~Silence after the accepted cue, not "Chwileczkę".~~ Updated 21 Dec
   2026: play periodic Polish busy fillers every ~5 s while any backend
   request is pending (`bridge.filler_interval_s`, default 5 s; `0`
   disables), with `listen_after: false` and no overlap with the reply.
6. A 90 s fallback timeout.
7. A public repo under the MIT licence.
8. Accept the shell weak spot with the forced-command key and the Auto-review
   guard.
9. Stop if the Grok dry-run median is over 45 s.
10. A fresh run each time, with history kept by the bridge (accepted 15:06).
11. Backend 2 is the local openclaw (15:06).

## 9. Plan

Each task is one `T-NNN-slug/` directory with `plan.md` and `log.md`, one
branch, one PR, and a read-only Codex review. **M-1** and **M-2** are done
by Maciej; **M-1b** is done by Piotr Sysadmin; **M-1c** is done by the
project manager bot.

**Phase 0: build and measure (no speaking, no production change)**

- **T-001** Repo skeleton: `AGENTS.md` with the project rule and engineering
  principles, `make check`, CI.
- **T-002** The Backend interface, the config selection and a `FakeBackend`.
  Contract tests: submit, async reply, late reply, a refusing backend.
- **T-003** The bridge core against a fake hub and the FakeBackend: release,
  dedupe, history expiry, fallback timers, busy retry, the rate cap, and a
  test that secrets are never logged.
- **T-004** The Grok webhook backend and its `/reply` endpoint on
  `127.0.0.1`, tested with a fake HTTP server.
- **M-1** Maciej creates the "Ryszard" bot, its webhook routine from the
  drafted prompt, and the Auto-review rule.
- **M-1b** Piotr Sysadmin creates the dedicated low-privilege reply
  account (a real `/bin/sh` shell, no docker or sudo groups) and
  installs the forced-command `authorized_keys` line with the public
  key from M-1c.
- **M-1c** The project manager bot generates the ed25519 key pair on
  the box where the Ryszard bot runs, stores the private key at
  `<key-path>` (mode 0600), pins the voice host's host key in
  `known_hosts`, and hands the public key to the sysadmin.
- **M-2** Maciej stores `GROK_WEBHOOK_KEY` in the env file on the host
  (mode 0600) and sets the webhook URL in config.
- **T-005** **Grok dry-run gate:**
  - 10 canned Polish questions go to the webhook, and the replies are only
    logged;
  - report the median and worst latency and the usage per run;
  - **go/no-go for Maciej (stop if the median is over 45 s).**
- **T-006** The openclaw adapter (chat completions). Tests use a fake openclaw
  HTTP server and the FakeBackend contract suite. **No requests to the real
  openclaw.**
- **M-3** Maciej, or the openclaw account owner, enables the openclaw
  endpoint, creates the restricted `voice` agent, and stores the credential.
- **T-007** Openclaw dry run: the same 10 questions, replies only logged, and
  a latency report.

**Phase 1: live (each step needs Maciej's go)**

- **T-008** Deploy the bridge next to the hub as a systemd --user unit (not a Compose project; see `docs/deploy.md`). Needs Maciej's go.
- **T-009** Hardware acceptance (below), run once per backend.
- **T-010** Docs: setup, switching backends, key rotation, troubleshooting.

**Hardware acceptance (T-009)**

1. "Ryszardzie, ile jest dwa plus dwa?" → spoken answer, within the latency
   agreed at the dry run.
2. In the follow-up window, "a razy trzy?" (no wake phrase) → "dwanaście".
3. Backend unavailable (routine paused, or openclaw stopped by Maciej) →
   "Nie mogę teraz połączyć się…" within 5 s.
4. A backend that never replies → fallback at about 90 s, and the late answer
   is not spoken.
5. Two boxes hear one request → one submit and one answer.
6. 30 min of TV with no wake phrase → zero submits.
7. `ss -ltn` shows nothing new except `127.0.0.1:8752`, and the hub's
   `/healthz` is unchanged.
8. Switching `backend:` in config and restarting the bridge changes who
   answers, with no other change.

**Still to confirm:** Grok run start time and cost (T-005), `listen_after` on
an announcement (hardware), and the openclaw unknowns (§5).
