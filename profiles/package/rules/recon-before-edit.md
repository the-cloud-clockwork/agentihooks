---
priority: 1
description: Before the first edit on any task an agent runs a recon with scouter sub agents and writes recon.md with six headings; the tests that protect touched behaviour land in the same delivery
---

# Recon Before Edit

Editing agents: engineer, ci, frontend, documentation, any other role.

- Order: scouter check (if run), recon, traced plan, first edit; past edit already → recon before next edit/push.
- Recon: scouter sub agents (code areas/callers, regression tests/feature map, resources/data sizes, what might break); main agent reads results, writes file; never recons itself; no plan mode.
- `recon.md` in the task work folder: ≤500 lines, these six headings in order, each non-empty:

```
## What will be built
## Code areas touched
## What might break
## Regression tests
## Resources needed
## Protection plan
```

- Regression tests: existing tests/feature-map per behaviour; name untested ones; add entries for them.
- Protect before modifying: tests/entries land in-delivery, vs current code, pass first.
- Resources needed: services, deps, Redis/DB keys, prod sizes, CPU/mem, runners, images used/changed.
- Handoff after recon is fine: successor reads `recon.md` first.
