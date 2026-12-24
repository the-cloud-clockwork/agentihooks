---
priority: 2
description: A swarm tick step is added or changed only through the tick pattern, scaffolded by code and graded by gates; a tick task loads the tick-step skill first
---

# Tick Pattern

Tick → tick-step skill.

1. scripts/tick/steps/<module>.py: name/group/lane/needs/reads/writes/effects/feature; budgets.FLOORS interval 60/120/600.
2. Effects-only; no new fn scripts/swarm/tick.py; exc scripts/swarm/health/kept.py (health check value) undeclared/module-owned.
3. tests/swarm/tick_scenarios/steps.json scenario, tests/tick/steps/ test, feature-map.json entry.
4. python -m scripts.tick.catalogue check vs feature map/index.
5. One change-kind/landing; cites tick equivalence + planted fault ids.

Scaffold python -m scripts.tick.new_step <name> --group --lane --interval --effects --feature --module; grade python -m scripts.tick_pattern --base <origin/dev checkout>.
