# Tasks

Priority is the table order. Status is `planned`, `in progress`, `blocked` or
`done`.

| Task | Scope | Status |
|---|---|---|
| [T-001](T-001-skeleton/) | Repo skeleton: AGENTS.md, `make check`, CI | in progress |
| T-002 | Backend interface, config selection, FakeBackend, contract tests | planned |
| T-003 | Bridge core against a fake hub and the FakeBackend | planned |
| T-004 | Grok webhook backend and the `/reply` endpoint (fake HTTP) | planned |
| T-005 | Grok dry-run gate (waits for M-1/M-2; stop if the median is over 45 s) | planned |
| T-006 | openclaw adapter, tested only against a fake server | planned |
| T-007 | openclaw dry run (waits for M-3) | planned |
| T-008 | Deploy the bridge (needs Maciej's go) | planned |
| T-009 | Hardware acceptance (needs Maciej's go) | planned |
| T-010 | Docs (needs Maciej's go) | planned |

M-1, M-2 and M-3 are steps Maciej does himself (create the Ryszard bot and
webhook, store the webhook key, enable the openclaw endpoint and store its
credential). They are not tasks in this repo.

## Carry-forwards

None yet.
