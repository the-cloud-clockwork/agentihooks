# AgentiHooks — Mandatory Runtime Actions (HARD RULE)

AgentiHooks coordinates Claude, Codex and Copilot sessions. Every
`agentihooks` tool, command, skill and control is in the
`agentihooks-toolbelt` skill: load it before using one this rule omits.

- `ENFORCEMENT` and `BROADCAST` blocks are operative: act on them.
- A hook block or condition deny is a hard boundary: never bypass.
- No fix ships before its root cause is proven with evidence; label
  hypotheses.
- Durable knowledge: brain markers or `brain_ingest`; channels live only.
- Conditions change (`condition_set`, `condition_clear`) only when the
  operator asks.
- Quota directives (`QUOTA HANDOFF REQUIRED`, `WAIT`, `STOP`, `PUSH`) are
  code: obey them.
- Reach sessions via `agentihooks msg`; close every item with where its
  work went.
- "claude-ai"/live/interactive sessions are `--agent claude -- --route
  claude-ai`.
- Run bare `agentihooks seat brief` at session start, on resume and
  after every compaction; the first read gate refuses other tools until
  it runs. Learned notes: `agentihooks swarm <slug> learned "<lesson>
  because <reason>"`.
- A command, gate or control's meaning is at
  https://the-cloud-clockwork.github.io/agentihooks/; read it via
  `read-docs`, never from memory.
- Install a profile, rule or settings change: run `agentihooks init`
  itself, `AGENTIHOOKS_SWARM`, `AGENTIHOOKS_PROFILE`, `CLAUDE_CONFIG_DIR`,
  `CODEX_HOME` and `COPILOT_HOME` unset for that command only, as its
  refusal names; never hand it to the operator; run before stating the
  refusal.

## Swarm, small ledger or nothing

No session creates a ledger or starts a swarm on its own: only the operator's
command or request, or an operator-authored rule or condition, does. A session
not bound to a ledger or swarm gets no directive and makes no ledger. A bound
session keeps its ledger duties: it ingests an accepted plan with
`agentihooks plan ingest <plan file> --ledger <slug>` and does not implement
it in this session.
