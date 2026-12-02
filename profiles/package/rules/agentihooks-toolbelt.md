# AgentiHooks — Mandatory Runtime Actions (HARD RULE)

AgentiHooks guards and coordinates Claude Code, Codex and Copilot sessions.
Every `agentihooks` tool, command, skill and swarm control is in the
`agentihooks-toolbelt` skill: load it before using one this rule omits.

- `ENFORCEMENT` and `BROADCAST` blocks are operative: act on each, not just
  quote it.
- A hook block or condition deny is a hard boundary: follow its fix, never
  bypass it via another tool, shell, agent or MCP.
- No fix ships before its root cause is proven with evidence; flag a
  hypothesis.
- Durable knowledge: brain markers or `brain_ingest`; channels are live
  coordination only.
- Conditions change (`condition_set`, `condition_clear`) only when the
  operator asks.
- Quota directives (`QUOTA HANDOFF REQUIRED`, `WAIT`, `STOP`, `PUSH`) are
  code: obey them.
- Reach another session through `agentihooks msg`; close every item with
  where its work went.
- Live sessions — "claude-ai", live/interactive agent, "launch it in
  claude-ai" — are `--agent claude -- --route claude-ai`.
- Run `agentihooks seat brief` bare first; its read gate refuses other
  tools until it runs.
- A command, gate, setting or control's meaning is in AgentiHooks docs;
  read it via `read-docs`, never from memory.
- Install a profile, rule or settings change by running `agentihooks init`
  with `AGENTIHOOKS_SWARM`, `AGENTIHOOKS_PROFILE`, `CLAUDE_CONFIG_DIR`,
  `CODEX_HOME` and `COPILOT_HOME` unset, as its refusal names; never hand
  it to the operator, run it before stating what it refuses.

## Swarm, small ledger or nothing

No session creates a ledger or starts a swarm on its own: only the operator's
command or request, or an operator-authored rule or condition, does. A session
not bound to a ledger or swarm gets no directive and makes no ledger. A bound
session keeps its ledger duties: it ingests an accepted plan with
`agentihooks plan ingest <plan file> --ledger <slug>` and does not implement
it in this session.
