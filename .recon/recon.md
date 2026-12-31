## What will be built

Close the swarm/quick-swarm expert-effort loophole that lets an expert lineage run at
effort `max`. Today `scripts/swarm/expert_launch.EFFORTS = ("high", "xhigh", "max")` is
the one carve-out from the operator's "nobody runs at max" rule, which every other lane
already obeys through `scripts/swarm/effort_range.py` (`REFUSED = "max"`, `held()`,
`clamp()`, `launch_args()`). The fix removes `"max"` from `expert_launch.EFFORTS`, so:

- A fresh `expert start --effort max` is refused outright, with a one-line SwarmError
  (`expert_lineage._start`'s existing validation, unchanged mechanism, new tuple).
- Every launch/resume/pin/display path that reads a *stored* "max" (a pre-fix lineage
  or an old AgentRecord) coerces it to `xhigh` instead of rejecting it — via a new
  `expert_launch.held(effort)` helper applied once at `expert_lineage._read()`, the
  single choke point every lineage read goes through (`get`, `running`, `every`,
  `closing`, `resumed`), plus `expert_launch.pin`'s existing fallback (refactored to
  call the same `held()`).
- `expert_launch.holds()`/`on_pin()` (both gated on `EFFORTS`) stop recognizing "max",
  so every general-lane effort-ceiling mechanism (`effort_range.launch_args`,
  `init_agent.model_effort`, `select_profile._effort`, `binding.continuation`) that used
  to special-case and pass through an expert's "max" now falls through to the same
  xhigh-clamp every other lane already gets.
- `expert_launch_pin` and `expert-effort-kept` (`scripts/feature_checks/expert_effort.py`)
  flip from asserting "max is kept" to asserting "max is coerced to xhigh everywhere,
  and a live agent record still at max fails the pin check" — no code change needed in
  `expert_launch_pin.py` itself; the flip falls out of the `EFFORTS` tuple change.

Scope is swarm/quick-swarm expert lane only. Not touched: a bare CLI invocation outside
a swarm/quick-swarm context, the general `effort_range`/`clamp`/`refusal` machinery
(already correct), other lanes (already capped).

## Code areas touched

- `scripts/swarm/expert_launch.py` — `EFFORTS` tuple drops "max", new `held()` helper,
  `pin()` refactored to call it, docstrings updated.
- `scripts/swarm/expert_lineage.py` — `_read()` coerces a stored effort through
  `expert_launch.held()`; `_start()`'s refusal message text drops "max" automatically
  (built from the `EFFORTS` tuple, no literal edit needed).
- `scripts/swarm/expert_commands.py` — display reads `lineage.effort`, already
  pre-coerced by `_read()` once that lands; verified by a test, no code change.
- `scripts/feature_checks/expert_effort.py` — `kept()` asserts coercion, not retention,
  for `max`; "high" stays kept as-is.
- Tests: `tests/swarm/test_expert_launch.py`, `tests/swarm/test_expert_lineage.py`,
  `tests/swarm/test_expert_commands.py`, `tests/swarm/test_expert_kind.py`,
  `tests/swarm/test_effort_ceiling.py`, `tests/test_expert_launch_pin_check.py`,
  `tests/test_expert_effort_check.py`.
- Docs: `docs/pillars/swarm.md`, `docs/reference/cli-commands.md`,
  `docs/reference/expert-lineage.md`, `feature-map.json` (`expert-kind-and-launch-pin`
  entry's `behaviour` text and `tests` array),
  `profiles/package/roles/master/.claude/skills/swarm-master/SKILL.md`.

No change to: `scripts/select_profile.py`, `scripts/init_agent.py`,
`scripts/profiles/binding.py`, `scripts/swarm/effort_range.py`, `scripts/swarm/runtime.py`
— confirmed by reading each: they branch on `expert_launch.holds()`/`EFFORTS`/
`expert_launch.pin()` and inherit the fix for free once the tuple changes.

## What might break

- Any live lineage or AgentRecord already stored at `max` (pre-fix) must keep resuming,
  not crash: covered by the `_read()` coercion — load-bearing, a bare tuple edit without
  it would make old "max" records mis-render instead of coercing.
- `expert_launch_pin` going from permissive to strict could flip CI's health findings /
  the `expert-effort-kept` fresh-session check red for any swarm that currently has a
  live expert agent record at `max` — expected and desired per the operator order, not a
  regression; that is the mission's point.
- `effort_range.launch_args`/`init_agent.model_effort`/`select_profile._effort` already
  print `effort_range.HELD` to stderr when they clamp a `max` request; expert callers now
  also see that stderr line where they did not before — the existing test
  `test_every_launch_step_keeps_the_effort_an_expert_launch_names` asserted empty stderr
  for high/xhigh/max; keep that assertion for high/xhigh only, drop the max case (moved
  to the renamed ceiling test that now includes the expert lane).
- `docs/pillars/swarm.md`'s `expert start` row and the swarm-master skill both still
  advertise `--effort max` as valid; fixed by hand in this delivery (no grep-based check
  catches stale prose by itself).

## Regression tests

Existing feature `expert-kind-and-launch-pin` (feature-map.json) and `effort-ceiling-xhigh`
already cover this seam; edited in place (same behaviour renamed, nothing deleted):

- `tests/swarm/test_expert_launch.py` — `EFFORTS == ("high", "xhigh")`; pin/on_pin
  parametrize cases for "max held as max" become "max coerced to xhigh"; the recorded-
  launch-is-pin test flips its "max" entry to `False`.
- `tests/swarm/test_expert_lineage.py` — refused-effort list gains `"max"`, message text
  drops "or max"; startable parametrize drops `"max"`; new legacy-lineage test writes a
  raw "max" into stored lineage JSON directly (bypassing `start()`'s validation, as it
  must to simulate a pre-fix record) and asserts `get()`/`resumed()` return `xhigh`; the
  resume-takes-lineage-effort test's `saved="max"` cases are rewritten the same way.
- `tests/swarm/test_expert_commands.py` — accepted-effort parametrize drops `"max"`; new
  test asserts `--effort max` at `expert start` is refused with a one-line reason and
  opens no lineage.
- `tests/swarm/test_expert_kind.py` — five parametrize entries where an expert's wanted/
  recorded/saved effort is `"max"` currently assert the launch keeps `"max"`; flipped to
  `"xhigh"` in each (one test, `test_the_expert_launch_range_is_xhigh_whatever_the_swarm_range`,
  is unrelated and untouched).
- `tests/swarm/test_effort_ceiling.py` — module docstring drops the expert carve-out
  language; the "outside the expert lane" test gains `"expert"` in its lane parametrize
  and is renamed; the "keeps the effort an expert launch names" test drops the `"max"`
  case (keep only `"high"`, `"xhigh"`).
- `tests/test_expert_launch_pin_check.py` — the `("expert-2", "max", 0)` case (agent and
  lineage both recorded "max", previously a pass) flips to `1` — the direct proof of
  requirement 5; every other case in the file is untouched.
- `tests/test_expert_effort_check.py` + `scripts/feature_checks/expert_effort.py::kept()`
  — rewritten so a requested `"max"` must come back as `"xhigh"` through every step (not
  be "kept"), while `"high"` is unaffected; the fault-injection parametrize proving step
  divergence is caught narrows to `"high"`, plus new cases proving the max→xhigh
  coercion is itself checked end-to-end (no-fault true, live-violation false, one broken
  step false).

No feature-map test-list entries are removed; the new lineage test is added under
`expert-kind-and-launch-pin` in `feature-map.json`.

## Resources needed

Pure Python, no services, no Redis/DB schema change (the `Lineage` JSON shape is
unchanged; only the value held in its existing `effort` field is coerced on read).
No CI runner, image or infra change. Proof via `gh workflow run proofs.yml` (local test
runs are blocked by this repo's policy; `AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN` left unset).

## Protection plan

Land only after `proofs.yml` shows the touched tests green on the branch, with a red run
captured first (test changes committed against the pre-fix implementation) proving the
gap. Fast-to-dev direct push per this repo's release dance — no PR, `git push origin
HEAD:dev` after rebasing onto `origin/dev`. Respect the 22:45–23:10 UTC blackout before
the final push (poll, don't sleep through it) — a login renews in that window. This is
pure application code (Python under `scripts/`): it takes effect for any process
importing `agentihooks` from this checkout as soon as it lands on `dev` and whichever
host's install picks up that commit; it does not by itself change code already baked
into a running container image — the workstation hive and the two worker hives only
enforce it once their images are rebuilt/redeployed from the new `dev` commit.
