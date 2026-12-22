# t2941 recon (phase A: general job carrier)

## What will be built
A general carrier recipe family in the protected executor (`protected-execution.yml@main`): fourteen `job*` recipes, one per
permission profile and named secret set used by today's 104 home lab jobs (plus one with the three carried services). Each
runs the reviewed dispatcher composite `.github/actions/protected-job` from the admitted commit, which runs the job
composite `.github/jobs/<workflow>/<job>` named by the caller's JSON context. Admission validates the context and bounds
the caller's minutes (1-120) before any runner is allocated. Phase B migrates callers once this reaches main.

## Code areas touched
scripts/ci_executor/{__init__,__main__,authority,budgets,carriers,fixture,digests}.py; .github/workflows/protected-execution*.yml
(regenerated); .github/actions/protected-job (generated dispatcher); .github/jobs/protected-execution-proof/carrier (proof job);
.github/runner-classes.json; feature-map.d entry. Callers: none yet (phase B). Consumers of the contract: ci_runner_trust.check,
ci_runner_classes.check, ci_branch_lanes.protected_executor, Gate Required (indirect via runner-trust check).

## What might break
Executor digest pin (digests.py, tests/test_ci_execution_state CANDIDATE); tests enumerating executor jobs and secrets
(test_ci_execution_state, test_ci_execution_authority, test_ci_anton_runners); runner classes table; the proof verify
sparse checkout (needed ci_runner_trust.py). Admission select now reads COMMAND; non-carrier recipes keep their output
unchanged. Workflow-call secret declarations grow to the union of carrier secrets (still optional, passed exactly per call).

## Regression tests
Existing: protected-execution-installed-candidate, protected-execution-named-secrets, protected-execution-step-state,
protected-execution-budget-carrier, runner-trust-admission-event-provenance. Added: protected-execution-job-carrier
(tests/test_ci_execution_carriers.py): carrier rendering, exact secrets, profile grants, minutes bounds, dispatcher
currency and refusals, fork/outsider/modified workflow -> ubuntu-latest, member -> home lab label, privileged carriers
skipped on hosted, direct label target red, at most four reachable labels. Live: protected-execution-proof carrier,
stray and overdue cases.

## Resources needed
GitHub-hosted runners for the proof; home lab runner sets anton-oss, anton-oss-light, anton-oss-batch, anton-oss-queue
(unchanged, plain pods, no VM sandbox). Actions artifact and cache storage for the proof (1 day retention). No Redis,
database or image changes.

## Protection plan
Contract changes are pinned by the candidate digest and is_candidate; every carrier step is rendered through the existing
closed grammar (no caller text in run scripts, secrets only by exact reference); privileged carriers stay behind the
admitted-pool guard; draft PR CI plus the protected-execution proof and a Proofs tests run before landing on dev.
