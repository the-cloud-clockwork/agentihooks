---
priority: 2
description: Fast to dev, gate at main; the minimum runs on the way to the integration branch, promotion owns every slow check and a red promotion must produce fixer tasks
---

# Delivery Tiers

**Fast to dev, gate at main**: one tier per check, never earlier.

| Tier | Runs on | Checks | Blocks |
|---|---|---|---|
| **Integration** | prepush (lint/format/size); push (type gate, touched tests) | the minimum | nothing: fixed forward at once |
| **Pull request** | PR head, only where the branch takes PRs only | same minimum | that merge |
| **Queue**, if any | merge queue's merge group | same minimum, combined head | that merge |
| **Promotion** | newest integration head; running run finishes, newer head replaces the pending run | everything else, skip what passed: full suite, lab, static analysis, coverage/mutation, image smoke, cluster/load, budgets | the release |

- A red integration branch keeps merging; promotion does not advance.
- Promotion owns the slow checks: non-minimum moves there, never off the books.
- A red promotion must produce one fixer task per failing check: `ci` task naming check/run/commit, api-alerted; closes on next green run. Fixed in code, integration branch; no reruns hoping to pass.
- Lost runner: retried once; retry ≠ pass.
- PR wait over `AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES` → Doctor raises `lab-behind`; never red, never retried.
