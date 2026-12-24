---
priority: 1
description: Before the first edit on any task an agent runs a recon with scouter sub agents and writes recon.md with six headings; the tests that protect touched behaviour land in the same delivery
---
# Recon Before Edit
Roles: engineer, ci, frontend, documentation, other.
- scouter check(opt)→recon→traced plan→1st edit; past→recon before edit/push.
- recon: scouter sub agents—areas/callers, tests/feature-map, resources/sizes, risk; no self-recon/plan-mode; recon.md task dir, ≤500 lines, six headings below, in order, non-empty.
```
## What will be built
## Code areas touched
## What might break
## Regression tests
## Resources needed
## Protection plan
```
- regression tests: list tests/feature-map per behaviour; flag gaps; add tests+entries same delivery, vs current code, pass first.
- resources: services, deps, Redis/DB keys+prod sizes, CPU/mem, runners, images touched; handoff post-recon, successor reads it first.
