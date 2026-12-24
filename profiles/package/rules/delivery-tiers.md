---
priority: 2
description: Fast to dev, gate at main; the minimum runs on the way to the integration branch, promotion owns every slow check and a red promotion must produce fixer tasks
---

# Delivery Tiers

One tier per check, never earlier.

| Tier | Runs on | Checks | Blocks |
|---|---|---|---|
| **Integration** | prepush: lint/format/size; push: type gate, touched tests | minimum | nothing: fix forward |
| **Pull request** | PR head (PR-only branch) | minimum | that merge |
| **Queue**, if any | queue's combined head | minimum | that merge |
| **Promotion** | newest head; running finishes, newer replaces it | rest, skip passed: suite, lab, static analysis, coverage/mutation, image/cluster/load smoke, budgets | the release |

- A red integration branch keeps merging; promotion does not advance.
- Promotion owns the slow checks: non-minimum moves there, never off.
- Red promotion → one fixer task per failing check (`ci`, check/run/commit, api-alert); closes on next green run, fix lands in code, integration branch, never rerun to pass.
- Lost runner → retried once, not a pass. PR wait > `AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES` → Doctor's `lab-behind`; never red, never retried.
