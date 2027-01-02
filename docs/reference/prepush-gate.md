---
title: Pre push gate
parent: Reference
nav_order: 44
---

# Pre push gate

`python -m scripts.ci_prepush` runs the cheap CI gates on the committed `HEAD`
before a push, in this order: `ruff check`, `ruff format --check`, the FastMCP source rules
and the test memory room rule (both only where `pyproject.toml` names the project `agentihooks`), the size
and complexity grader, the Python comment gate, the changelog fragment
check, the gate lint stage, for a push that adds a Python file the
[untested modules stage](#untested-modules-stage), for a push that adds or removes a
coordination module, removes a Python file or changes a contributor page, the [module groups page stage](#module-groups-page-stage), for a push that
changes a file the list of allowed dead code counts, the [dead code list stage](#dead-code-list-stage), for a push that
changes a module under `hooks` or `scripts`, the [patched names stage](#patched-names-stage), for a
push that touches a public page, the [public page words stage](#public-page-words-stage), for a push that adds or
changes a test file, the [wall clock markers stage](#wall-clock-markers-stage), for a push that changes the
protected executor or what renders it, the [runner policy stage](#runner-policy-stage) and, for a push that adds or
changes a Python file, the [MCP SDK in tests stage](#mcp-sdk-in-tests-stage). The strict type gate and the touched tests run only with
`AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN=true`; CI grades types on every pull request
and over the whole tree at promotion. `agentihooks swarm <id> publish` runs it after its
commit with `--branch` set to the branch it pushes and, until `dev` holds the
branch's own fragment, `--require-fragment`,
and pushes only when it passes. The size stage
grades the files the branch changes against the allowlist
and grader at the merge base of the branch and its base, so a unit the branch
never touched does not fail the push after `dev` shrinks or removes that
unit's allowlist entry.

## Usage

Commit first; the gate grades `HEAD` and refuses a dirty tree:

```bash
V=~/dev/tcc-ecosystem/.venv/bin
$V/python -m scripts.ci_prepush
```

```text
ci_prepush: ruff check
ci_prepush: ruff check took 0.17s
ci_prepush: ruff format
ci_prepush: ruff format took 0.13s
ci_prepush: size limits
0 units over a limit, 70 on the base allowlist, 0 errors
ci_prepush: size limits took 0.85s
ci_prepush: Python comments
ci_prepush: Python comments took 1.71s
ci_prepush: changelog fragments
Changelog fragments: 1 added, 0 problems
ci_prepush: changelog fragments took 0.58s
ci_prepush: gate lint
design rules: 0 errors in 6 pushed files
swallowed exceptions: 0 errors in 6 pushed files
line limits: 0 errors in 6 pushed files
ci_prepush: gate lint took 0.72s
ci_prepush: the gate took 17.05s
ci_prepush: every cheap gate passed on 1a2b3c4d5e6f; push it.
```

Each `took` line gives the wall seconds of the stage above it, read from a
monotonic clock; `the gate took` is the whole run, before the final line.

A pass writes the graded commit to `ci_prepush` in the repository's git
directory. A failure names the failed stages:

```text
ci_prepush: size limits failed; fix them, commit and run again before pushing.
```

| Flag | Default | Effect |
|---|---|---|
| `--base REF` | `origin/dev` | The branch the push targets. With the default the gate first runs `git fetch --no-tags origin dev main`, or `dev` alone where the origin holds no `main`; any other ref is used as it stands locally. |
| `--branch NAME` | the tracked remote branch, else the checked out branch | The branch the push writes, which the changelog fragment stage names the fragment after. |
| `--landing` | off | The caller has just fetched and rebased, as `agentihooks swarm <id> land` does: skip the fetch and grade only what can have changed since the last green head. See [Landing check](#landing-check). |
| `--require-fragment` | off | The changelog fragment stage also refuses a branch that adds no `changelog.d/<branch>.md`, as the pull request run does. Without the option it does so once a pull request is open from the branch. |

Every environment variable whose name contains `REDIS`, and
`GITHUB_EVENT_NAME`, is removed from the gate commands' environment, so the
gate grades the same way inside a GitHub Actions job. With
`--require-fragment`, or without it once a pull request is open from the
branch, the changelog fragment stage alone runs with
`GITHUB_EVENT_NAME=pull_request`, which turns on the check's required rule.
Local tests run only when
`AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN=true`; see
[Local test guard](local-test-guard.md). `--refresh-types` starts the type
checker, so without that setting it exits 1 and names the type proof in GitHub.

With that setting on, the strict types stage runs `python -m scripts.type_env`, which hands the type
gate `AGENTIHOOKS_TYPE_WORKERS`: the gate's own checker count, sized from the
allowed CPUs minus the one minute load and capped at four, raised to at least
two and never above the CPUs the process may use, its allowed CPUs bounded by
the cgroup CPU quota. A loaded host checks two runs at once instead of one after
another; a process allowed one CPU keeps one. Each checker holds about 1.4 GB at
its peak. A caller that exports `AGENTIHOOKS_TYPE_WORKERS` keeps its own count,
for example `1` on a host short of memory.

## Landing check

A pass also writes the graded commit and its merge base to `ci_prepush.graded` beside the stamp. With `--landing` the
gate reads that record and lists the files that differ between the recorded head and `HEAD`, and between the recorded
merge base and the new one. Then:

- when one of those files is one the branch changes, the whole check runs;
- otherwise a stage in the table below is left out, and its last green result stands, unless the condition beside it asks
  for it;
- every other stage always runs, since it reads more of the tree than the pushed files or takes about a tenth of a second.

| Stage | Runs again when |
|---|---|
| size limits | the branch changes `tests/SIZE_ALLOWLIST.json` |
| Python comments | one of those files is gone, or the branch changes `tests/COMMENT_FREE_PATHS.json` |
| changelog fragments | `scripts/ci_changelog_fragments.py` is one of those files, or the branch adds anything under `changelog.d` but the fragment named after it |
| changed feature entries | one of those files is gone, is `feature-map.json`, a module of its validator or a Semgrep rule, or is named by an entry the branch changes |

The check names what it left out:

```text
ci_prepush: left out, green since the last check: Python comments, changelog fragments, size limits
```

All of them also run when no record exists, or when one of those files is under `scripts/ci_prepush/` or is
`scripts/size_limits.py`, `scripts/no_comments.py` or one of the two lists. A pass that skipped the changelog fragment
stage, on no branch or with no `changelog.d` at the merge base, removes the record. Only `land` passes `--landing`; `publish` and
a check by hand run every stage.

On the workstation on 24 December, at a load of 11 to 14, a landing by hand took a 2.1 second fetch, a 0.1 second
rebase, a 13 second check and a 3 second push, while `dev` took a push every 50 seconds at the median.

## Push spacing

The push guard also refuses a passed `git push` to a branch whose last push
from this clone is younger than `AGENTIHOOKS_PUSH_SPACING_S` seconds (default
300; `0` turns it off), in every repository it guards. A push to `dev` is never
spaced: it cancels no run, and the next push always goes. A push without force
whose commit the remote branch already holds, as after the stop hook pushed it,
is not spaced either, unless its command runs something else before it. The time
comes from the `update by push` entries in the remote tracking reflog of the remote the push
names, or of `@{push}` for a bare `git push`, so the check costs no GitHub
call. Over the 24 hours to 2026-10-24T23:28Z measured on issue 6909, successful
pull request Tests runs took 4.6 minutes at the tenth percentile and failed
runs 4.9, so a push inside that window cancels
the run the previous push started. The refusal names the time the push may go;
keep committing and push once, so one run grades every commit. Delete
refspecs, dry runs and `diffcheck/` refspecs are not spaced, and a push to a
URL or path rather than a configured remote is not spaced. A bare `--all`
or `--tags` push spaces the current branch's `@{push}` branch; with a named
remote it spaces the current branch on that remote.

## Feature marker stage

When the repository holds `feature-map.json` and `scripts/feature_map.py` and
the branch added, changed, renamed or deleted at least one test file since its
merge base with the base (a `.py` file under `tests/` named `test_*.py` or
`*_test.py`), the gate adds a `feature markers` stage after the lint steps:

```bash
python -m scripts.feature_map --root <repo root> --files <changed test files>
```

It gives the full feature map validator's marker and test verdicts for those
files, reading only them and the map: a `@pytest.mark.feature` id that is not a
quoted, nonempty string, a marker on a class, a marked test no feature entry
lists, an entry test gone from its file (renamed or deleted files included) or
carrying another marker, and a mapped test that is skipped, xfailed or returns
early. The checks on the entries themselves belong to the
[changed feature entries stage](#changed-feature-entries-stage). A pass prints
`Feature markers: <n> tests in <m> test files match the feature map`. With no
changed test file the stage is left out of the plan, so it costs nothing.

On the workstation on 3 December,
`python -m scripts.feature_map --root . --files tests/test_feature_map.py`
took 0.14 to 0.15 seconds over three runs, and the gate's stage took 0.12
seconds on two changed test files, against 24 seconds for
`python -m scripts.feature_map --root .`, the full validator CI's lint job
still runs on every pull request.
`test_the_files_option_checks_one_repository_test_file_in_under_a_second` in
`tests/test_feature_map.py` holds the one file check under one second in CI.

| Refusal | Action |
|---|---|
| `<test>: feature marker requires an id` | Write the feature id as a quoted string in the marker, not a constant. |
| `unmapped feature test: [...]` | List the test in its feature entry under `feature-map.d`, or drop the marker. |
| `<feature>: behaviour test requires matching feature marker` | Mark the listed test with that feature's id. |
| `<feature>: missing behaviour test <test>` | Update the entry to the test's new name. |

## Feature rule ownership stage

When a push changes `.semgrep/features`, `feature-map.json` or `feature-map.d`, the gate adds a
`feature rule ownership` stage, including when no test file changes:

```bash
python -m scripts.feature_map --root <repo root> --rule-ownership
```

It reuses the full CI validator's ownership check over all feature rules and map entries. Each rule needs an
entry whose `semgrep_rule` owns it, or a place in the existing `unmapped_rules` list. An unowned rule fails with
`unmapped rule: [...]`; an exclusion for a mapped or deleted rule also fails. The command reads no test files.
It requires both the map and its validator and is left out when neither rules nor map metadata changed.
It runs again on landing, so ownership changes on dev are checked too.

## Changed feature entries stage

When the push touches `feature-map.json` or `feature-map.d`, the gate adds a `changed feature entries` stage. It gives
each entry the push adds or changes since its merge base the entry checks of the full validator: its fields, the
operator's words and date, its rules, its live check and its marked tests. Besides the two maps and the rule files it
reads only the test files those entries name, and it runs whether or not the clone names a release:

```bash
python -m scripts.feature_map --root <repo root> --changed <folder with the map of the merge base>
```

This refusal is no hold. It does not retire by itself, and it stays when the hold of the released feature map stage is
retired. A `Dev push` run checks the entries in the same way, so a broken entry that lands turns that run red.

A feature rule a changed entry lists under `rules` also needs an entry that owns it through `semgrep_rule`, or a place in
`unmapped_rules`; otherwise the stage refuses with `unmapped rule: [...]`.

These faults still reach the full gate, because the stage reads no unchanged entry and not the map as a whole: a feature
duplicate id, a marked test an entry drops or a skipped test it lists in a test file the push does
not change, an incident rule file that cannot be read while no changed entry lists `rules`, an unchanged entry whose rule or
live check the push removes, and, where no release is known, what the comparison below refuses.

| Refusal | Action |
|---|---|
| `<feature>: requires <field>` | Add the field. An entry of origin `operator` needs `operator_words`, `ordered_at`, `ledger_item`, `semgrep_rule` and `live_check`. |
| `<feature>: missing rule <rule>` | Name a rule that exists under `.semgrep/features`, or for `rules` also under `.semgrep-incidents`. |
| `<feature>: missing live check [...]` | Name a command whose target exists in the repository. |
| `<feature>: missing behaviour test <test>` | List a test that exists in a test file. |

## Released feature map stage

When the push touches `feature-map.json` or `feature-map.d`, the gate adds a `released feature map` stage. It compares
the map with the one of the last release, by the two rules lint of the full gate has: an entry whose data did not change
keeps its released bytes, and an entry leaves only with a retired record. It reads the two maps and no test file. A
clone that names no release runs no such stage.

The stage is a hold with the number of the [untested modules stage](#untested-modules-stage), the red `Dev push` runs per
landing, and is judged and left out in the same way. That number is a weak sign here: a fault this comparison finds turns
lint of the full gate red, not a `Dev push` run.

| Refusal | Action |
|---|---|
| `feature map serialization churn in unchanged entries: [...]` | Give the named entries back their bytes of `origin/main`; a script that rewrites the whole map changes how characters such as a dash are written. |
| `removed feature needs a retired record: [...]` | Add a record under `retired`, or bring the entry back. |
| `retired record removed: [...]` | Bring the record back. |

## Frozen gate warning

When the push gives a file listed in `tests/registry/FROZEN_GATES.json` content that the registry on `origin/main` does
not accept, the gate warns and names the file, because the promotion to `main` refuses it and the branch tests do not show
it. It never refuses the push. Put the content back, or announce its blob on `main` first. A checkout without
`origin/main` is not judged.

## Deleted skills stage

When the push deletes or renames a `SKILL.md` in a `skills` folder under `profiles/`, the gate runs a `deleted skills`
check after its stages. It reads the profiles of the linked bundle, shared bundle and user bundle and every linked
profile, and warns of each one that still lists a deleted skill under `disclosure.skills` while no package, bundle or
profile folder in its chain ships it:

```text
::warning::/home/me/bundle/profiles/master/profile.yml still lists the skill fold-tasks, which this push deletes; nearest: handoff; take it out of that profile
deleted skills: 1 linked profiles still list one of fold-tasks
```

It never refuses the push, also when the check itself fails. `agentihooks swarm <id> publish` and `land` show the
warnings of a green check too. Take the name out of each profile it lists; a live launch leaves the skill out until then,
see [Missing skills](progressive-disclosure.md#missing-skills). The check reads the linked checkouts as they stand on
this host, so it says nothing where nothing is linked, as in CI. A skill only a plugin ships does not count.

When repairing these manifests, retain each profile's own mandatory
`otel.agent_class` in `profile.yml`; agentihub packages use `command.yml`:

```yaml
otel:
  agent_class: engineer
```

Use lowercase words joined by dashes; `kind: overlay` declares none. Require
the same declaration in creation, imports and reviews, then validate with
`agentihooks profile classes CHECKOUT`.

## Type proof notice

Use one focused landing proof to run the type and static checks beside the landing regression selection:

```bash
gh workflow run proofs.yml --ref BRANCH -f proof=landing
```

The jobs start in parallel. The final `landing` check requires successful type, dead-code, own-rule and admitted
regression jobs. A green type child cannot stand in for a failed or unfinished landing proof. On a run of `dev` itself
the type job grades the whole tree, since the commit is already there, and the `landing` check does not need it: a task
that changed this job closes on that run. Such a run never counts as the landing or type proof of a branch. The separate
`type-gate` and `tests` choices keep their existing behavior.

The landing gate observes missing landing proofs until 30 December 2026 at 21:00 UTC, recording them without adding a
hold. Its existing type protection remains during observation. After that deadline the same gate asks for the aggregate
landing proof in place of its type proof. Tree matching, static findings and the handling of an unreachable GitHub stay
the same.

`tests/landing-set.txt` contains one regression test file per line. Whoever repairs a test that turned a dev round red
after a landing adds its file. Keep the selection below five minutes in the focused proof; remove the slowest file first
if the selection exceeds that budget. This proof runs no full suite or coverage and adds no review round before landing.

No type check runs on this machine unless [local tests are on](local-test-guard.md), so a push that changes a Python
file is graded by the type proof of its branch in GitHub:

```bash
gh workflow run proofs.yml --ref BRANCH -f proof=type-gate
```

The same run also warns of each [check step the branch drops or
silences](grader-gate-steps.md#check-steps-a-commit-drops-or-silences) without a record.

Two jobs beside it turn the proof red on what only the full gate would refuse later: new dead code in `hooks/` and
`scripts/`, and new findings of our own Semgrep rules. [Type gate on a branch](../ci-timing.md#type-gate-on-a-branch)
says what they grade.

While the stages run, the check asks GitHub once for the last 100 runs of `proofs.yml` and looks for the type proof of
the tree `HEAD` holds; a run of `dev` does not count. A check that passes then prints one line unless that proof is green:

```text
::warning::no type proof of tree 1a2b3c4d5e6f; run it and land on green: gh workflow run proofs.yml --ref BRANCH -f proof=type-gate
```

| First word | Meaning |
|---|---|
| `no` | None of these runs is a type proof of this tree. The first push of a branch always reads this, since the proof runs on the pushed branch. |
| `red` | The newest finished proof of this tree failed; the line links it. |
| `unfinished` | A proof of this tree still runs, one of its two static jobs included, and no green one has finished; the line links it. |
| `earlier` | The branch has a green proof of another tree, as after a rebase on a `dev` that moved; the line links it. |

A check with `--landing` asks for the landing proof instead, and its line reads `landing proof` and `-f proof=landing`.
The line is no hold: the check never refuses the push for it. It says nothing when GitHub does not answer, when the answer is not there two
seconds after the last stage, or when the origin is not on GitHub.

A finding of the two jobs adds a line of its own, `the type proof LINK holds the landing: FILE:LINE: RULE: TEXT`, as
long as `HEAD` holds that file as the proof graded it. `agentihooks swarm <id> land` asks for the proof of the head it
starts from, before its rebase, and refuses the push while such a finding stands. Repair the line, or run the proof again
when a change in another file repaired it. A landing goes when GitHub does not answer.

`land` also refuses the push when the Python `dev` gained since the landed code was last proven touches that code and no
landing proof of the rebased tree is green. A gained file touches a landed one when it is the same file, a module the landed
one imports, or a file that imports the landed one. A package initializer that a file only passes through, as in
`from pkg import module` or `from pkg.module import name`, touches nothing. It does when the file can take a name from it:
`from pkg import NAME`, `from pkg import *`, `import pkg`, `import pkg.module` without `as`, or a module whose name the
initializer binds itself. The refusal names each pair and the commands of the proof. The rebased head goes to a branch of
its own, since no guard lets an agent force its old one:

```text
helper.py touches caller.py
Before you land this tree again, prove it:
git push origin HEAD:refs/heads/BRANCH-1a2b3c4d5e6f
gh workflow run proofs.yml --ref BRANCH-1a2b3c4d5e6f -f proof=landing
```

| Case | What `land` does |
|---|---|
| The proof of the rebased tree still runs, or is red | Links that proof and names no second one. |
| You land again without a green proof, also after you finished a conflicting rebase by hand | Refuses again: the commit of `dev` the code was proven on is kept in `land.stood` in the git folder of the worktree until the landing is through. |
| The proof is green and `dev` gained more that does not touch the landed code | Lands. |
| Only text or unrelated Python came in, or the landing changes no Python | Lands at once. |
| The repository has no `proofs.yml`, or GitHub does not answer | Lands. |

A name that reaches the landed code only through a third file is not seen here; the type gate on `dev` grades it.

Each warned head adds one row to the gate log of the swarm on the machine the check ran on,
`~/.agentihooks/swarm/<id>/gates/log.jsonl`:

```bash
grep '"gate": "landing-proof"' ~/.agentihooks/swarm/<id>/gates/log.jsonl | grep -c '"tool": "landing"'
```

`tool` is `landing` for `agentihooks swarm <id> land` and `push` for any other push. `reason` holds the first word, the
head, the tree, the branch and the link. A landing that starts again because `dev` moved adds a row for each head it
checked, so count the heads that are on `dev`, and compare those with the heads of the red `Dev push` runs.

## How the size stage picks its base

The gate computes `git merge-base <base> HEAD` and copies two files from that
commit into a temporary grading directory:

- `tests/SIZE_ALLOWLIST.json`, the units allowed over a limit and their caps
- `scripts/size_limits.py`, the grader itself

It then runs that grader over the files whose grade the branch can change:

```bash
python -I <grade>/scripts/size_limits.py --base <grade> --head <repo root> --files <files>
```

Those are the files that differ between the merge base and `HEAD`, deleted ones
and the old names of renamed ones included, and the file of every
`tests/SIZE_ALLOWLIST.json` entry the branch adds, edits or drops. A merge base
grader without the `--files` option grades the whole tracked tree.

The grader measures every unit over a limit in those files and compares
each with the merge base allowlist:

- A unit over a limit with no merge base entry fails:
  `<unit> breaks <rule> at <value>; it is not on the base allowlist`.
- A unit above its merge base cap fails:
  `<unit> grew on <rule> from <cap> to <value>`.
- The entries of the branch's own `tests/SIZE_ALLOWLIST.json` for those files must
  equal the measurement, otherwise it fails with
  `tests/SIZE_ALLOWLIST.json differs from the head's measurement; run python -m scripts.size_limits --write`.

A unit the branch did not change measures the same as at the merge base, where
the allowlist recorded it, so it is not read. Reading it was the cost: on a hive
on 24 December, at a load of 14 to 16, the whole tree took 6.1 and 8.1 seconds, of
which parsing 1291 of 5891 Python files was 19 to 20 CPU seconds, and the files of a
push that changes six took 0.8 and 1.0 seconds. A tree whose allowlist already disagrees with
a file nobody touches passes here; the full run on `dev`, which promotion to
`main` needs, grades the whole tree and refuses it. Because the grader also comes from the merge base, a branch cannot
loosen the limits it is graded by.

### Example

1. A branch is cut from `dev` while `scripts/reconcile.py::reconcile_unit` is 340
   lines and allowlisted at 340.
2. `dev` then shrinks that function to 280 lines and removes its allowlist
   entry.
3. The branch changes only `scripts/beta.py` and runs the gate.

Before
[PR #4770](https://github.com/the-cloud-clockwork/agentihooks/pull/4770), the gate
read the allowlist from current `origin/dev`, so the branch's older 340 line
copy failed with
`scripts/reconcile.py::reconcile_unit breaks function-lines at 340; it is not on the base allowlist`
and the branch had to merge `dev` to push. The gate now reads the merge base
allowlist, where the entry still reads 340, and the push passes.

## Where real growth is still refused

The pre push gate never sees units `dev` changed after the branch was cut. The
pull request tier of the Tests workflow grades them: it checks out the first
parent of the test merge commit GitHub built for the pull request as the base
and the pull request's merged tree as the head, and runs the grader from the
protected base copy:

```bash
python -m scripts.size_limits --base "$RUNNER_TEMP/base" --head "$GITHUB_WORKSPACE"
```

A branch whose merge with current `dev` grows a unit, or whose own allowlist
file no longer matches that merged tree, fails there. See
[Delivery tiers](delivery-tiers.md) for which tier runs each check.

## How the changelog fragment stage grades a branch

The gate runs `scripts/ci_changelog_fragments.py` from the tip of its base,
as the strict type stage takes its gate: the pull request lint job grades the
merge commit with the `dev` tip copy in its step `Refuse changelog fragments
named off the branch or opening without a section heading`, so a check `dev`
tightened after the branch was cut grades the push too. The fragments it grades
against come from the merge base, checked out alone through a private index,
so fragments `dev` gained or lost since the branch point count as neither
added nor changed:

```bash
python -I <grade>/ci_changelog_fragments.py \
  --base <grade>/fragments-base --head <repo root> --branch <branch>
```

A fragment the branch adds under any name but `changelog.d/<branch>.md`, with
`/` replaced by `-`, fails, and so does a new or changed fragment whose first
line is no level three section heading. With `--require-fragment` a branch
that adds no `changelog.d/<branch>.md` fails too, as the pull request run
refuses it. Without the option such a branch passes until a pull request is
open from it, and then fails the same way instead of having its pull request
run cancelled. The gate learns whether one is open with one GitHub GraphQL
read of the open pull requests whose head is the branch, in the repository the
`origin` remote names, through the swarm's GitHub read path with a 3 second
timeout; with the option it makes no read. A remote outside GitHub counts as
no pull request without a read, and so does a read GitHub cannot answer, which
prints
`ci_prepush: changelog fragments graded as before a pull request; GitHub did not answer: <reason>`.

The branch is the one `--branch` names; `agentihooks swarm <id> publish`
passes the branch it pushes when the worktree's gate declares the options,
with `--require-fragment` until `origin/dev` holds the fragment named after
that branch, so a second publish needs no second fragment, and runs the gate of a branch cut before them
without either. Without the option, as in a run by hand or from
the stop hook, it is the remote branch the checked out branch tracks, which
`agentihooks swarm <id> prepare` sets for a successor whose worktree branch
differs from the pull request branch and `publish` sets with `push -u`, unless
it tracks the base itself; otherwise the checked out branch.

A branch stacked on open work counts that work's fragment as base. Every
`origin` branch the base has not merged is an open dependency, other than the
branch the push names and the remote branch the checkout tracks, which the
branch continues rather than builds on. A fragment the branch adds under a
dependency's name, `changelog.d/<dependency>.md`, joins the base fragments as
the merge base of `HEAD` and that dependency holds it, so a branch cut with
`wt.sh new <name> --from origin/<dependency>` is graded on its own fragment
only, even after the dependency takes more commits.

The stage is left out silently where the base holds no check, as in other
fleet repositories; with
`ci_prepush: changelog fragments skipped; the merge base <commit> holds no changelog.d to grade against.`
where the branch was cut before `changelog.d` existed; and on a detached
`HEAD` with
`ci_prepush: changelog fragments skipped; HEAD is on no branch to name the fragment from.`

## Gate lint stage

The gate to `main` holds the design rules and the swallowed exceptions of
everything since the last release, and the short run of a push to `dev` runs
neither. This stage runs the same two graders, `scripts/design_rules.py` and
`scripts/swallowed_exceptions.py`, with the same allowlist, before the push:

```bash
python -m scripts.ci_prepush.gate_lint --base <grade>/release --head <repo root> <pushed files>
```

It compares with the `Graded dev revision` named in the commit message of
`origin/main`, which the gate fetches together with `dev`, and grades only files
the push changes; errors in other files, and a call contract a pushed class shares
only with a class the push leaves alone, stay with the gate.
It also refuses a push that changes `scripts/swarm/cli.py` and leaves it at its line limit or more, with
`<file> has <count> lines and must stay below <limit>; move the addition into the module it calls`.
The limit is held in `LINE_LIMITS` of `scripts/ci_prepush/gate_lint.py`, where
`test_parser_is_separate_and_cli_has_size_headroom` reads it too.
A check that cannot run prints
`<check> could not run, so only the gate holds them: <reason>` and lets the push
through. The stage is left out silently for a push without Python files and in a
repository without these graders, and with
`ci_prepush: gate lint skipped; origin/main names no released dev revision this clone holds.`
where no release can be read, as in the lint job of a dev push.

## Untested modules stage

The mutation plan of the gate to `main` refuses a changed file that holds a function when no test module matches or
imports it. This stage asks the same function, `untested` in `scripts/ci_mutation/scope.py`, about the Python files the
branch adds, so a new module without a test is refused before the push:

```bash
python -m scripts.ci_prepush.untested --base origin/dev <added Python files>
```

```text
untested modules: 1 errors in 1 added files
::error::scripts/lost.py: not mutated, no matching or importing test modules; add a test module named after it or importing it
```

It compares names and imports and runs no test. It splits into words only the files under `tests` that hold the last
part of the module's name, follows test helpers through the whole `tests` folder only when a helper is among them and no
test module reaches the module itself, and compares only the added files with their old form. A file without functions,
a changed or renamed old module and a file outside `hooks/`, `scripts/` and the CI helpers are not refused. The stage is
left out of a push that adds no Python file.

The stage is a hold with a number: the red `Dev push` runs per landing on `dev` must fall. Only landings whose run was
not cancelled count, and a window with none of them is a missing measurement. A run can be red for any cause, not only an
untested module, so the number is a weak sign. The tick judges the hold 48 hours after it first saw it, against the 48
hours before, and leaves the stage out from then on when the number did not move or was not measured. A hold given
another number starts its 48 hours again. `python -m scripts.swarm.hold_expiry show` prints its record. Where no Redis
answers, the stage runs.

## Module groups page stage

[Coordination module groups](module-groups.md) lists every Python module of nine folders under `scripts`, and its test
turns the dev round red when a module is missing from it, or when any contributor page
[names a Python file or module](module-groups.md#names-on-every-contributor-page) that does not exist. For a push that
adds, removes or moves a module of those folders, removes any Python file or changes a contributor page, this stage
reads the pages with the same functions the test calls, those of `scripts/module_groups.py`:

```bash
python -m scripts.module_groups --base origin/dev
```

```text
module groups page: 2 new faults
::error::scripts/hub/fresh.py stands in no group; correct docs/reference/module-groups.md
::error::docs/extending.md names scripts/lost.py, which does not exist; correct the page, or list a sample name or a name of another repository in tests/DOCS_ABSENT_NAMES.json
```

It grades the committed `HEAD` and names only the faults the merge base does not have, so a module another push left out
does not refuse yours. The stage is left out of every other push and of a repository without the page or
without `scripts/module_groups.py`.

The stage is a hold with the number of the [untested modules stage](#untested-modules-stage), the red `Dev push` runs per
landing, and is judged and left out in the same way.

## Dead code list stage

`tests/DEAD_CODE_ALLOWLIST.json` holds, per file, how many names under `hooks/` and `scripts/` nothing uses. A push that
removes or renames such a name leaves the count too high. This stage refuses it before the push:

```text
dead code list: 1 errors in 1 listed files
::error::scripts/tool.py no longer defines lost, which tests/DEAD_CODE_ALLOWLIST.json still counts; write the list anew and commit it: uv run --no-project --with vulture==2.14 python -m scripts.dead_code --write
```

It measures nothing. It takes the functions and classes each touched file of the list no longer defines and asks whether
any file used them, by the name rule of the measurement: a name in a string or a comment and a plain import are no use.
It compares with the last commit of the branch that changed the list, else with the merge base, so a list written after
the removal passes.

| Not refused | Why |
|---|---|
| A name some file used | The list never counted it. |
| An unused name renamed to another unused one in the same file | The count stays right. |
| A dunder name, or a method of a class with a base | The measurement can hold it for used though no line names it. |

When the command leaves the list as it was, the file gained another unused name in the meantime; delete that name and
write the list again. The measurement itself stays with the [type proof](#type-proof-notice). The stage is left out of a
push that touches no file of the list and of a repository without the list or without
`scripts/ci_prepush/dead_names.py`.

The stage is a hold with the number of the [untested modules stage](#untested-modules-stage), the red `Dev push` runs per
landing, and is judged and left out in the same way.

## Patched names stage

A test that patches a helper by its name in text fails once a push removes or renames that helper, and the type proof
does not see it. This stage refuses the push and names the test:

```text
patched names: 1 errors in 2 changed modules
::error::tests/test_tool.py:9 test_the_tool patches _helper of scripts.tool, which this push takes away; patch a name the module has now
```

It takes the names each changed module under `hooks` and `scripts` had at its top level at the merge base and has no
more: functions, classes, values and imports. It then reads the tests that write one of them in a `patch`,
`patch.object`, `setattr` or `delattr` call and resolves the patched module by the imports of the test. A name joined from
plain text by an f-string or `+` is read as well, and so is one taken from a `for` loop over a literal tuple, list or
set, row by row. It runs no test.

| Not refused | Why |
|---|---|
| The same name patched in another module, also one with the same last name | The push leaves that module alone. |
| A patch with `raising=False` or `create=True` | It allows a missing name. |
| A name found as text anywhere in a module with a `__getattr__` of its own | The module can still answer it. |
| Any name of a module with a star import | The module can still hold it. |
| A built name with a part that is not plain text, or stored again in the loop | The check cannot know the name. |
| A name from a loop that branches | A branch can leave that name out. |

It does not see a name held in a variable, also a loop over one, a name from `parametrize`, a module whose
own last name is split in parts, a module given a second name by an assignment (`gate = intent`) or by another
module that imports it under that name, a member of a class or the built in `setattr`. The stage is left out of a push
that changes no such module and of a repository without `scripts/ci_patched_names.py`.

The stage is a hold with the number of the [untested modules stage](#untested-modules-stage), the red `Dev push` runs per
landing, and is judged and left out in the same way.

## Public page words stage

A refused word in a page or a changelog line turns the dev round red. For a push that adds or changes a file under
`docs`, `evidence` or `changelog.d` or the root `README.md`, this stage runs the [docs sanity scanner](docs-sanity.md)
over those files only. As in the GitHub job, the scanner and the baseline come from the base the branch started from, so
a push cannot raise its own allowance:

```text
changelog.d/eng-one.md:3: lab-name
docs sanity: 1 hit(s), 0 held by the baseline, 0 private keyword(s) loaded
```

Reword the line, commit and run the check again. The private keywords are a GitHub secret, so without
`DOCS_SANITY_KEYWORDS` in the environment only the built in rules run here, and the GitHub check still finds a private
keyword. The stage is left out of a push that touches no such file and where the base holds no scanner or baseline.

A page that loses a held word needs its number in `tests/DOCS_SANITY_BASELINE.json` lowered in the same push, since the
unit suite demands an exact match. The stage compares the pages the push touches, deleted and renamed ones included,
with the baseline of the push and names what to write:

```text
docs/held.md: lab-name: lower 3 to 2
docs/gone.md: remove its entry, no held word is left
```

The stage is a hold with an expiry, as the other stages for one cause: it is retired when red dev runs per landing do
not fall within 48 hours.

## Wall clock markers stage

The lint job of the gate to `main` refuses a test that asserts elapsed seconds without `pytest.mark.wall_clock`. This
stage runs the same check, `scripts/ci_wall_clock.py`, over the Python files under `tests` the branch adds, changes or
renames, so such a test is refused before the push:

```bash
python -m scripts.ci_wall_clock --files <changed test files>
```

```text
Wall clock markers: 1 files, 1 elapsed bounds, 1 problems
::error::tests/new/test_speed.py:6: test_speed requires pytest.mark.wall_clock
```

Mark the test, commit and run the check again. Most files take a few hundredths of a second and the slowest, measured on
27 December, took two seconds; the whole folder takes over a minute. A changed
helper can make a test the push leaves alone need the mark; only the lint job, which still reads the whole folder, finds
that. The stage is left out of a push that adds or changes no Python file under `tests` and of a repository without
`scripts/ci_wall_clock.py`.

The same scan names new fixed limits on `process_time` and its nanosecond variant, even with a
wall clock marker: measure growth between two sizes instead. Comparisons between measured processor durations and
their ratios pass. `KNOWN_PROCESSOR_BOUNDS` lists the five standing limits by file and test name; their tests stay
unchanged. This adds no whole-folder scan to the push check.

The stage is a hold with the number of the [untested modules stage](#untested-modules-stage), the red `Dev push` runs per
landing, and is judged and left out in the same way.

## Runner policy stage

Only the installed protected executor may take its runner from admission. An edit of that workflow its renderer does not
make, such as an `env` block for the whole file, takes that right away and every admitted job is refused. The lint job
of the gate to `main` holds this with `scripts/ci_runner_classes.py`; this stage runs the same check before the push:

```bash
python -m scripts.ci_runner_classes
```

```text
Runner classes: 53 workflows, 219 jobs, 17 problems
::error::protected-execution.yml/execute: only the protected executor job takes its runner from admission
```

Take the edit out and put the setting on the jobs of the other workflows that need it, commit and run the check again.
The check took 0.6 seconds on 29 December. It runs for a push that changes one of these:

| File | Why |
|---|---|
| `.github/workflows/protected-execution.yml` | The installed executor |
| `scripts/ci_executor/`, `scripts/ci_runner_trust.py` | The code that renders it |
| `.github/workflows/trusted-actors.json` | The actors the rendered runner names |

Every other push leaves the stage out, and so does a repository without `scripts/ci_runner_classes.py`.

The stage is a hold with the number of the [untested modules stage](#untested-modules-stage), the red `Dev push` runs per
landing, and is judged and left out in the same way.

## MCP SDK in tests stage

The whole test run refuses a test file that loads the MCP SDK while tests are collected, and a test that loads it
outside the shared `mcp-sdk` worker. This stage asks the same functions, those of `scripts/collection_imports.py`,
before the push. It reads sources and runs no test:

```bash
python -m scripts.ci_prepush.sdk_tests <changed Python files>
```

```text
MCP SDK in tests: 1 files, 1 problems
::error::tests/test_evaluation_reads.py: hooks.serena_router.pool loads the MCP SDK while tests are collected; import it inside the test and mark the test with @pytest.mark.xdist_group("mcp-sdk")
```

It grades these test files:

- those the branch adds, changes or renames;
- those that import a module the branch changes, straight or through a helper file under `tests`, when that module can load the SDK itself. Any other module cannot bring
  the SDK to a test, so the `tests` folder is not read for it.

On 2 January a push of every file under `hooks/mcp` took 2.5 seconds, and one without such a module half a second.

A test that reaches the changed module only through another module of ours is left to the whole test run. The stage is
left out of a push that adds or changes no Python file under `hooks`, `scripts` or `tests` and of a repository without
`scripts/ci_prepush/sdk_tests.py`.

The stage is a hold with the number of the [untested modules stage](#untested-modules-stage), the red `Dev push` runs per
landing, and is judged and left out in the same way.

## Proof with the options of the full gate

A focused proof measures no coverage, and coverage makes the measured code slower: a test judged on processor time can
pass there and fail in the full gate. `gate_options=true` runs the named tests as a unit part of the full gate does:

```bash
gh workflow run proofs.yml --ref BRANCH -f proof=tests -f gate_options=true -f tests=tests/swarm/test_tick_load.py
```

The coverage options and their environment, the recorders, the two reruns, the plugins and the timeouts come from the
unit step of `test.yml`, read by `scripts.ci_test_plugins`, and the worker count from `scripts.ci_cpu_quota` in both.
Only the selection differs: the named tests stand in place of `tests/` and its shard. The log prints them after `Options
of the unit part:`. The input is off by default and acts on `proof=tests` only.

## Fresh session checks proof

Each fresh session check registers in a file of its own in `scripts/feature_checks/registered`. The file is named after
the check, with underscores for dashes, so `lane-cap-at-hub-claim` stands in `lane_cap_at_hub_claim.py`:

```python
from scripts.feature_checks import lane_cap

check = lane_cap.holds
```

The list is read from those files, so nothing else names a new check and two landings that each add one touch no file of
each other. A file whose check cannot be imported fails that one check only.

A registered check runs in `tests/swarm/test_fresh_proof.py` with all the others, and that test needs a stand-in for
whatever a new check reads. No test runs on this machine, so whoever changes a check runs
that test on the branch before landing:

```bash
gh workflow run proofs.yml --ref BRANCH -f proof=tests -f tests=tests/swarm/test_fresh_proof.py
```

A check with `--landing`, as `agentihooks swarm <id> land` runs it, asks GitHub for that run when the landing changes
`scripts/swarm/fresh_proof.py`, `scripts/swarm/fresh_checks.py`, a `scripts/swarm/*_check.py` module or a file under
`scripts/feature_checks`, the registrations included.
Any other landing asks nothing. It reads the last 30 `proofs.yml` runs of the branch and takes the test paths of a run
from its `proof-reports` artifact, which GitHub keeps for 7 days. A run counts when this clone holds its commit, it ran
the whole file, named itself or by its folder, and the commit makes the same change to those files as `HEAD`. The change
is compared without the lines around it, so a rebase on a `dev` that registered another check keeps the proof. A file
already taken by `dev` also keeps the proof when its content still matches. If the branch run list omits the pushed
commit, its check record supplies the missing runs. A red run counts as green for this test when its legs reached every
collected case and none of this test's cases broke, even when another test failed. For older reports without broken
file names, the exact run attempt logs supply the failure summary for the matching leg, with counts checked against
the report. Missing or unreadable GitHub evidence remains a warning.

Four more lists are asked for in the same way. Each is read whole by one test, and a landing that extends one without
the other turns `dev` red:

| What the landing changes | Where it is seen | Test |
|---|---|---|
| A hold on the claim, stop, push or close path | A line that raises, returns a reason, asks one more refusal, adds a check step or registers a hold, in the files `HOLDS` of `scripts/ci_prepush/fresh_checks_proof.py` names | `tests/swarm/test_hold_registry.py` |
| A tick step | `scripts/tick/steps`, the tick catalogue, registry and step modules, or `docs/reference/tick-step-catalogue.md` | `tests/test_docs_tick.py` |
| A locked test | A file `LOCKED` of `scripts/locked_tests.py` names, that module, or `tests/LOCKED_MANIFEST.json` | `tests/test_locked_tests.py` |
| A ledger task field | A line of `scripts/swarm_ledger/ledger_tasks.py` that holds one field name of a list | `tests/swarm_ledger/test_task_state_guard.py` |

Any other edit of those files asks nothing. A hold written in another way is not seen here and is still found on `dev`.
A landing that changes several lists gets one command with every test it still lacks:

```bash
gh workflow run proofs.yml --ref BRANCH -f proof=tests -f tests='tests/swarm/test_hold_registry.py tests/test_docs_tick.py'
```

Without a green run the landing prints the reason and the command. An unproven fresh session test refuses the landing
while its hold is live; the other four lists print a warning:

| Opening words | Action |
|---|---|
| `no green run of <test> on the branch` | Push the branch and run the command. |
| `no green run of <test> yet; <link> has not ended` | Land when that run is green. |
| `red run <link> of <test>` | Repair the check or its stand-in, push and run the command again. |
| `stale run <link> of <test>: it held another change to <list>` | Push the branch and run the command again. |
| `GitHub did not answer whether <tests> ran green: <reason>` | Check `gh auth status` and the network. |

A GitHub that does not answer prints a warning and lets the landing go. A grader failure also lets it go. The fresh
session hold is registered as `_fresh_checks_step`: it retires to a warning if red dev runs per landing do not fall in
48 hours. A refusal writes no passing stamp. Every refusal or warning adds one row to the gate log of the swarm on the
machine it ran on, `~/.agentihooks/swarm/<id>/gates/log.jsonl`, with the branch, the head and the reason:

```bash
grep '"gate": "fresh-checks"' ~/.agentihooks/swarm/<id>/gates/log.jsonl
```

`kind` is `deny` for a refusal and `observe` for a warning. `tool` is `landing` for a check with `--landing`. A landing that starts again because `dev` moved adds a row for each head
it checked, so count the heads that are on `dev`. A check without `--landing` asks nothing: it prints the command and
writes the head to `ci_prepush.owed` beside the stamp, so `land` runs the check again. A typed `git push origin HEAD:dev`
of such a head goes too and adds a row with the tool `typed push`.

## Troubleshooting

| Symptom | Cause | Action |
|---|---|---|
| A `subprocess.CalledProcessError` traceback naming `git merge-base` | The base ref is missing locally or shares no history with `HEAD`. | Run `git fetch origin dev`, or pass a `--base` that exists and shares history with the branch. |
| `<unit> breaks <rule> ... not on the base allowlist` for a unit the branch changed | The branch pushed a unit over a limit. | Split the unit below the limit. The allowlist only shrinks; an entry added on the branch has no effect. |
| The same refusal for a unit the branch never touched | The gate predates pull request 4770, or `scripts/ci_prepush` in the worktree is older than that change. | Merge `dev` into the branch once to take the gate change. |
| `tests/SIZE_ALLOWLIST.json differs from the head's measurement` | The branch shrank or split a listed unit and left its entry. | Run `python -m scripts.size_limits --write`, commit the allowlist and run the gate again. |
| The pre push gate passes but the pull request's size step fails | The merged tree with current `dev` grows a unit or changes the measurement. | Merge `dev` into the branch, fix the named unit or rewrite the allowlist, and push. |
| `::error::changelog.d/<name>.md: a pull request from the branch <branch> adds its fragment as changelog.d/<branch>.md` | The branch adds its fragment under another name, or carries a fragment another branch added. | Rename the fragment to the path the message names, or merge `dev` when the other fragment already merged there. |
| `::error::changelog.d/<name>.md: its first line is no section heading, ...` | The fragment opens without a level three heading. | Open it with `### Added`, `### Changed`, `### Deprecated`, `### Removed`, `### Fixed` or `### Security`. |
| `::error::changelog.d/<branch>.md: a pull request from the branch <branch> adds no fragment at this path` | The gate ran with `--require-fragment`, as `publish` runs it until `dev` holds the branch's fragment, or a pull request is open from the branch, and the branch adds no fragment of its own. | Add `changelog.d/<branch>.md` opening with a section heading, commit and publish again. |
| `ci_prepush: changelog fragments graded as before a pull request; GitHub did not answer: <reason>` | The open pull request read failed or timed out, so the stage did not require the branch's own fragment. | Check `gh auth status` and the network; the pull request run still requires the fragment. |
| `ci_prepush: commit or set aside the tracked changes first; the gates grade HEAD.` | Tracked files are modified but not committed. | Commit them, then run the gate. |
| `ci_prepush: missing gate tool ruff; interpreter: <path>` | The interpreter running the gate has no ruff. | Install the project dependencies into that interpreter. |

## Proof

`test_plan_reads_the_allowlist_and_grader_at_the_merge_base` in
`tests/test_ci_prepush.py` moves the base branch's allowlist and grader after
the work branch is cut and asserts that the gate copies the merge base
versions. Its red run on the old gate:
[39241901786](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39241901786).
Before the change, 16 refusal events across 12 sessions on 19 October named
only units `dev` had removed from its allowlist that day.
