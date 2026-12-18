---
priority: 1
description: A build ready spec goes straight to build and the master may write it; work with no spec, vague work or work wider than one pull request goes to a planner before any engineer or ci agent claims it; the planner writes the whole plan and every task built from it carries its slice
---

# Planners First

Applies to every role. Masters route the work, planners plan work with no spec, and engineers and ci agents claim build ready, planned or small self explanatory work.

- **A build ready spec goes straight to build.** A task whose description has 40 words or more, a stated proof, a territory and, for code and ci work, a named seam is build ready. It skips the planner, the plan pass and the slice check. The master may write such a spec itself, operator orders and follow ups included.
- **A planner goes first only for work with no spec.** Work that is small in context, vague, or wider than one pull request goes to a planner before any engineer or ci agent claims it.
- **The master opens a phase with automatic planning** that carries the work in its description: `agentihooks api --slug <slug> --as <name> phase add <id> "<title>" --planning auto`. The tick queues its plan task, unless every task in the phase is build ready. One thin task gets a phase of its own.
- **The master keeps `max-plan-agents` above zero while plan work is open** and focuses the phase: `agentihooks swarm <slug> focus phases/<id> --bottom`. A focus on its plan task is stored on the phase, so it keeps covering the tasks the planner adds.
- **The planner writes the whole plan:** what will be built, code areas touched, what might break, regression tests and feature map entries, resources needed, protection plan and the done condition.
- **The planner publishes it with slice markers**, and every task built from it carries its slice.
- **Only a small self explanatory change stays a standalone task** without a full spec.
- **The plan lane scales with the others.** A scale to zero is `agentihooks swarm <slug> set max-eng-agents=0 max-ci-agents=0 max-plan-agents=0`; a scale up raises all three caps together.
