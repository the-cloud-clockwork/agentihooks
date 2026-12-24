---
priority: 1
description: A build ready spec goes straight to build; other work goes to a planner first; every task from its plan carries its slice
---

# Planners First

- A description has 40 words or more, a stated proof, a territory and, for code and ci work, a named seam is build ready. It skips the planner. The master may write such a spec itself, operator orders and follow ups included.
- Work small in context, vague, or wider than one delivery goes to a planner before any engineer or ci agent claims it.
- Master: `agentihooks api --slug <slug> --as <name> task add <id> "<title>" --lane plan --kind plan --phase <phase> --description "<work to slice>"`. The swarm queues no planner on its own.
- `max-plan-agents` above zero while plan work is open; `agentihooks swarm <slug> focus phases/<id> --bottom`.
- Plan: what will be built, code areas touched, what might break, regression tests and feature map entries, resources needed, protection plan, done condition; publishes it with slice markers; every task built from it carries its slice.
- Only a small self explanatory change stays a standalone task.
- `agentihooks swarm <slug> set max-eng-agents=0 max-ci-agents=0 max-plan-agents=0` = zero; up raises all three.
