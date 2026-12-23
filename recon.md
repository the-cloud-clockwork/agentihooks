## What will be built

A 300 second operator grace guard: a live swarm master is never finished, recycled or replaced while the
operator messaged it inside the last 300 seconds, even once its handoff is accepted. One guard module
(`scripts/swarm/operator_grace.py`) is asked by every path that would end or replace a live master.

## Code areas touched

- `scripts/swarm/cli.py::_hand_off`/`cmd_handoff` — the ledger handoff; holds the state flip to `finished`
  while the operator messaged the master inside the window, answers `handoff-held`, and the record flips by
  itself later.
- `scripts/swarm/master_stall.py::apply_stall` — the stall (busy with no tool call) retire branch.
- `scripts/swarm/lifetime.py::retire_idle_master` — the swarm idle-limit retire.
- `scripts/swarm/take_master.py::take` — a `take-master --replace` takeover of a live master.
- `scripts/tick/steps/masters.py` + `scripts/tick/steps/budgets.py` — a new "operator grace handoff" tick
  step that finishes a held handoff by itself once the window passes, with no second handoff command.

Proven cause (dev `b06bea9236`, confirmed in code at the current head): `cmd_handoff` → `_hand_off` sets
`state="finished"` at once; `_reap_agent`/`_retire_ended` in `scripts/tick/steps/agents.py` then close the
pane on the next tick with no operator check at all (`_operator_at_pane` is never called for a master in that
path — confirmed by grep and by `tests/tick/steps/test_reap_watch.py::test_a_master_or_an_outage_held_agent_keeps_its_idle_count`).
The seat-fill in `scripts/tick/steps/masters.py::_launch_master` treats any master not in state `"finished"`
as still occupying the seat (`if any(m.state != "finished" for m in masters): return []`), so holding the
state flip is sufficient to keep the seat occupied and block a successor.

Older protection: no commit removed a prior "master waits for operator" branch. `_operator_at_pane`
(introduced in `00da6e1eab`) was never used for masters — `scripts/inbox/wake.py`'s `typed_wake` excludes the
master lane from the idle-nudge mechanism from the start, and `_stale_nudge`/`_stuck_on_provider` in
`scripts/tick/steps/agents.py` short-circuit `if agent.lane == MASTER: return False/[]` before consulting it.
Masters were always handled by a separate path (`master_stall`/`lifetime`/handoff) that never checked
operator activity for a forced close; this change adds that check for the first time.

## What might break

- `_hand_off` now returns a 3-tuple (`envelope, transfer, held`) instead of 2. Its other two call sites
  (`cmd_park`, one exit path at `cli.py`) already discard the return value entirely, so this is safe; only
  `cmd_handoff` unpacks it and was updated.
- The new "operator grace handoff" tick step needed a `Timing` entry in `scripts/tick/steps/budgets.py` (a
  step with no declared timing raises `ValueError` at import) and a line in
  `tests/tick/test_masters.py::test_the_steps_sit_at_their_sites_in_todays_order`'s hardcoded step list.
- `master_stall.recycle()` is also the sink `master_prompt_stall.py` (Claude login time limit) and
  `revoked_seats.py` (provider-revoked login) call directly; the guard is placed in `apply_stall`'s own
  RETIRE branch, not inside the shared `recycle()`, so those two callers are unaffected — both are "login
  already dead" cases the spec explicitly excludes from the guard.
- `master_move.fail_over` only fires when `master.name not in runtime.live_names()` (the master's own
  process is already not live) — the "process already dead" exclusion applies by construction, so it was
  left unguarded.
- `master_scale` (seat scaling) never retires the lead/live seat, only seats 2+ — confirmed by code, left
  unguarded.
- `tick_master.py`'s `_finish_dead`/`finish_dead_starting` only finish a `SUSPECT` or dead-`STARTING` lead
  (`master_start.dead(lead, live, now_ms)`) — "process already dead", left unguarded.
- `scripts/tick/steps/masters.py::_retire_master` ("master down") only runs while the swarm is stopping —
  the operator's own stop/shutdown exclusion — left unguarded.
- Left out, with reason (reported to the requester): the quota-handoff path
  (`scripts/init_agent.py --handoff` → `hooks.context.broadcast.mark_handed_off` →
  `hooks/lifecycle/handoff_close.py::on_stop`). It is a generic, harness-wide session-continuity mechanism
  that launches its successor immediately as part of its own operation, shared by every lane; gating it
  correctly needs blocking the successor's launch at the request, not just delaying the old pane's close,
  which is a materially larger change to the load-balancing code than this delivery's scope.

## Regression tests

Existing, unchanged behaviour protected:
- `tests/swarm/test_cli.py::test_a_master_handoff_stores_the_doc_for_its_successor` — a handoff with no
  recorded operator prompt still finishes at once (default `idle.last_prompt` is `None`, so `held()` is
  `False`).
- `tests/swarm/test_master_stall.py::test_stalled_master_is_asked_for_a_handoff_then_recycled_in_its_seat` —
  the stall-retire flow with no operator prompt recorded is unchanged.
- `tests/swarm/test_lifetime.py::test_old_idle_master_retires_with_the_master_scratch_homes` and
  `test_master_just_under_limit_stays` — the idle-limit retire with no operator prompt is unchanged.
- `tests/swarm/test_take_master.py::test_replace_retires_the_live_master_first` — `--replace` with no
  operator prompt recorded is unchanged.
- `tests/tick/test_masters.py::test_the_steps_sit_at_their_sites_in_todays_order` — updated to include the
  new "operator grace handoff" step in today's order; `test_each_step_runs_its_call_with_the_pass_state` —
  updated with the new step's call signature.

New tests added for this change (each fails on dev `b06bea9236`/pre-guard code):
- `tests/swarm/test_cli.py::test_a_master_handoff_is_held_299_seconds_after_the_operator_messaged_it`
- `tests/swarm/test_cli.py::test_a_master_handoff_proceeds_301_seconds_after_the_operator_messaged_it`
- `tests/swarm/test_cli.py::test_a_second_operator_message_restarts_the_masters_grace_window`
- `tests/swarm/test_cli.py::test_an_automated_prompt_never_restarts_the_masters_grace_window`
- `tests/swarm/test_cli.py::test_a_held_master_handoff_completes_itself_once_the_grace_window_passes`
- `tests/swarm/test_master_stall.py::test_a_stalled_master_is_held_while_the_operator_messaged_it_in_the_last_300_seconds`
- `tests/swarm/test_lifetime.py::test_an_idle_master_messaged_by_the_operator_in_the_last_300_seconds_stays`
- `tests/swarm/test_take_master.py::test_replace_is_held_while_the_operator_messaged_the_live_master_in_the_last_300_seconds`
- `tests/swarm/test_take_master.py::test_replace_proceeds_301_seconds_after_the_operator_messaged_the_live_master`
- `tests/swarm/test_master_affinity.py::test_a_held_master_handoff_blocks_its_successor_until_the_grace_window_passes`
  (proves no successor launches while held, and the held handoff completes itself on a later tick with no
  second handoff command)

Feature map entry: `feature-map.d/18886a2c63cfef1a46680e51dd5447fd0ad21934aaef9c207e3b2ecf2c971f06.json`
(id `master-operator-grace-window`).

## Resources needed

No new service, dependency, Redis key shape change, runner or image. One new Redis key per held handoff:
`swarm:<slug>:operator-grace-handoff:<name>` (via `store.key`), a single integer timestamp with the existing
24h TTL (`idle.BEAT_TTL_S`) reused from `scripts/swarm/idle.py`; negligible size, cleared on completion. No
CPU/memory change: the guard is one Redis `GET` per decision point, already on the hot path (`idle.last_prompt`
is already read elsewhere, e.g. `master_prompt_stall.py`).

## Protection plan

Every touched behaviour above has its prior test re-run unmodified (no assertions changed on the
no-operator-prompt path) plus a new test exercising the 299s/301s boundary, the restart-on-message case, the
automated-prompt-does-not-restart case, and the held-handoff-completes-itself-with-no-successor case, landed
in the same delivery as the guard.
