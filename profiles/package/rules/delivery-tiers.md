---
priority: 2
description: Fast to dev, gate at main; the minimum runs on the way to the integration branch, promotion owns every slow check and a red promotion must produce fixer tasks
---

# Delivery Tiers

**Fast to dev, gate at main:** finished work goes to the integration branch at once after the minimum, the user's own system runs that branch, and only the release waits for the full suite. Every check belongs to exactly one tier and runs where its answer is needed, never earlier.

| Tier | Runs on | Checks | Blocks |
|---|---|---|---|
| **Integration** | the local prepush check before the push (lint, format, size), the integration push after it (the type gate, the tests the change touches) | the minimum | nothing: a red is fixed forward at once |
| **Pull request** | the pull request head, only where the integration branch takes nothing else | the same minimum | that merge |
| **Queue**, where one exists | the merge queue's merge group | the same minimum on the combined head | that merge |
| **Promotion** | the newest integration head; a running run finishes and a newer head replaces only the pending run | everything else, once, skipping what already passed for the same tree: the full unit suite, the lab, static analysis, coverage and mutation, images and their smoke tests, cluster and load tests, time budget reports | the release |

- **A red integration branch keeps merging; promotion does not advance.** A failed promotion run never holds other pushes to it. The release branch stays on the last green promoted head until a later run passes.
- **Promotion owns the slow checks.** A check outside the minimum moves to promotion, never off the books.
- **A red promotion must produce one fixer task per failing check.** Each must be a `ci` task naming the check, the run and the commit, raised with an api alert, and closed by the next green promotion run. Fix the cause in code, pushed straight to the integration branch; never rerun a promotion until it happens to pass.
- A runner lost mid run is retried once; a retry is not a pass on a failed check.
- **A long lab wait holds claims and is never a red.** When the lab's predicted pull request wait exceeds `AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES`, the swarm holds new eng claims outside the fix phase and raises the standing `lab_wait` finding. Nobody retries or dispatches to catch up.
