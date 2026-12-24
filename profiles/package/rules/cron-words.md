---
priority: 1
description: The word cron means a job on the agentihooks scheduler; only the words session cron mean the running harness's own timer
---

# Cron and Session Cron

Roles: master, engineer, ci, planner, qa and dispatcher.

| Term | Meaning | Command | Lifetime |
|---|---|---|---|
| **cron** | a job on the agentihooks scheduler, the swarm crons | `agentihooks cron add` (a seat cron with `--seat <seat>@<slug>`), listed with `agentihooks cron list`; rm: `agentihooks cron remove` | survives session restarts, handoffs and seat recycles |
| **session cron** | the running harness's own timer | in Claude Code the `CronCreate` tool, in Codex its equivalent | dies with the session |

- "cron" always means `agentihooks cron add`, never the harness timer. Only the words session cron mean the harness timer.
- Say which one: "cron"/"seat cron" = scheduler, "session cron" = harness timer.
