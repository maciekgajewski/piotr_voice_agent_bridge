# T-016: Voice escalation cascade and local time injection (design)

**Status:** Design approved by Maciej (2026-12-22) and implemented.

## Context

Observed on 2026-12-22 against the live bridge (`openclaw/voice` on `gpt-5.6-luna`,
low thinking, denying `group:runtime`, `group:fs`, `group:github`, `browser`,
`group:automation`, `gateway`, `sessions_spawn`):

- At 07:55 CET, `voice` answered *"która godzina"* with *"nie mam dostępu do zegara"*.
- In a test battery, `voice` refused *"Co mam jutro w kalendarzu?"* twice, while
  `main` (`gpt-6-sol`) answered correctly (likely via `exec` calling a calendar CLI
  or script; the `gog` skill is disabled and Calendar is not otherwise reachable).
- `voice` handled time, weather, Home Assistant lights, and a plain fact ~2x faster
  than `main`.
- `main` once answered the time in UTC instead of local time.

Direction from Maciej: keep `voice` fast with tools, route simple requests to the
fast agent (`luna`) and complex ones to the full agent (`sol` / `astra`), ask for
structured output with actionable error codes, escalate unconditionally (security is
not a concern), and evaluate giving `voice` back `exec`/`fs` tools strictly on
latency.

## What OpenClaw supports natively (docs vs. live verification)

| Capability | Status in public OpenClaw docs | Still to verify live |
|---|---|---|
| Model fallback / failover (`agents.defaults.model.fallbacks`, `agents.entries.<id>.model.fallbacks`) | **Verified (not suitable):** triggers only on provider/transport errors (auth, rate limits, cooldowns, provider-busy, failover timeouts, billing). Does not trigger on refusal or missing tools, and stays inside one agent's tool policy. ([Model failover](https://openclaw.cc/en/concepts/model-failover), [Per-agent entries](https://docs.openclaw.ai/gateway/config-agents/entries-and-multi-agent)) | None |
| Structured output (`response_format` on `POST /v1/chat/completions`) | **Partially supported upstream:** not listed in the documented supported request fields ([OpenAI chat completions](https://docs.openclaw.ai/gateway/openai-http-api)), but upstream [PR #82004](https://github.com/openclaw/openclaw/pull/82004) threads `response_format` through chat completions (mapping to `text.format` for Responses-backed transports and stripping it on Codex Responses backends). | Whether the installed OpenClaw version includes PR #82004 and whether the `voice` provider honours `json_schema`. |
| Per-agent instructions when `voice` shares `main`'s workspace | **Verified:** `agents.entries.<id>` has no `systemPrompt` key; workspace files (`AGENTS.md`) are shared when `workspace` is shared, while a non-default agent may set its own `workspace` ([Per-agent entries](https://docs.openclaw.ai/gateway/config-agents/entries-and-multi-agent), [Agent workspace](https://docs.openclaw.ai/concepts/agent-workspace)). Callers on `/v1/chat/completions` can pass per-request `role: "system"` messages. | None (bridge already sends `role: "system"` per request). |
| Tool groups `group:runtime` / `group:fs` | **Verified:** `group:runtime` = `exec`, `process`, `code_execution` (3 tools); `group:fs` = `read`, `write`, `edit`, `apply_patch` (4 tools) ([Config — tools](https://docs.openclaw.ai/gateway/config-tools)). | Actual TTFT and tool-wandering latency impact on `gpt-5.6-luna`. |

## Off-the-shelf routing options (checked 2026-12-22, read-only)

Installed OpenClaw: 2026.12.15 (`5a832c2`, per the manager). GitHub compare shows
`5a832c2` is identical to tag `v2026.12.15` (released 2026-12-18). Verified = read
in upstream source/PR/issue/README; inferred = our reading of the design.

| Option | In our install? | Escalates on a refusal with no error/tool call? | Reaches `main`'s tools? | Latency |
|---|---|---|---|---|
| **ModelRouter** ([PR #54562](https://github.com/openclaw/openclaw/pull/54562), described in [ClawBase blog](https://clawbase.to/blog/openclaw-model-routing)) | **No (verified):** PR closed **unmerged** 2026-04-28 (`merged: false`, no merge commit), so it is not in any release incl. 2026.12.15. | **No (verified from PR):** `SignalCollector` tracks retry count, tool calls, context growth and errors; a fluent "nie mam dostępu do zegara" trips none of them. | **No (verified from PR):** tiers only swap the *model* inside one agent's run; tool policy stays the agent's. | n/a (not available) |
| **claw-llm-router** ([repo](https://github.com/donnfelker/claw-llm-router)) | No (third-party plugin, not installed). | **No (verified):** rule-based classifier scores the *prompt* before any answer; it never sees the reply. | **No (verified):** it is a provider proxy (local port 8401) that picks a backend *model*; the OpenClaw agent and its tool policy are unchanged. | Classifier is local and cheap (inferred: ms), but it is an extra in-process HTTP hop, needs per-provider API keys, and **rewrites openclaw.json at startup** (README warning). |
| **Issue [#4658](https://github.com/openclaw/openclaw/issues/4658)** (complexity-based routing) | n/a | n/a | n/a | **Closed as `not_planned`** (2026-02-01). It proposed a cheap router model scoring the query 1–10 (a pre-classifier). Not built upstream. |
| Native `model.fallbacks` (see above) | Yes | No (hard failures only) | No (same agent) | none |

**Recommendation:** keep the bridge cascade. No off-the-shelf option covers our case:
the failure we see is a *fluent refusal* by an agent that lacks a tool, and every
available mechanism either (a) reacts only to errors/retries/tool-call counts, or
(b) classifies the prompt before answering, and all of them swap the *model* within
one agent rather than handing off to an agent with different tools. Only a caller
that reads the answer (status/refusal) and re-sends to another agent id fixes it;
the bridge already owns that call. Revisit if upstream ships answer-aware,
cross-agent escalation.

## Defaults set by the manager (pending Maciej's design review)

- Q2: escalate to `openclaw/main`.
- Q3: on escalation, pass the last 2–3 turns from that satellite to Leg 2.
- Q4: the default Polish error messages are fine.
- Q1 (exec/fs A/B on `voice`) stays open, waiting on Maciej's OK.

## Decision

### 1. Two-stage bridge cascade (no pre-classifier)

Every non-Grok utterance goes to **Leg 1** (`openclaw.model`, default `openclaw/voice`)
first. Leg 1 responds in a small structured contract:

```json
{
  "status": "ok | escalate | error",
  "speech": "<Polish text to speak when status=ok>",
  "code": "no_tool | ha_unavailable | timeout",
  "reason": "<optional short diagnostic, logged at DEBUG only>"
}
```

Bridge dispatch on Leg 1's response:

- `status == "ok"` with non-empty `speech` → speak `speech` immediately.
- `status == "escalate"` (or `status == "error"` with `code == "no_tool"`) →
  unconditionally re-send the same utterance and context to **Leg 2**
  (`openclaw.escalate_model`, optional in `config.toml`; defaults to
  `"openclaw/main"`, set `""` to opt out / disable escalation, also disabled if
  equal to `openclaw.model`). Leg 2 returns plain Polish speech as today.
- `status == "error"` with a terminal code (`ha_unavailable`, `timeout`) → speak a
  fixed short Polish message from a small table in the bridge (avoiding a futile
  Leg 2 retry when Home Assistant itself is unreachable).
- **Fallback on malformed output or refusal:** only syntactically broken
  structured output (starting with `{`, a code fence, or `STATUS:` that fails to
  parse) or empty `speech` counts as malformed and escalates. Plain Polish text
  is spoken as `ok`, unless it matches a small deterministic Polish refusal table
  (e.g. `"nie mam dostępu"`, `"nie mogę tego sprawdzić"`, `"nie mam narzędzi"`),
  in which case it escalates when `escalate_model` is configured.

**Structured-output transport:**

1. Preferred: send `response_format` (`json_schema`, strict) on Leg 1 if the
   pre-implementation live probe confirms the host's OpenClaw + `gpt-5.6-luna`
   honours it.
2. Fallback (zero gateway dependency): instruct Leg 1 in the bridge's `system`
   message to emit a single-line tagged prefix (`STATUS: ok`, `STATUS: escalate`,
   or `STATUS: error:<code>`) followed by the Polish speech on the next line, parsed
   deterministically by the bridge.

**Coexistence with T-013, T-014, T-015, and timeouts:**

- **T-014 (explicit Grok routing):** runs before OpenClaw as today; Grok-prefixed
  utterances bypass both legs completely.
- **T-015 (busy filler):** owned by `core.py` for the pending utterance; starts once
  on submit and continues seamlessly across Leg 1 → Leg 2 escalation until the final
  reply arrives, never overlapping reply audio.
- **Single 85 s deadline / 90 s core fallback:** one wall-clock deadline from
  `submit` covers queue wait + Leg 1 + Leg 2. Leg 1 is capped at a shorter timeout
  (`escalate_leg1_timeout_s = 25`, configurable) so a slow Leg 1 leaves budget
  for Leg 2 (`remaining = 85 - elapsed`). If Leg 1 times out and escalation is
  configured, escalate within the remaining budget. Trade-off: escalating after a
  Leg 1 timeout can replay a side-effecting tool call if Leg 1 had already begun
  executing it; the 25 s default keeps normal HA lights (11–13 s) and weather
  (14 s) well inside Leg 1 while still bounding slow calendar refusals.
- **T-013 (per-device sessions, FIFO queue, speaker change):**
  - Both legs run inside the same per-device FIFO turn, so Leg 2 never races with
    the next utterance on that satellite.
  - Both legs send the same `user` key (`voice-<device>-<YYYYMMDDTHHMMSSZ>`,
    3600 s idle expiry). Because OpenClaw scopes sessions per `(agentId, user)`,
    `voice` and `main` maintain separate sessions. To avoid losing context when a
    follow-up escalates, the bridge can include a brief `Recent context:` snippet
    (last 2–3 spoken turns on that satellite within the active session window) in
    Leg 2's `system` message on escalation.
  - The speaker-change note (`Speaker changed: now <new> (previously <old>).`) is
    computed once per device turn and included on both Leg 1 and (if escalated)
    Leg 2. Session state is rolled back only if the whole turn fails undelivered
    (neither leg ran).

### 2. Local date/time injection (Europe/Warsaw)

The bridge prepends one line to the `system` message of **every** OpenClaw request
(both Leg 1 and Leg 2), formatted with Python's `zoneinfo.ZoneInfo("Europe/Warsaw")`:

```text
Current local date and time: 2026-12-22 12:45 (Europe/Warsaw, Tuesday).
```

This eliminates both *"nie mam dostępu do zegara"* on `voice` and UTC answers on
`main` with zero tool calls and zero added latency.

### 3. One-line `voice` instruction and where it lives

Instruction added by the bridge to Leg 1's `system` message:

> Try your available tools before saying you cannot answer. If you lack a tool or
> the request needs deeper work, return `escalate`.

**Why in the bridge's Leg 1 `system` message (not shared `AGENTS.md`):**

- `voice` currently shares `main`'s workspace, so editing `AGENTS.md` would also
  affect `main` and any other channel using that workspace.
- OpenClaw's `agents.entries.<id>` has no `systemPrompt` config field, whereas
  the bridge already constructs a per-request `role: "system"` message on
  `/v1/chat/completions`.
- Keeping the instruction and output contract in the bridge keeps the contract
  co-located with its parser (one source of truth) and requires **no OpenClaw
  workspace or config edit** for the prompt itself.
- Any OpenClaw config change (such as adjusting `voice`'s tool deny list or giving
  `voice` its own `workspace`) requires Maciej's explicit OK and goes through
  Piotr Sysadmin.

### 4. Evaluating `exec` / `fs` tools on `voice` (latency only)

Giving `voice` back `exec` and file tools means removing `group:runtime`
(`exec`, `process`, `code_execution`) and `group:fs` (`read`, `write`, `edit`,
`apply_patch`) from `voice`'s `tools.deny` — or, narrower, allowing only `exec`
and `read` (2 tools instead of 7).

**Latency analysis (from public docs & model mechanics; live delta unmeasured):**

1. **Schema / TTFT cost:** 7 tool schemas add ~1.2–2.5k input tokens (2 tools
   `exec` + `read` add ~400–800 tokens). On a prompt-cache miss that is roughly
   +50–150 ms TTFT on a fast model; on a cache hit within an active session it is
   near zero.
2. **Multi-step tool wandering (primary risk):** with `exec`/`fs` available, a
   low-thinking model may run exploratory shell/read commands on ambiguous prompts
   or chain multiple steps. Conversely, on CLI-backed requests like calendar
   queries, one `exec` call on `voice` (~3–5 s) is still **2–3x faster** than
   `voice` refusing/escalating (~2 s) + `main` running `exec` (~8–12 s) = ~10–14 s.
3. **Cannot be quantified from docs alone:** exact TTFT delta and wandering rate
   for `gpt-5.6-luna` on this workspace require a live measurement.

**Proposed cheap live A/B measurement (part of test battery):**

- Run a fixed 10-utterance battery (time, weather, HA lights, calendar, plain fact
  × 2 runs) against `voice` with (A) current deny list vs. (B) `group:runtime` and
  `group:fs` removed (or `exec` + `read` allowed).
- Measure per-query p50/p95 wall latency and tool-call count.
- **Recommendation:** if (B) adds no noticeable latency to simple queries (e.g.
  < 300 ms p50 delta and zero spurious tool calls on time/weather/lights/fact),
  **enable `exec`/`fs` on `voice` alongside the cascade** so calendar/CLI queries
  resolve in one fast hop and only genuinely complex reasoning escalates to `main`.

## Options considered and rejected

- **LLM pre-classifier before routing:** adds a mandatory serial LLM hop to every
  simple request (hurting the common case).
- **OpenClaw native `model.fallbacks`:** only triggers on provider/transport errors
  and stays within one agent's tool policy.
- **Always route to `main`:** gives up ~2x lower latency on simple requests.

## Consequences

- **Positive:** simple queries stay on fast `voice`; time is always local
  Europe/Warsaw; missing-tool / complex queries escalate seamlessly while the
  busy filler plays; no OpenClaw workspace edit needed for the prompt contract.
- **Negative:** escalated queries pay Leg 1 latency (~1–3 s) before Leg 2 starts;
  two new optional config keys (`openclaw.escalate_model`,
  `openclaw.escalate_leg1_timeout_s`) and a parser/fallback table in the bridge.

## Latency budget

| Path | Expected wall time | Busy filler (5 s) | Deadline |
|---|---|---|---|
| Local time / simple fact / HA light on `voice` | 1.5–4 s | Usually none | 25 s (Leg 1 cap) |
| Calendar / CLI on `voice` (if `exec` enabled) | 3–6 s | 0–1 filler | 25 s (Leg 1 cap) |
| Escalated `voice` → `main` | 1–3 s (Leg 1) + 5–12 s (Leg 2) = 6–15 s | 1–2 fillers | 85 s total (90 s core fallback) |
| Terminal `error` code from `voice` | 1.5–3 s | None | 25 s |

## Test plan

1. **Unit & contract tests (fake OpenClaw server, no live calls):**
   - `status=ok`, `status=escalate`, `status=error` (known & unknown codes),
     malformed JSON/tag, and Polish refusal-phrase fallback.
   - Local Europe/Warsaw date/time line present on both Leg 1 and Leg 2 (injected
     clock, including CET/CEST transition).
   - Single 85 s deadline across Leg 1 + Leg 2; Leg 1 timeout triggers escalation
     within remaining budget; per-device FIFO preserved; session rollback only when
     both legs fail undelivered; speaker-change note propagated on escalation.
   - Coexistence with T-014 Grok prefix routing and T-015 busy filler.
2. **Pre-implementation live probe (1 call, approved by Maciej):**
   - Test whether host OpenClaw + `voice` accepts `response_format: json_schema`.
3. **Live hardware / gateway battery (after implementation & deploy approval):**
   - 5-prompt battery (time, weather, HA lights, tomorrow's calendar, plain fact)
     on both fast and escalated paths.
   - Live A/B latency test for `exec`/`fs` on `voice` (p50/p95 + tool-call count).

## Open questions for Maciej

1. **`exec`/`fs` on `voice`:** OK to run the live A/B latency test (via Sysadmin)
   comparing current deny list vs. allowing `exec` + `read` (or full
   `group:runtime` + `group:fs`)?
2. **Escalation target model:** Should `openclaw.escalate_model` default to
   `openclaw/main` (current `sol`) or another dedicated agent id?
3. **Cross-agent context on escalation:** When a follow-up utterance escalates from
   `voice` to `main`, should the bridge pass the last 2–3 spoken turns from that
   satellite in Leg 2's `system` message so `main` has conversation context, or
   keep escalated turns stateless?
4. **Error-code spoken messages:** Any preferred Polish wording for `ha_unavailable`
   and `timeout`, or are short defaults (*"Home Assistant jest teraz niedostępny."*
   / *"Przekroczono czas odpowiedzi."*) fine?
