---
title: Promotion and releases
parent: Reference
nav_order: 10
---

# Promotion and releases

A green gate run of the Tests workflow on `dev` promotes the tree it graded into `main` as a squash commit and creates a patch release from it. No agent and no operator opens or merges the `dev` to `main` pull request: CI does it with the TCC Main CI GitHub App. This is the promotion tier described in [Delivery tiers](delivery-tiers.md).

## Short set and gate start

A push to `dev` no longer dispatches the Tests workflow. It runs `.github/workflows/dev-push.yml` instead, whose `short` job calls `.github/workflows/dev-short.yml`: `base`, `lint`, `tick-pattern-tree`, `type-gate-tree`, `docs`, `private-words` and `select` check everything since the last green short run. `base` finds that run for `lint`, `docs` and `private-words`, the [docs sanity check](docs-sanity.md) of the changed public pages; `select` finds it itself, so it waits for no other job, and picks the tests the push's changed files reach, then `tests` runs only that matrix, with two retries of a failing test like the unit jobs of the gate. The legs share one admission, the one of `select`: it returns `authoritative` only from one of our own machines, and no leg starts without it. A leg is a plain job whose `runs-on` names our machines only for a trusted login, and GitHub reads it again at each start, so a leg run again alone is judged by the login that reruns it. When the admission refuses `select`, no leg starts and the short set is red; rerun all jobs to ask again. One `short` job runs at a time on `dev` and only the newest push waits for it. A push that a newer one overtakes while it waits ends `cancelled`, with no `Short set` check of its own, and the newer run tests its commits too, because `base` and `select` read back to the last green short run. `short-set` (`Short set`) needs that job, requires each check to succeed, or `tests` to be skipped only when every changed file is documentation. A change that reaches every test, such as `tests/conftest.py`, runs the tests its files name plus the fixed set `SHORT_TESTS` of `scripts/ci_select.py` and leaves the rest of the suite to the gate, with a notice; a change no test names runs the fixed set alone. A green `short-set` then publishes the swarm, worker and hive worker dev images, and `scripts.ci_gate_dispatch publish` refuses to publish once a newer push's short set has already turned green, so an older push never moves an image tag back.

The tick follows each round through `scripts/swarm/dev_push_watch.py`. Every two minutes it reads the failed jobs of the running round and tells each error the last finished round did not hold: to the live agents whose landings since the last green round changed the file the error names or a file the failure text of the test names, a docs page or a module by path or dotted name, else to every live lander since then, and to the master when one of those landings has no live agent or names no task. Each of them gets one notice for a round, and another only when the round shows a new error text. Failed tests with the same error text are one cause: the notice shows the text once with the number and names of its tests, and when they stand in several files it asks the landings of the file all of them name. A summary line that says nothing counts by the last exception of its report, else the test stands alone; a text that only compares values, such as `assert 0 == 1`, is shared inside one test file only, so a second cause behind it is told too. When a failed test points at no landing since the last green round, the watch goes back to the last of four green rounds that ran the test, as the log of the round's `select` job lists it, because a green round tests only what its files reach. The notice lists every landing of that range, those of closed tasks and of cancelled and red rounds included and the ones an error points at first. `agentihooks swarm <id> repair RUN_URL` takes the repair of the round: the first agent holds it, a later one is told who does, and the later notices of that round name the holder while it lives. A cancelled round is read only while no newer round exists: its own failures are told once, it repairs no error the round before held, and one with no failed job stays open because it can start again. A cancelled round behind a newer one is told to nobody. A round that was dropped before its short set ran gets its verdict once the newest round that was not cancelled ended with a red short set and a named error: while no round is unfinished, the watch starts the newest dropped one since the last green round again, once for each red round, so a good head behind a red one still gets its gate. It starts none when the red round before the dropped one shares an error with the red one, because that head holds the error too. A start GitHub refuses is told to the slave seat once. A failure of a round started again this way asks no landing. A failed job with no failed step and GitHub's note that its runner lost communication asks no landing: once the round ended, the slave seat of the front door master hears once which jobs lost their runner and on which one, and the failed jobs start again once, unless a newer round exists that was not cancelled. A landing is matched to its agent by the task its commit message names, behind the word `task` or, without that word, by any task id in it; a landing that names none is listed by its commit.

In the swarm of this repository the same watch reads the workflow runs of the deployment repository and the scheduled runs of this one from the last two days every ten minutes. It tells the master once, by name and link, of each run a schedule started that failed or timed out, also when the schedule only dispatches the workflow on `dev` as `github-actions[bot]`. Runs a person started are left out.

The gate is reserved at the push. The `reserve` job (`Reserve the gate`) needs no other job and waits only for the same job of an earlier push: `scripts.ci_gate_dispatch reserve` dispatches the Tests workflow with `workflow_dispatch` on `dev` at once, with `gate_plant=true`, `head` set to the pushed commit and `base` set to the `Graded dev revision` commit named in `main`'s newest commit message. That first attempt runs no job, takes no runner and has a concurrency group of its own. It also deletes the reservations of rounds that ended without a green short set. A failure of the job never reddens the round. The `gate` job (`Start the gate`), needing only `short-set`, runs `scripts.ci_gate_dispatch start`, which runs the reservation again; that second attempt is the gate. GitHub keeps the commit, the workflow files and the inputs of a run on a rerun, so a workflow file that lands on `dev` during the round does not cost it its gate. Its base is the revision promoted at the push, so it can also grade commits a later promotion already carried. A dispatched run takes its commit and its workflow files from the tip of `dev`, so every checkout the gate reaches reads `head` instead, and the run title reads `Tests of <head> since <base>` when `head` is not the run's own commit. With no reservation, or one on a commit whose `.github` differs from that of `head`, `start` reserves the gate itself, waits until that attempt ended and runs it again, unless the tip of `dev` holds another `.github` too: then it starts nothing and names the newer push that starts the gate, one whose short set passed or whose round still runs, and the job ends red when none is left. It also starts nothing while an unfinished gate run grades a newer commit whose short set passed, so an older push that runs again takes no waiting place; a gate of an unproven commit holds no start back. `test.yml`'s `admission` job refuses a run on `dev` that `tcc-main-ci[bot]` did not start or whose attempt it did not trigger, one that names no `head`, one whose `base` is not a full 40 character commit or equals the graded commit, and a `head` that is not a full commit in the history of `dev` with the run's own `.github`. Every job that reads `head` waits for `admission` and is skipped when it refuses. The lab grades the commit the run names, so for the gates it decides the verdict job reads the lab's checks of that commit against the run's base; a missing check, or one on another commit or base, fails the gate. That gate run holds the full suite: writer-lock, brain-smoke, ledger-load and helm-kind besides, and everything the short set ran, plus `lint`, `lint-actions`, Semgrep, test count, mutation and, when the lab is on, the lab verdict. `type-gate-tree`, `tick-scale`, `feature-suite`, `writer-lock`, `brain-smoke`, `ledger-load` and `helm-kind` each skip through an input key when they already passed for the same declared inputs.

## When promotion runs

The release runs in a workflow run of its own, `.github/workflows/promote.yml`, titled `Release of <commit> from gate <run id>`, so the next gate starts once the grading ends and not once the release does. The `promote` job in `.github/workflows/test.yml` (`release start`) starts it with `python -m scripts.ci_gate_dispatch start-release`, hands it the graded commit and the id of its own gate run, and ends once GitHub lists the release run. It starts no second release while one of the same gate is open or passed. That gate run is the Tests workflow, dispatched on `dev` by the `gate` job of `dev-push.yml` above. The job runs only when all of these hold:

| Condition | Source |
|---|---|
| The event is `workflow_dispatch` and the ref is `refs/heads/dev` | job `if` in `test.yml`, repeated in `promote.yml` and `promote.cjs` |
| `Gate — Required` succeeded; it has no mutation job among its needs | `needs.gate-required.result == 'success'`; surviving mutants hold no release ([Beside the release](mutation-gate.md#beside-the-release)) |
| Ledger comparison with the released revision succeeded | `needs.ledger-equivalence.result == 'success'`; see [Ledger comparison at promotion](delivery-tiers.md#ledger-comparison-at-promotion) |
| Hierarchy CPU proof succeeded | `needs.hierarchy-cpu.result == 'success'`; see [Hierarchy CPU proof at promotion](delivery-tiers.md#hierarchy-cpu-proof-at-promotion) |
| Whole tree tick pattern matches its allowlist | `needs.tick-pattern-tree.result == 'success'`; `python -m scripts.tick_pattern --tree` fails on any file whose measurement differs from `tests/TICK_PATTERN_ALLOWLIST.json`, drift that pull requests grading only their changed files cannot see. The job takes the dev round's pass on the same commit through its [input key](ci-result-cache.md#slice-6-as-delivered) |
| Whole tree strict typing holds its own baseline | `needs.type-gate-tree.result == 'success'`; `python -m scripts.type_gate --tree` fails on any graded file whose error count rises past its entry in `tests/TYPE_BASELINE.json`, growth two or more imports away from a pull request's changed files that the `type-gate` job's direct-importers scope cannot see. `type-gate-tree` also runs on a `workflow_dispatch` whose `admission` job succeeded, so a planted fault can prove the job red before it merges, but `promotion-ready` and `promote` still gate on it only on the gate's `workflow_dispatch` run on `dev` |
| Power cut gate succeeded | `needs.power-cut.result == 'success'`; see [Power cut gate at promotion](delivery-tiers.md#power-cut-gate-at-promotion) |
| Power cut played whole succeeded | `needs.power-cut-whole.result == 'success'`; see [Power cut gate at promotion](delivery-tiers.md#power-cut-gate-at-promotion) |
| Tick scale gate succeeded | `needs.tick-scale.result == 'success'`; see [Tick scale gate at promotion](delivery-tiers.md#tick-scale-gate-at-promotion) |
| Feature suite succeeded | `needs.feature-suite.result == 'success'`; the reusable `.github/workflows/feature-suite.yml` |
| Every condition above and below held in `promotion-ready` | `needs.promotion-ready.result == 'success'` |
| Sonar produced an analysis | `needs.sonar-after-unit.outputs.analysis != ''`. On a gate run this job is shown as `sonar` and scans once every unit leg has finished; the job with the id `sonar` is shown as `sonar hand off` and scans nothing |
| No dependency failed or was cancelled | `gate-required`, `promotion-ready`, `refresh-durations`, `coverage-baseline`, `flake-budget`, `sonar`, `sonar-after-unit`, `ledger-equivalence`, `hierarchy-cpu`, `power-cut`, `power-cut-whole`, `tick-scale`, `feature-suite`, `tick-pattern-tree` and `type-gate-tree`; `!contains(needs.*.result, 'failure')` and `'cancelled'` |
| The run was not cancelled | `!cancelled()` |

Pull request and merge queue runs never promote; only the gate's dispatched run on `dev` does.

The fresh session check `release-runs-apart` reads the workflow files, plays the start, and passes only while the release has its own run and lock and the gate does not wait for its end.

Every gate joins the single `promotion-dev` concurrency group, with `cancel-in-progress` off: the second and later attempts of a run CI started. A running run always finishes; a newer gate CI starts replaces only what waits behind it, and `start` never puts an older commit in its place. A first attempt and a run started by hand have a group of their own, so they take no waiting place, and a run by hand runs no job on its first attempt, says why in its title with the way through CI, and is refused by `admission` on a later one. A gate of CI that is rerun by hand waits beside the waiting gate, replaces nothing and is refused by `admission`; a rerun of its failed jobs alone skips `admission` and still waits its turn. To start a gate again for one commit, rerun the `Start the gate` job of that commit's Dev push run. It starts a new gate after a red one, and after a green one whose release run did not pass; it starts none while a gate of that commit is unfinished or once one promoted it. A green run promotes the revision it graded even after `dev` has moved on. The promotion job's `release-version` group serializes the writes, and a graded revision that is not ahead of the last promoted one is refused, so an older run never overwrites a newer `main`.

## What a promotion does

The release job runs in the `release` environment, which deploys only from `dev`, with a 40 minute timeout. It holds the `release-version` concurrency group without cancelling, so two version computations never overlap.

1. **Mint an App token.** `actions/create-github-app-token` uses the `TCC_CI_CLIENT_ID` and `TCC_CI_APP_PRIVATE_KEY` secrets, scoped to this repository with metadata, actions, checks and statuses read and contents, pull requests and workflows write. The token cannot post a commit status or a check run.
   Before anything else `promote.cjs`, checked out from the release run's own commit and never from `head`, refuses a release run that CI did not start, then reads the gate run it was given. A rerun of a release CI started counts as started by CI. The gate run must be a run of `test.yml` on `dev` of this repository, dispatched by CI, whose title or commit names `head`, and its `Promotion ready` job must have passed. Then it checks `head`: a full commit in the history of `dev`, the same `.github` as the commit of the gate run, a `Short set` job that ended green in a push run of `dev-push.yml` on it, and ahead of the revision `main` names, or that revision itself on a rerun. Anything else fails the step with nothing written. From there the graded revision is `head`. A newer green run counts for the head its title names, under the same checks.
2. **Compare trees.** When `main` already carries the graded tree, no pull request is made and the job goes straight to release. When the `main` commit message names an earlier graded revision (`Graded dev revision: <sha>`), the graded revision must descend from it on `dev`. A revision that is that revision, an ancestor of it or diverged from it ends superseded: the step sets the `superseded` output to the revision `main` names, writes a `Promotion superseded` summary, and merges, tags and releases nothing, so a rerun of an old run never rolls `main` back. The check needs that line on the current `main` commit, which every promotion made by this job writes; a `main` commit without it skips the check.
3. **Snapshot the graded tree on `main`.** The pull request never uses `dev` as its head, because `dev` keeps moving, and never the graded commit itself: each squash promotion puts a commit on `main` that `dev` does not contain, so a later `dev` commit would conflict with it on every file changed again. The head is a snapshot branch `promotion/<graded sha>` holding one commit whose tree is the graded tree and whose only parent is the current `main`. The job always reads the snapshot from that branch; it creates the commit and branch only when the branch is missing and no promotion pull request from it is open. The job fails with `Promotion snapshot is not the graded tree on main` when the snapshot commit has another tree or any parents other than exactly the current `main`.
4. **Open or reuse the pull request.** An open pull request from the snapshot branch into `main` is reused; otherwise one is created titled `Promote green dev to main`, whose body names the graded revision and links the Tests run. The job fails when the pull request head is not the snapshot commit, its head repository is not this repository, or its base is not `main`.
5. **Wait for mergeability.** Every five seconds, for up to 30 minutes, it reads the pull request. It fails when the pull request head moved away from the snapshot commit or GitHub reports conflicts. It proceeds once four things hold: the jobs of the graded run passed, the CI lab's `Gate — Required` check run on the snapshot succeeded, every context the `main` ruleset requires on the snapshot has passed, and GitHub reports the pull request mergeable and `clean` or `unstable`. See [Who posts the required gate](#who-posts-the-required-gate). GitHub reports `unstable` when only a check the ruleset does not require failed or is pending on the snapshot, for example a cancelled Branch workflow lanes `grade` check. The step never reads the checks or commit statuses of the `dev` commit, so a red or running check of a dispatched run or another workflow there never holds the release. Until the graded run has passed, each read fails the step at once with `Graded run jobs did not pass: <job> <conclusion>` when a job of the graded run, its own or a newer green run it picked, other than the exempt side jobs already ended neither success nor skipped, because such a job never settles and the wait could only time out. The exempt side jobs are the `EXEMPT` list of `promote.cjs`: `mutation-start`, which starts the mutation run whose survivors are worked off beside a release ([Beside the release](mutation-gate.md#beside-the-release)), and `test-summary`. They sit outside the `promotion-ready` needs, so their state never holds or fails a promotion; every other need of `Gate — Required` holds it by its own name. `tests/contracts/promotion/test_workflow.py` fails when a job of `test.yml` is neither in the `promotion-ready` needs, directly or through another job, nor on that list.
6. **Squash merge.** It reads `main` again first. When `main` moved during the wait, the step 2 check runs on the new head: a promotion of a revision the graded revision does not descend from closes this run's pull request, deletes its snapshot branch and ends the run superseded, and any other move, including a promotion of an older revision it does descend from, fails it with `Promotion snapshot is stale, main moved during the wait`, because the snapshot's parent is no longer `main`. It then merges with `merge_method: squash`, `sha` set to the snapshot commit and a commit message naming the graded revision and the Tests run, so GitHub refuses the merge if the head changed. `main` keeps linear history, as the `main-prod-lockdown` ruleset requires.
7. **Verify the tree.** The new `main` commit must carry the same tree as the graded `dev` commit; otherwise the job fails. The squash creates a new commit id, so tree equality is the identity check, not commit equality.
8. **Delete the snapshot.** The `promotion/<graded sha>` branch is deleted; a branch GitHub already removed is accepted.
9. **Compute the version.** It checks out the promoted `main` commit and runs `scripts/ci_release.sh version` with `BUMP=patch` and `REUSE_TREE=true`. When a stable `vX.Y.Z` tag already points at the same tree, that version is reused and no new tag is made. Otherwise the next patch version follows the latest stable tag.
10. **Tag and verify.** For a new version, `ci_release.sh tag` tags the promoted `main` commit `vX.Y.Z`, and `ci_release.sh verify` builds the wheel and checks its metadata version equals `X.Y.Z` (setuptools-scm derives the package version from the tag). The tag is then pushed.
11. **Release.** Unless the release already exists, `ci_release.sh notes` assembles every `changelog.d/` fragment added since the previous stable tag into one section per Keep a Changelog heading, and `gh release create vX.Y.Z --title vX.Y.Z --notes-file <assembled notes> --generate-notes --latest --verify-tag` creates the GitHub release with those entries ahead of the generated pull request list. Notes over 120000 characters are cut to whole entries, since GitHub refuses a release body over 125000: the oldest Added and Fixed entries go first, and a last line gives the number left out and links the comparison of the two tags. The step also warns in the job about each of the newest 100 earlier stable tags of `main` that has no GitHub release. The Changelog workflow later adds the change explanations under the same limit, by the same cut in `scripts/ci_release_notes.py`: the oldest explanations are left out first, and all of them stand in `RELEASES.md` on the `changelog` branch.
12. **Close abandoned attempts.** The last step runs after any promotion outcome except cancellation, with the same App token. Every open pull request into `main` that the App opened from `promotion/<graded sha>` in this repository, whose graded revision is an ancestor of the revision this run graded, gets a comment naming the superseding revision and run, is closed, and loses its snapshot branch while that branch still points at the pull request head. The current attempt, newer or diverged attempts, other authors, forks and other branches stay open. The step stops examining pull requests after three minutes so the 40 minute job timeout holds, and the summary names how many it left for the next run. The job summary lists each outcome; any failure fails the step after the other pull requests are handled, and the release steps before it have already run.

The job summary records the graded `dev` commit, the promoted `main` commit and the tree. The `promote` step outputs `graded`, `main` and, when it merged, `pull-request`, or `graded` and `superseded` when it ended superseded; the release steps read `main`.

Promotion never publishes to PyPI and never dispatches another workflow. PyPI publication stays the operator's `publish-pypi.yml` run from `main`, with the `pypi` environment reviewer.

## Who posts the required gate

`main` requires `Gate — Required` from the `tcc-main-ci` App, `integration_id` 5243008. The CI lab is its one producer: `lab.gate_required: true` in `delivery.yaml` makes the lab post its required check under that name on the promotion pull request, as [CI lab service contract](ci-lab.md) describes. `promote.cjs` only reads it and posts nothing; the summary of its job names the exempt jobs that are red or unfinished beside the release.

| Lab check runs on the snapshot | What the promotion does |
|---|---|
| `Gate — Required` queued or in progress, or none yet | Waits, up to the 30 minute limit |
| `Gate — Required` completed `success` | Merges once the other conditions of step 5 hold |
| `Gate — Required` completed with anything else, `neutral` and `skipped` included, which GitHub itself would accept | Fails at once, naming the conclusion and the check run |
| No `Gate — Required`, but a completed `lab-shadow/required` | Fails at once: the lab could not expand the head, or did not take it as a promotion |
| A check run of that name from another App | Ignored |

`python -m scripts.ci_wiring` counts the producers and is red unless there is exactly one. It counts the lab when the flag is set, and `promote.yml` and each file under `.github/scripts` that names the gate and posts a commit status or a check run. `gate-protected.yml`, the tamper guard, and `gate-required.yml` still post their own `Gate — Required` status on pull request heads with the Actions App, which `main` does not accept, so they are not counted. The count reads the flag and the files; it does not prove that the lab posted.

The flag and the script are read from the promoted `dev` revision, so one push that reverts both gives the gate back to `promote.cjs` when the lab is down. That push is one commit, the way back: the revert of the commit titled `feat: the CI lab is the one producer of Gate — Required at the gate to main`, which holds the flag, the script, the token permissions and their tests together; `git log --grep 'one producer of Gate — Required' origin/dev` names it. A gate that failed on a snapshot is not graded again; the next gate run on `dev` opens a new snapshot.

The lab reads every need in `lab.left_to_gate_run`, but for the recovery jobs `unit-lost` and `unit-rerun`, from the gate run that graded the same `dev` revision and lists the results in its check under `GitHub gate results`. The gate stays in progress while one of them is unfinished and ends `failure` when one is missing, cancelled, failed or skipped, except a `helm-kind` that is skipped beside a green `kind-due`, which the gate run's own `Gate — Required` lets pass. A read that failed is no result: the gate stays in progress, the lab reads the run again fifteen seconds later at the earliest and the scheduler's log names the error. When GitHub names a rate limit, the lab asks for no gate run of that repository until the limit is over. The lab does not count how often it tries again; the promotion itself gives up after its thirty minute wait. The check also says that mutation is not graded there, only in a run of its own.

With `lab.whole_grade_required: true` in the promoted `delivery.yaml` the gate also needs the lab's whole grade of the promoted `dev` revision, its unit suite included: the grade of the push to `dev`, not the gate grade of the same revision. The gate stays in progress while that grade runs or the lab holds none, and its text says so at once, with the revision and the grade. A whole grade whose required check ended success lets the gate follow its other needs; one that ended otherwise ends the gate `failure`. Of several whole grades of the revision a green one counts first, then one that still runs, then one that ended red. GitHub's gate run stays a need beside it, so the flag can hold a release back and never let one through. The way back is the revert of the commit that set the flag; the scheduler keeps reading it from each promoted revision.

The lab grades the snapshot with the workflow `main` holds, its parent, and only its groups in `lab.authoritative`, lint, type gate and test count, decide the gate. `lab.left_to_gate_run` names every other gate need with a reason; the lab refuses the required name if a need of either the base or head workflow is neither authoritative nor listed. A regression keeps this map equal to the current gate needs minus the authoritative groups. The lab leaves these jobs, the rule scan with the steps that need the network included, to the gate run and names each in the text of its check; the gate run's own `semgrep` jobs cover the rule scan, and `promotion-ready` needs them. A check step repaired on `dev` therefore still fails the promotion that carries the repair, when the lab cannot run the step as `main` has it; put the gate back on `promote.cjs` for that one promotion.

## Merge step time

The `Squash the graded tree snapshot into main` step runs `promote.cjs`, so it covers steps 2 to 8 of the list above: snapshot, pull request, the mergeability wait, the squash, the tree check and the branch delete. Its time is the step 5 wait plus the API calls of the other steps; the command below reports only the step total.

Pushing a `promotion/**` branch runs no mutation: the promotion head's changes were already mutation graded on their pull requests. Other workflows can still run on that push when their path filters match; on the snapshot of v2.17.2 they were `grade` (Branch workflow lanes) and two `measure` checks (Startup stages, Worker resources).

Besides picking the newest green Tests run, the step reads only the jobs of the Tests run it grades and the snapshot pull request with its lab check runs and required contexts. A slow or red non-gate workflow on the `dev` commit, such as the Worker hive pod `kind` job or a dispatched Ledger server load run, never holds the merge, even when a check that the `main` ruleset does not require leaves the snapshot `unstable`.

Measured on promotion runs of the Tests workflow, check times from the commits API and merge times from the pulls API:

| Run | Mutation wait on the promotion head | Step seconds | Last check before the merge | Release |
|---|---|---|---|---|
| [38950625810](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/38950625810) | yes | 172 | `mutation` on the promotion head, 19:05:12Z; merged 19:05:17Z | v2.17.1 |
| [39043823157](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39043823157) | no | 241 | Worker hive pod `publish` (run [39043823047](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39043823047)) on the graded commit, 15:21:01Z; merged 15:21:09Z | v2.17.2 |
| [39044572864](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39044572864) | no | 15 | `Gate — Required` on the graded commit, 15:28:25Z; merged 15:28:47Z | v2.17.3 |

Only one promotion before the change ran this step, so there is one baseline. In all three runs the `Tag and verify the promoted package` and `Create the release with generated notes` steps succeeded, and the promoted `main` commit carries the graded tree. The 241 s run used nearly the whole four minute wait: the step started at 15:17:11Z and `publish` completed 230 s later. A graded commit whose slowest non-gate workflow outlasts the wait fails the promotion with nothing merged.

Measure the step on a promotion run:

```bash
R=The-Cloud-Clockwork/agentihooks
gh run list -R "$R" -w promote.yml -e workflow_dispatch -b dev -L 5                # pick a run id
RUN=<release run id on dev>
gh api --paginate "repos/$R/actions/runs/$RUN/jobs?per_page=100" --jq '
  .jobs[] | select(.name == "promote") | .steps[]
  | select((.name | startswith("Squash the graded")) or (.name | test("Tag and verify|Create the release")))
  | {name, conclusion, seconds: ((.completed_at | fromdate) - (.started_at | fromdate))}'
```

Promotions before [#3668](https://github.com/the-cloud-clockwork/agentihooks/pull/3668) name the step `Squash the graded dev head into main`; the `startswith` match reads both names. List what the step waited on from the check times of the graded commit:

```bash
R=The-Cloud-Clockwork/agentihooks
GRADED=<head sha of the run>
gh api --paginate "repos/$R/commits/$GRADED/check-runs?per_page=100" \
  --jq '.check_runs[] | [.completed_at, .name] | @tsv' | sort | tail -5
```

Checks completing after the promotion pull request's `merged_at`, such as the release job itself, played no part; the last line before `merged_at` is the check that held the merge. Check the tree identity with the commands under [Checking a promotion](#checking-a-promotion).

## Reruns and repeats

A rerun after a partial failure is safe:

- `main` already on the graded tree skips the snapshot, pull request and merge.
- An open promotion pull request from the snapshot branch is reused, and a snapshot branch left on the graded tree over the current `main` is reused.
- A stable tag on that tree is reused (`existing=true`), so the tag step is skipped.
- A release that already exists is not recreated.

A rerun after another promotion moved `main` ends superseded before any snapshot or write; a promotion pull request it opened earlier stays open until a newer promotion run closes it as abandoned.

## When nothing is promoted

| Situation | Outcome |
|---|---|
| `Gate — Required` or any promotion dependency is red or cancelled | The `promote` job is skipped and no release run starts. `main` stays on the last promoted head; `dev` keeps merging. |
| Sonar refuses the run's analysis as older than the last known one | `sonar-after-unit` ends green with a notice and no analysis, so `Promotion ready` and `promote` are skipped; nothing is merged or tagged. Rerun `Start the gate` of that commit's Dev push run to grade it again. |
| A newer gate run was dispatched while one was pending | The pending run is replaced and never runs; the running run still finishes and promotes its own revision when green. |
| The snapshot commit has another tree or parents other than exactly the current `main`, or the pull request conflicts or its head differs from the snapshot commit, or it is not mergeable and `clean` or `unstable` within 30 minutes | The job fails and nothing is merged or tagged. |
| The graded revision does not descend from the revision `main` names, at the start or after the mergeability wait | The run ends superseded with a green job; nothing is merged or tagged. |
| `main` moved during the wait to a commit naming no graded revision or one the graded revision descends from | The job fails before merging and nothing is tagged. |
| The lab's `Gate — Required` ends other than `success`, or the lab grades the snapshot without it | The job fails at once and nothing is merged or tagged. |
| GitHub refuses the merge | The job fails before tagging. |
| The promoted tree differs | The job fails before tagging; `main` has already advanced to the merged commit and the snapshot branch is kept for inspection. A rerun of that revision is refused, because `main` already names it. |

A red promotion produces one fixer task per failing job under the [delivery tiers rule](delivery-tiers.md#rules); the fix is pushed straight to `dev`, and the next green gate run promotes it. That run closes the fixer when [a test pins the failure](../pillars/swarm.md#held-causes-and-the-green-run); an open fixer holds no release. When several swarms watch the repository, one of them owns that intake; see [promotion fixer intake](../pillars/swarm.md#promotion-fixer-intake).

Shared failed tests and infrastructure incidents remain diagnostic classifications. They neither split one job into several fixers nor remove another job's fixer. A repeated held job cause retains its existing owner. This preserves the original fixer count; the verified later words about fast development landing replace no part of that count. Current development branch rules have no merge queue or pull request tier, and this intake reconciliation adds neither.

## Controller intake without git

The swarm controller checks promotion failures during its tick. Its repository
lookup works in the controller image even when that image has no `git`
executable. This keeps promotion fixer intake running; it does not change the
checks required to release. See [promotion fixer intake](../pillars/swarm.md#promotion-fixer-intake)
for owner election, duplicate suppression and handover.

Repository identity is selected automatically:

| Lookup result | Identity used for intake ownership |
|---|---|
| `git rev-parse --path-format=absolute --git-common-dir` succeeds | The resolved git common directory; a primary checkout and its worktrees share ownership |
| Starting `git` raises `FileNotFoundError` | The resolved checkout path |
| `git` exits with a nonzero status, including outside a repository | The resolved checkout path |

The owner record hashes that identity. No flag enables the fallback and no git
installation is required for this lookup. `AGENTIHOOKS_SWARM_KEY_PREFIX` changes
the Redis key prefix, as described in [choosing the owner](../pillars/swarm.md#choosing-the-owner);
it does not choose the repository identity. For example, two linked swarms
using `/workspace/agentihooks` still elect one intake owner without git. Two
different checkout paths do not share that fallback identity, even when they
are worktrees of the same repository. Keep linked watchers on the same resolved
checkout path when git is unavailable.

### Diagnose a missing git controller crash

The failure repaired by [pull request 4380](https://github.com/the-cloud-clockwork/agentihooks/pull/4380)
was a controller crash loop ending in `FileNotFoundError` for `git`, reached
through `promotion_watch.refresh`, promotion owner intake and
`promotion_owner.repository`. Before that repair, the missing executable escaped
the repository lookup instead of using the checkout path.

Inspect the failed CI job and compare it with a later dev push after the repair:

```bash
R=The-Cloud-Clockwork/agentihooks
BEFORE=39092038586
AFTER=39098125691
gh run view "$BEFORE" -R "$R" --log-failed
gh api "repos/$R/actions/runs/$AFTER/jobs?filter=latest" --paginate \
  --jq '.jobs[] | select(.name == "helm-kind / kind") | {name, conclusion, html_url}'
```

These are the delivered repair's evidence runs; substitute the failing run and
a later run containing your repair when diagnosing a new failure. A skipped or
cancelled job does not prove recovery. If the same stack trace recurs, check
whether the controller image includes the repair. Deliver any further fix
through code and CI; changing a running container does not repair its image.

The original dev push [39092038586](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39092038586)
failed with the missing git error. The repair's [green regression run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39094909940)
passed 23 tests, including resolved path fallback and a linked watched swarm and
Doctor retaining one fixer without git on `PATH`. Its [mutation run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39094879605)
killed all 24 mutants. After merge, [helm-kind / kind in dev push 39098125691](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39098125691/job/117589554915)
succeeded. That job proves the missing git recovery; it does not establish that
every check in that push passed or that a release was promoted.

## Checking a promotion

```bash
R=The-Cloud-Clockwork/agentihooks
GRADED=<head sha of the green gate run>
gh run list -R "$R" -w Tests -e workflow_dispatch -b dev -L 5                       # gate runs
git fetch origin main dev                                                           # refresh both heads
git rev-parse 'origin/main^{tree}' "$GRADED^{tree}"                                 # equal after promoting the graded commit $GRADED
gh release list -R "$R" -L 3                                                        # newest release
gh pr list -R "$R" --base main --state all -S 'Promote green dev to main' -L 3     # promotion pull requests
```

Immediately after a green gate run promotes, `main` carries the graded `dev` tree, a patch tag points at that tree (a new one on the promoted `main` commit, or the existing tag reused) and a GitHub release with generated notes exists for it. A later promotion moves `main` past it.

## Configuration

| Setting | Where | Purpose |
|---|---|---|
| `TCC_CI_CLIENT_ID`, `TCC_CI_APP_PRIVATE_KEY` | repository secrets, read by `promote.yml` | Mint the App token that creates and deletes the snapshot branch, opens and merges the promotion pull request, pushes the tag and creates the release |
| `release` environment | `.github/environments/release.json` | Deployment only from `dev`; the promotion job uses it |
| `version-tags.json` ruleset | `.github/rulesets/` | A `v*` tag cannot be moved, force pushed or deleted |
| `main-prod-lockdown` ruleset | `.github/rulesets/` | `main` needs a pull request, linear history and `Gate — Required` from the `tcc-main-ci` App on the snapshot; the squash merge and the grade status satisfy them |
| `promote` budget | `scripts/ci_budget` | Ten minute reporting budget; the job timeout is 40 minutes |

The environment and ruleset payloads and how to apply them are in `.github/rulesets/README.md`.
