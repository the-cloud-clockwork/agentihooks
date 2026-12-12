---
priority: 1
description: The word cron means a job on the agentihooks scheduler; only the words session cron mean the running harness's own timer
---

# Cron and Session Cron

Applies to every role: master, engineer, ci, planner, qa and dispatcher.

| The operator says | It means | Made with | Lifetime |
|---|---|---|---|
| **cron** | a job on the agentihooks scheduler, the swarm crons | `agentihooks cron add` (a seat cron with `--seat <seat>@<slug>`), listed with `agentihooks cron list`, removed with `agentihooks cron remove` | survives session restarts, handoffs and seat recycles |
| **session cron** | the running harness's own timer | in Claude Code the `CronCreate` tool, in Codex its equivalent | dies with the session |

- **Cron means the scheduler.** "Set a cron", "add a cron" or "the cron" always means `agentihooks cron add`, never the harness timer.
- **Only the words session cron mean the harness timer.** Use the harness timer only when the operator says session cron.
- **Say which one you mean.** In chat, notes, handoffs, rules and skills write "cron" or "seat cron" for the scheduler and "session cron" for the harness timer.
