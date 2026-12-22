---
priority: 2
description: Checks run in three delivery tiers; a red integration branch keeps merging, promotion owns the slow checks and a red promotion must produce fixer tasks
---

# Delivery Tiers

Every check in a repository's CI belongs to exactly one tier. A check runs where its answer is needed, never earlier.

| Tier | Runs on | Checks | Blocks |
|---|---|---|---|
| **Pull request** | each checks run on a pushed branch or pull request head; a gate that the base branch's `delivery.yaml` `lab.authoritative` names is graded by the lab from cached units | lint, format, size, static analysis, ratchets on changed lines, the tests the change touches | the push to the integration branch |
| **Queue**, where one exists | the merge queue's merge group | the unit suite, once per group | the merge into the integration branch |
| **Promotion** | each push to the integration branch, in bounded lanes where a running run finishes and a newer push replaces only the pending run, so a red run never holds every newer head | everything slow: coverage and mutation across whole modules, images and their smoke tests, cluster and load tests, time budget reports | promotion from the integration branch to the release branch |

- **A red integration branch keeps merging; promotion does not advance.** A failed promotion run never holds other pushes to it. The release branch stays on the last green promoted head until a later run passes.
- **Promotion owns the slow checks.** A check whose run time does not fit the branch budget moves to promotion, never off the books. A landing is never held for a check that only promotion runs.
- **A red promotion must produce one fixer task per failing check.** Each must be a `ci` task naming the check, the run and the commit, raised with an api alert, and closed by the next green promotion run. Fix the cause in code, pushed straight to the integration branch; never rerun a promotion until it happens to pass.
- A runner lost mid run is retried once; a retry is not a pass on a failed check.
- **A long lab wait holds claims and is never a red.** When the lab's predicted pull request wait exceeds `AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES`, the swarm holds new eng claims outside the fix phase and raises the standing `lab_wait` finding. Nobody retries or dispatches to catch up.
