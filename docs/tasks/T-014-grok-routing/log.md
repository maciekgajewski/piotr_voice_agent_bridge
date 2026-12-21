# T-014 log

## 2026-12-21

- Started T-014 on branch `t014-grok-routing` from `origin/main` (`3cd4a06`).
- Checked `piotr_voice_hub` wake matching: the hub normally strips the leading
  wake word `Ryszardzie` before emitting `transcript_final`, and the bridge
  matcher also tolerates an optional leading `Ryszardzie` defensively.
- Decided to keep routing in a dedicated `routing.py` module (`strip_grok_prefix`
  + `RoutingBackend`) composed in `build_backend`, leaving `core.py` untouched
  and keeping OpenClaw per-device session state completely isolated from
  Grok-routed utterances.
- Decided that an empty stripped remainder (e.g. `"Powiedz grokowi."`) returns
  `None` from `strip_grok_prefix`, falling through unmodified to OpenClaw so
  the user gets a natural conversational reply instead of an error fallback.
- Opened PR #12 on `t014-grok-routing`.
- Codex review round 1 found:
  - P1: `RoutingBackend` forwarded `utterance.history` (populated from prior
    OpenClaw turns) to `grok_webhook`. Fixed by clearing `history=()` on
    Grok-routed utterances and asserting empty history in unit + integration
    tests.
  - P2: separator stripping removed leading `-` before negative numbers
    (`Zapytaj Groka, -5 czy -10 jest większe?`). Fixed to keep `-` when
    immediately followed by a digit, with regression cases added.
  - P2: dual-backend config departs from the earlier one-backend-at-a-time
    note in `docs/design.md` §2; this is Maciej's explicit requirement for
    T-014 and is called out in the PR description.
- Codex review round 2 found:
  - P1: GrokWebhookBackend shared on_reply with OpenclawBackend without
    filtering by Grok-routed utterance IDs, so a /reply POST carrying an
    OpenClaw utterance ID could consume an OpenClaw turn. Fixed with
    GrokReplyGate (bounded set of Grok-submitted utterance IDs, registered
    before submit() and discarded on synchronous submit error) plus an
    integration test verifying spoofed OpenClaw IDs on /reply are dropped.
  - P2: strip_grok_prefix did not verify a valid trailing boundary after the
    Grok token, allowing compound identifiers like "Zapytaj grok_bot o pogodę"
    to match. Fixed by requiring whitespace or separator punctuation right
    after the Grok token, with negative regression cases added.
- PR #12 CI green; rebased onto main (c817f9b, T-015) and re-verified make check.
