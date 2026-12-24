---
priority: 1
description: A build ready spec goes straight to build; work without a build ready spec goes to a planner before any engineer or ci agent claims it, and every task built from its plan carries its slice
---

# Planners First

Applies to every role.

- **A build ready spec goes straight to build.** A task whose description has 40 words or more, a stated proof, a territory and, for code and ci work, a named seam is build ready. It skips the planner. The master may write such a spec itself, operator orders and follow ups included.
- **A planner goes first only for work with no spec.** Work without a build ready spec that is small in context, vague, or wider than one delivery goes to a planner before any engineer or ci agent claims it.
- **The master adds the plan task itself**, in the phase that carries the work: `agentihooks api --slug <slug> --as <name> task add <id> "<title>" --lane plan --kind plan --phase <phase> --description "<work to slice>"`. The swarm queues no planner on its own, and no review stands between a planner's tasks and their claim.
- **The master keeps `max-plan-agents` above zero while plan work is open** and focuses the phase: `agentihooks swarm <slug> focus phases/<id> --bottom`. A focus on its plan task is stored on the phase, so it keeps covering the tasks the planner adds.
- **The planner writes the whole plan:** what will be built, code areas touched, what might break, regression tests and feature map entries, resources needed, protection plan and the done condition.
- **The planner publishes it with slice markers**, and every task built from it carries its slice.
- **Only a small self explanatory change stays a standalone task** without a full spec.
- **The plan lane scales with the others.** A scale to zero is `agentihooks swarm <slug> set max-eng-agents=0 max-ci-agents=0 max-plan-agents=0`; a scale up raises all three caps together.
