## What will be built

`scripts/routing/reservation.py`'s `slot_gate(harness, environ)` currently closes every declared master login
account (`master-account-claude`, `master-account-claude-2..5`, `master-account-codex`) to workers at
`WORKER_WEEK_LEFT` (70% of the week used), with no regard to whether a master is actually running on that
account. The fix adds `live_master_accounts(harness, environ)`, which reads the same live hive session census
`scripts.routing.aggregate.current` already publishes (each live hive's report carries a `masters` count per
`harness:account` row, built from the `interactive:<harness>:<account>` session counts the hive daemon writes
via `reservation.interactive_sessions`). `slot_gate` intersects its declared accounts with this live set, so an
account closes at 70% only while a live master is on it now; with no live master anywhere the reservation
disappears regardless of week used. `WORKER_REASON` is reworded to name the live master instead of a bare
"reserved master slot".

## Code areas touched

- `scripts/routing/reservation.py`: `slot_gate`, new `live_master_accounts`, `WORKER_REASON`.
- Tests: `tests/routing/test_reservation.py`, `tests/routing/test_reservation_hooks.py`,
  `tests/routing/test_master_login_ceiling.py`, `tests/routing/test_global_reservation.py`,
  `tests/swarm/test_reserved_latch.py`, `tests/test_master_claude_login.py`,
  `tests/test_swarm_v2_approved_accounts.py`.
- Docs: `docs/pillars/load-balancing.md` (the fictional 70/60/50 graduated-ceiling section never matched the
  code; rewritten to the real binary live-master gate).
- Feature map: `feature-map.d/4c5671b5c77b802e8cb5ebd06aab19b0864e05286b498fe682ea6dd30cdc7bb5.json`,
  `feature-map.d/e87d798792721d0e5095d94404b9591c3e8ebbc149ccaa84d42e57f040fa4149.json`,
  `feature-map.d/19f102ae89bcb70259d01f19fb7d31d5ea3c9309bcb671d3fd1b679bc924ea84.json`,
  `feature-map.d/6e7acc72aa3ead649572b4b640ffc382da747cbd81cdae69e29b956253d13cff.json`,
  `feature-map.d/e039cb4d54cc816ca89b5d3660f335fb07269210a8261c3b2f1f492cb91b7d07.json`, new
  `feature-map.d/aca1195657fe27f47b3059918ba12ee5128ed98c264c004e51ba83328e1ec8c6.json`.
- Semgrep: `.semgrep/features/worker-slot-gate.yml`, `.semgrep/features/worker-slot-gate.test.py`.
- `changelog.d/slot-gate-live-master.md`.

Every caller of `slot_gate` (`scripts/swarm/capacity.py:reserved_accounts`, `scripts/claude_quota_balancer.py`,
`scripts/codex_router.py`, `scripts/agents_quota.py`, `hooks/context/quota_policy.py`,
`scripts/routing/master_account.py:row_marks`, and `scripts/swarm_v2/kubernetes/approved.py` through
`capacity.reserved_accounts`) inherits the fix with no changes of its own, since they all consume
`SlotGate.accounts`/`.closes()`, which keep their existing shape.

## What might break

- Any caller that built a `SlotGate` directly, or monkeypatched `reservation.slot_gate` wholesale in tests, is
  unaffected (the dataclass shape and `.closes()`/`.closes_row()`/`.reason` are unchanged).
- Tests that exercised the real `slot_gate()` function without a live-master signal (a no-redis/no-hive
  environment) previously got the OLD behaviour (every declared account closed at 70%) for free; they now get
  an open gate instead, since `live_master_accounts` reads `aggregate.current`, which returns `{}` with no
  reachable Redis. Each such test now stubs `reservation.live_master_accounts` (or, for the one latch-focused
  file, mirrors `declared` exactly) to keep testing its own concern instead of the live-master question.
- `hooks/context/quota_policy.py`'s `_own_ceiling` already filters on `account_key(account) not in gate.accounts`,
  so it needed no change: once `gate.accounts` is correctly scoped, the quota hook's own-account ceiling follows
  automatically.
- The Semgrep rule `feature-worker-master-slot-gate` previously enforced the old "independent of live master
  counts" shape; validated locally with `semgrep --config .semgrep/features/worker-slot-gate.yml` against both
  the fixture (3/3 ruleid findings, 0 false positives on ok lines) and the real `reservation.py` (0 findings).

## Regression tests

Existing tests protecting touched behaviour, all passing before this change and updated to match the corrected
rule:
- `tests/routing/test_reservation.py::test_slot_gate_matches_only_its_harness_subscription_and_normalized_account`,
  `::test_slot_gate_handles_an_unreadable_login_list` — `SlotGate.closes`/error fail-open, untouched shape.
- `tests/routing/test_reservation_hooks.py` — worker routing through a given `SlotGate`, untouched shape; 3
  `match="reserved master slot"` assertions updated to the new `WORKER_REASON` text.

New tests for the touched behaviour (previously untested: whether `slot_gate` itself consults any live-master
signal), added in this change:
- `tests/routing/test_reservation.py::test_slot_gate_lists_only_login_slots_with_a_live_master`,
  `::test_slot_gate_closes_nothing_with_no_live_master_anywhere`,
  `::test_slot_gate_leaves_the_account_without_a_live_master_open`,
  `::test_live_master_accounts_reads_the_published_hive_census`.
- `tests/routing/test_global_reservation.py::test_slot_gate_reads_the_master_census`,
  `::test_slot_gate_closes_nothing_the_master_census_shows_idle` (replace the old
  `test_slot_gate_ignores_the_master_census`, which pinned the defect by asserting the census was never read).
- `tests/routing/test_master_login_ceiling.py::test_slot_gate_closes_only_the_login_with_a_live_master`,
  `::test_slot_gate_closes_nothing_with_no_live_master`, `::test_slot_gate_reads_hive_master_counts` (replace
  `test_slot_gate_ignores_hive_master_counts`, same defect pin).
- Parametrized live/no-live branches added to
  `test_a_worker_is_refused_on_every_live_master_login_at_its_reservation_line` (renamed from
  `..._on_every_master_login_...`), `test_the_quota_hook_hands_a_worker_off_its_live_master_login_...`
  (renamed), and `tests/test_swarm_v2_approved_accounts.py::test_fleet_worker_rows_match_the_quota_hooks_reserved_ceiling`,
  each now asserting the masters=0 case stays open where it previously (wrongly) expected closure.

Feature-map entries updated in the same pull request to match: `worker-master-slot-gate`,
`master-login-reservation-every-slot` (+ new `master-login-reservation-live-master`),
`worker-refused-on-master-login-past-reservation`, `worker-quota-handoff-at-master-reservation`,
`fleet-master-login-reservation`.

## Resources needed

No new services, dependencies, or production data. The fix reads the existing Redis-backed hive registry
(`scripts.hive.registry`, via `scripts.routing.aggregate.current`) that `scripts/hive/daemon.py` already
populates on every hive heartbeat; no new key, no new write path, no new CPU/memory request. Runs in the
existing GitHub Actions pull request and merge-queue tiers; no CI topology change.

## Protection plan

- Red-to-green: the new/renamed tests above fail against the pre-fix `slot_gate` (it would close an account
  with zero live masters) and pass against the fix.
- Semgrep `feature-worker-master-slot-gate` extended with a third `pattern-either` branch flagging a `slot_gate`
  that returns `SlotGate(harness, declared)` without routing through `live_master_accounts`; validated locally
  against both fixtures and the real file (see above).
- Feature-map entries rewritten so none claim the account closes "regardless of live master counts" or "with
  or without live masters" any longer.
- Mutation on the changed lines in `scripts/routing/reservation.py` runs in CI (pull request tier); no local
  mutation run per the no-local-test-run guard.
