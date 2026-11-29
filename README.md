# piotr_voice_agent_bridge

A small Python service that sits next to
[piotr_voice_hub](https://github.com/maciekgajewski/piotr_voice_hub).
It subscribes to the hub's WebSocket API, sends each accepted utterance to a
pluggable AI backend, and speaks the reply on the same satellite.

The hub is unchanged. This repo is a separate consumer.

- Design: [docs/design.md](docs/design.md)
- Working rules for contributors and agents: [AGENTS.md](AGENTS.md)
- Task list: [docs/tasks/README.md](docs/tasks/README.md)
- Checks: `make check` (needs [uv](https://docs.astral.sh/uv/))

Licensed under MIT (see [LICENSE](LICENSE)).
