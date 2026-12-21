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
