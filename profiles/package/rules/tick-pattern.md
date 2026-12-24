---
priority: 2
description: A swarm tick step is added or changed only through the tick pattern, scaffolded by code and graded by gates; a tick task loads the tick-step skill first
---

# Tick Pattern

Tick task → `tick-step` skill first. A tick step is:

1. Registered step: `scripts/tick/steps/<module>.py` (name/group/lane/needs/reads/writes/effects/feature); floor row in `budgets.FLOORS`, interval 60/120/600.
2. Reads/writes declared; other systems only via `effects` ports; no new `scripts/swarm/tick.py` function. Exception: a health check's own kept value (`scripts/swarm/health/kept.py`) stays undeclared, module-owned; else a declared port.
3. Scenario: `tests/swarm/tick_scenarios/steps.json`; feature test: `tests/tick/steps/`; entry: `feature-map.json`.
4. Catalogue: `python -m scripts.tick.catalogue check` vs feature map/index.
5. One change-kind per landing; a move cites tick equivalence and planted fault ids.

Scaffold: `python -m scripts.tick.new_step <name> --group --lane --interval --effects --feature --module`. Grade: `python -m scripts.tick_pattern --base <origin/dev checkout>`.
