---
title: Quota prober
parent: Reference
nav_order: 71
---

# Quota prober

The tick pass reads account quota from the quota caches and never probes an account itself. The
`agentihooks-quota-prober` user service probes every account once a minute and writes those caches. When the
prober stops, the quota notice step reports how old the newest reading is.

A Claude probe runs `claude -p` once per stale credential and a Codex probe sends a Codex request. Both take
seconds. Inside the pass they held every step that waits on the quota capacity decision, which runs before spawn.
With the probes in their own service, the pass spends no time on them.

## Who probes and who reads

| Caller | Call | Claude | Codex |
| --- | --- | --- | --- |
| Tick pass | `HerdrRuntime.quota_capacity(...)` with its default `refresh=False`, which calls `capacity.accounts(environ, now, refresh=False)` | Reads the cached observations (`balancer.cached_observations`) and the master snapshot; runs no `claude -p` | Reads the last recorded quota through `CodexAccountSource(refresh=False)`; runs only the local login status check, never a Codex quota request |
| Quota prober | `quota_refresh.probe(environ, now)`, which calls `capacity.probe(environ, now)` | Probes every stale credential and writes the Claude cache | Probes stale Codex readings and writes the Codex cache |
| Any other caller of `capacity.accounts` | `refresh` defaults to `True` | Probes stale credentials | Probes stale readings |

`capacity.probe` is `_claude(environ, now, True) + _codex(environ, now, True)`: the same rows a refreshing
`capacity.accounts` builds, without the global aggregate route and the reservation pass. Its job is the cache
write. The tick pass reads that cache on its next run.

A caller that needs a fresh reading inside the pass passes `refresh=True` to `quota_capacity`. No tick step
does.

## The prober service

`agentihooks swarm prober` runs the loop. The swarm timer install writes it as
`~/.config/systemd/user/agentihooks-quota-prober.service`, with `Restart=always` and the environment from
`~/.agentihooks/.env`. The service also answers quota refresh requests from the ledger page, as described in
[The refresh arrow on the ledger page](#the-refresh-arrow-on-the-ledger-page).

Each round of the loop:

1. Probes when the next probe is due (`quota_refresh.probe_due`). The first round always probes. After a probe the
   next one is due `quota_refresh.PROBE_S` (60) seconds later, measured on the monotonic clock.
2. Waits up to `quota_refresh.WAIT_S` (30) seconds for a wake on the quota refresh channel, published when the
   ledger page asks for a refresh.
3. Answers every pending ledger page quota request (`answer_all`).
4. Ends when the checkout it runs from moved to another revision (`quota_refresh.moved`). `Restart=always` then starts
   it on the new code.

A probe can only start at the top of a round, so probes run about 60 seconds apart, longer when a probe or a page
answer runs past that.
Each probe prints one line to the service log:

```text
quota probe read 7 accounts
```

The number counts the Claude and Codex rows the probe built.

### Check the prober

```bash
systemctl --user status agentihooks-quota-prober.service
journalctl --user -u agentihooks-quota-prober.service --since "5 min ago" | grep "quota probe read"
agentihooks quota
```

A healthy service logs a `quota probe read` line about once a minute. The `AGE` column of `agentihooks quota`
shows how old each account's reading is.

Restart the service after changing an `AH_CC_TOKEN_<slug>` or `AH_CX_TOKEN_<slug>` value, because it keeps the
environment it started with. A re-login of the default Codex account needs no restart: the login check reads
Codex's own files on every probe.

```bash
systemctl --user restart agentihooks-quota-prober.service
```

## The refresh arrow on the ledger page

The arrow beside the Quota title queues a `quota` command and publishes a wake on the quota refresh channel. Every
controller replica runs a listener beside its passes (`quota_refresh.listen`), the leading one and the one standing by,
and so does the prober. Whoever claims the request first answers it, in seconds. Neither the next pass nor a running
workstation is needed.

| Who | When | Answer |
| --- | --- | --- |
| Controller listener, in every replica | On the wake, and every `quota_refresh.WAIT_S` (30) seconds in case a wake was lost | Probes, then stores the answer |
| Quota prober | On the wake, and between its own probes | Probes, then stores the answer |
| Controller pass | Only for a request nobody took | Stores the last capacity decision; it probes nothing, reads no account and keeps a newer answer |

A refresh changes nothing in the swarm, so it needs no controller lease, only the claim of its own request
(`commands.answer`). One request is claimed once and runs once. Every other command still needs the lease and runs in
the pass (`commands.consume`).

An answer that probed starts from the stored capacity decision, the source of the published table, and puts the newest
reading of each account on it: the hive quota reports in the store (`capacity.hive_accounts`) and this process's own
caches, matched by `account_key`, since a hosted decision spells an account with hyphens and a reader with underscores.
Only the figures, their resets and the reading time are taken; the state, cap and sessions stay the decision's. A process
that reads no account still answers with every account of the decision. The stored decision itself is never changed, so
the notice about stale readings is not affected by a refresh.

Every quota page carries `built_at` in milliseconds: the start of the pass that took its decision, or the time of the
press. The ledger page shows the one built last (`quota_refresh.fresher`), so a table of a pass that started after the
press replaces the answer at once, and an answer lives 300 seconds at most. A page with no rows never replaces one with
rows. Pages without `built_at` compare by reading time, then by their number of rows. A failed
refresh stores nothing, and neither does a refresh before the first decision. When the answer cannot be built, the
request is marked failed with the reason and the commands behind it still run.

A listener that loses Redis reports it, waits `quota_refresh.RETRY_S` (5) seconds and subscribes again. It never ends the
controller.

## Stale readings in the quota notice step

The quota notice step (`quota_notice.refresh`, in the `placement notices` group) adds one action when the newest
`observed_at` across the accounts of the stored capacity decision is older than `quota_notice.STALE_S` (180)
seconds:

```text
quota readings are 999 seconds old; the quota prober has not refreshed them
```

The age is whole seconds from the newest reading to the pass time. One fresh account is enough to keep the line
quiet. Rows with no `observed_at` are ignored, and a decision with no readings at all adds nothing. The step still
sends the account level notices and the quota handoff warning from the readings it has. It does not probe.

The tick report's step actions and the pass log carry the line. Three minutes covers about two missed probes.

## Limits

- The pass places and warns from readings up to one probe gap old, longer when the prober is down. A Claude
  account that ran out inside that gap stays open until the next probe.
- The prober runs on the machine that installed the swarm timers. A `distributed` workstation retires the prober
  unit with the tick ([Deployment modes](deployment-modes.md#modes)).
- `quota_capacity` defaults to cached readings, so code that called it expecting a probe now gets the cache. Pass
  `refresh=True` for a probe.

## Tests

| Test | Proves |
| --- | --- |
| `tests/swarm/test_capacity.py::test_a_pass_read_runs_only_the_local_codex_login_status_check` | `accounts(refresh=False)` runs only the Codex login check; `accounts()` runs `claude -p`, the login check and `codex exec` |
| `tests/swarm/test_capacity.py::test_the_quota_notice_step_runs_no_claude_or_codex_quota_probe` | A whole quota notice step stores a capacity decision while running only the Codex login check |
| `tests/swarm/test_capacity.py::test_the_pass_reader_defaults_to_cached_readings` | `HerdrRuntime.quota_capacity` defaults `refresh` to `False` |
| `tests/swarm/test_capacity.py::test_the_prober_writes_the_claude_cache_the_pass_reads` | A probe writes the Claude cache and a later pass read reports that probe's `observed_at` |
| `tests/swarm/test_capacity.py::test_a_probe_refreshes_claude_and_codex_at_the_given_time` | `capacity.probe` calls the Claude and Codex readers with `refresh=True` at the given time |
| `tests/swarm/test_quota_refresh.py::test_the_prober_probes_once_a_minute_between_wakes` | `probe_due` probes at once, then sixty seconds after each probe |
| `tests/swarm/test_quota_refresh.py::test_main_runs_the_quota_prober_without_a_slug_on_the_hive_command_runner` | `swarm prober` hands the loop a probe over this process's environment and wall clock |
| `tests/swarm/test_command_runner.py::test_the_tick_stores_the_answer_of_the_quota_request_it_takes` | A page request the pass takes is answered from the last decision, with no probe and no account read |
| `tests/swarm/test_command_runner.py::test_an_answer_of_the_tick_never_replaces_a_newer_one` | The pass keeps a newer stored answer |
| `tests/swarm/test_quota_refresh.py::test_a_request_is_answered_while_another_host_holds_the_lease` | A request is answered with no controller lease |
| `tests/swarm/test_quota_refresh.py::test_a_request_is_run_once_whoever_else_reads_the_queue` | A second reader and the pass leave a claimed request alone |
| `tests/swarm/test_controller_quota_listener.py::test_a_press_is_answered_by_the_wait_it_ends_while_another_host_leads` | The listener answers on the wake |
| `tests/swarm/test_controller_quota_listener.py::test_a_controller_listens_before_it_stands_by` | Every replica listens, a single pass run does not |
| `tests/swarm/test_quota_refresh.py::test_the_prober_ends_once_its_checkout_moved_and_not_before` | The prober ends once its checkout moved |
| `tests/swarm/test_quota_refresh.py::test_the_prober_stores_the_answer_of_the_quota_request_it_takes` | A page request the prober runs leaves the same stored answer |
| `tests/swarm/test_quota_refresh.py::test_an_answer_lists_every_decided_account_and_takes_only_newer_readings` | The answer keeps every account of the decision whatever the process itself reads |
| `tests/swarm/test_quota_refresh.py::test_a_press_in_a_process_with_no_cache_takes_the_hive_reports_of_the_store` | A process with no cache answers with the hive reports, whichever way an account is spelled |
| `tests/swarm/test_quota_refresh.py::test_a_table_built_after_a_press_replaces_the_answer_at_once` | A newer table wins with as many rows and no reading time |
| `tests/swarm/test_quota_refresh.py::test_a_press_leaves_the_stored_decision_and_the_stale_notice_alone` | A press starts no stale readings notice |
| `tests/swarm/test_quota_refresh.py::test_the_quota_notice_names_a_reading_over_three_minutes_old` | The stale line appears at 181 seconds, not at 180, and never without readings |
| `tests/swarm/test_quota_refresh.py::test_the_quota_notice_step_adds_the_reading_age` | The quota notice step appends the stale line after its other actions |

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `quota readings are N seconds old; the quota prober has not refreshed them` in the pass actions | The prober service is stopped, failing or not installed on this host | `systemctl --user status agentihooks-quota-prober.service`; read its journal; reinstall the swarm timers when the unit is missing |
| The prober logs `quota probe read` but the stale line stays | Every probe failed to record a reading, for example every token expired | Run `agentihooks balance` and fix the accounts it reports; see [Refreshing tokens](../pillars/load-balancing.md#refreshing-tokens) |
| An account shows its old state after a token change | The prober kept its old environment | Restart the prober service |
| Spawns land on an account that ran out a minute ago | The pass read the last probe, taken before the account ran out | Expected inside one probe gap; the next probe closes the account |
| Ledger page quota refresh takes longer than ten seconds | No listener took it, so it waited for the controller pass | Look for `quota refresh listener` in the controller log |
| Ledger page quota refresh never answers | No controller and no prober is running, or the refresh failed | Read the error on the page, then check that the swarm ticks |
