---
title: Hook modules and conditions
parent: Reference
nav_order: 96
---

# Hook modules and conditions

Every hook module and every condition script stands here once with a mark. The
operator's bar of 14 December 2026: hooks that block harm stay, hooks that only
inject text go, and a condition nobody can show refusing something live stays
out.

| Mark | Meaning |
|---|---|
| works | Seen live: a refusal, a delivered text or state the module wrote; or the same when its case was played |
| fails | Seen live doing the wrong thing |
| unknown | Not seen live; the row names what would prove it |

The evidence is a scan of 3221 session transcripts on one swarm hive, taken on
24 December 2026. It counts only text the harness wrote for a refusal or an
injection. Masters do not run on that hive, so 5572 transcripts of the
operator's workstation, where they run, were scanned the same day for the rows
the hive could not show. The scanner is in
[the issue](https://github.com/the-cloud-clockwork/agentihooks/issues/16245). On 5 December
`one_push` timed out three times, and `identity_pin`, `intent_gate` and
`watch_budget` failed to start twice each; all four have refused since. A support
module takes the mark of the module it serves.

On 26 December 2026 each module still unknown was looked up in the live records
of a swarm hive, and played when they held nothing: its case went to the
installed hook command in a throwaway home, beside a harmless control. The cases
and their output are in
[the issue](https://github.com/the-cloud-clockwork/agentihooks/issues/16783).
Only `claim_fence` was marked fails; it was repaired the same day in
[its own issue](https://github.com/the-cloud-clockwork/agentihooks/issues/16823).

## Hook modules

The table holds every module of `hooks/context` with code in it, the secret
scanner, the filters folder and the lifecycle guard. The rest of `hooks` is
dispatch, storage and upkeep: it refuses nothing by itself.

| Module | Effect | Live evidence | Mark |
|---|---|---|---|
| `hooks/context/_strip.py` | Support of `branch_guard` | Takes the mark of `branch_guard` | works |
| `hooks/context/account_sessions.py` | Support of `broadcast` | Takes the mark of `broadcast` | works |
| `hooks/context/agent_class.py` | Support of `broadcast`: resolves the session agent class | Takes the mark of `broadcast` | works |
| `hooks/context/approval_guard.py` | Refuses a pull request approval by an agent | Played on 26 December: refused `gh pr review --approve`, and let a review comment through | works |
| `hooks/context/auto_dev_switch.py` | Moves a clean checkout from main to dev; off by default | Played on 26 December: with the switch on it moved a clean checkout from main to dev, and with it off the checkout stayed on main | works |
| `hooks/context/bash_output_filter.py` | Shortens long command output | Seen on 26 December, 01:22 UTC: a session received the last 50 of 124 lines; 82 such outputs on that hive | works |
| `hooks/context/blocker_window.py` | Refuses pushes and reruns while panic mode holds a swarm; adds a blocker notice | 8 live refusals, last on 5 December | works |
| `hooks/context/brain_routes.py` | Support of the settings and of the connector start: picks the brain a session may reach and remembers it | Takes the mark of the connector lifecycle | works |
| `hooks/context/brain_writer_hook.py` | Sends brain markers of a transcript to the brain, at the stop of the brain connector | Played on 26 December: at a stop it sent the marker of the transcript to a stand-in brain, and sent nothing for a transcript without one | works |
| `hooks/context/branch_guard.py` | Refuses tags, force pushes, branch creation and commits on protected branches | 55 live refusals, last on 24 December | works |
| `hooks/context/broadcast.py` | Keeps the session list that inbox addressing and account counts read; it hands a session no text | Seen on 28 December on a swarm hive: an inbox message reached a session under the name the session list holds for it | works |
| `hooks/context/ci_manifesto.py` | Reads the typed manifesto signals in the operator's prompts and question answers, which lift refusals of `branch_guard`; adds no text | Played on 26 December: `branch_guard` refused a pull request into a side branch after an ordinary prompt, and let it through after the typed words `open a pr` | works |
| `hooks/context/claim_fence.py` | Ends a worker whose claim generation is stale, at any hook event, with a line that names the agent whose claim it read; only the lanes a hive claims work for are asked, so experts, masters and slaves are left out. A check that gets no answer passes and leaves a `count` row under `claim-fence` in the gate log | Played on 26 December, 06:19 UTC, on a swarm hive with the repaired code and real claims of the live store: it ended a stand-in worker whose claim had a successor after 0.70 seconds, and let one that holds its claim go on through three calls. Before the repair every read was refused, because no swarm was selected | works |
| `hooks/context/claim_watch.py` | Refuses the next tool call of a worker that lost its task claim | 173 live refusals, last on 24 December | works |
| `hooks/context/claude_md_sanity.py` | Refuses a write that takes CLAUDE.md past its line limit | Played on 26 December: refused a CLAUDE.md of 201 lines, and let one of 200 through | works |
| `hooks/context/codex_patch.py` | Support of `version_guard` and `doctrine_write_guard`: what the hunks of a Codex patch make of a file | Takes the mark of `version_guard` | works |
| `hooks/context/compaction_gate.py` | Refuses every tool call of a session after a compaction until it ran `agentihooks compaction brief`, and near the limit until its compaction handoff is written; reading, the inbox and a handoff pass | Seen on 1 January 2027 on a swarm hive, in two sessions without a seat. A Claude Code session was compacted by hand at 02:08:38 UTC: its next tool call was refused once with `BLOCKED: this session was compacted`, it ran `agentihooks compaction brief` and the same call passed; the last row under `compactions` of its JSON holds `refused` 1 and `gate_lifted_at` 02:08:44. A Codex session compacted by itself at 02:15:19 UTC: the same refusal, the brief, then `refused` 1 and `gate_lifted_at` 02:15:25. The refusal near the limit was played on 31 December 2026 on the installed hook command with a Codex session record: a call at 540 thousand tokens passed, one at 560 thousand was refused | works |
| `hooks/context/compaction_handoff.py` | Keeps the compaction handoff of a session: writes its Markdown template at the start, copies each typed prompt into its JSON, writes the JSON at the event before a compaction and confirms the row at the session start after it | Seen on 1 January 2027 on a swarm hive, in the two sessions of the `compaction_gate` row. In the Claude Code session the row written at the event before the compaction, 02:08:34 UTC, took `confirmed_at` 02:08:38 at the session start after it and, when the gate opened, `pre_tokens` 38655 and `post_tokens` 8134 from the compact boundary of the session record; `compactions` under `numbers` read 1 and `orders` held both typed prompts word for word. In the Codex session the row of 02:15:08 took `confirmed_at` 02:15:19 and `context_tokens_at_cut` 58313, and `orders` held its one prompt. The Markdown lies in the scratch folder of every new session since 31 December 2026. Five slave seats hold one prepared row each under `compactions`, written on 31 December and 1 January at 517922 to 520873 tokens, with no compaction after it; read on 1 January at 02:25 UTC, none carries `confirmed_at` | works |
| `hooks/context/conditions.py` | Runs the condition scripts and refuses a condition write by a session that is no master | 17 live refusals, last on 24 December | works |
| `hooks/context/context_recycle.py` | Refuses work past the context limit until the handoff is written; adds the handoff notice | 3 live refusals, last on 5 December; the notice reached 26 sessions | works |
| `hooks/context/context_usage.py` | Keeps the context size of each session and the compaction window its harness runs with | On 1 January 2027 at 16:32 UTC `agentihooks compaction sessions` printed tokens and the window 633000 for twelve open Claude Code sessions of one computer | works |
| `hooks/context/controls_toggle.py` | Lifts the workflow gates on the operator's typed words | Played on 26 December: `branch_guard` let a refused pull request into a side branch through after the typed words `disable controls`, and refused it again after `enable controls` | works |
| `hooks/context/credential_guard.py` | Refuses a read whose output would be a secret | 112 live refusals, last on 24 December; one that day stopped a harmless folder listing | works |
| `hooks/context/cron_texts.py` | Support of `inbox_delivery`: after a compaction it forgets which seat cron texts the session holds, so the next firing of each arrives whole again | Played on 28 December 2026 on a swarm hive, in the session of a seat: the first firing of a seat cron arrived whole at 06:32 UTC, the second at 06:34 as the short note that names the command reading the whole text, a compaction event of the session went to the installed hook command at 06:35, and the next firing at 06:36 arrived whole again | works |
| `hooks/context/doctrine_triggers.py` | Injects only: the digest and read command of a doctrine section, on the first tool call that matches its trigger and again after a compaction | Seen on 25 December on a swarm hive: the digest of the code intelligence rule reached two expert sessions before their first Serena call, at 21:08 and 21:53 UTC, the second with its row in the injection trace. Kept by the operator's order of 2 December for progressive disclosure | works |
| `hooks/context/doctrine_write_guard.py` | Refuses a write that leaves a persona, role file, rule, manifesto section, template, skill description or instructions file over its [budget](doctrine.md#budgets) | Played on 29 December on the real layers: refused each kind one character over its limit and let each at its limit through, and let all 394 doctrine files on disk be written as they are | works |
| `hooks/context/documentation.py` | Support of `documentation_session` | Takes the mark of `documentation_session` | works |
| `hooks/context/documentation_evidence.py` | Support of `documentation_session` | Takes the mark of `documentation_session` | works |
| `hooks/context/documentation_session.py` | Files documentation work at session end | Its state folder was written on 24 December | works |
| `hooks/context/drain_order.py` | Gives a worker on a stopping hive its open order to hand off as the text of its own session, once for each order | Seen on 27 December, 07:14:37 UTC, at a restart of a swarm hive with 16 workers: between 07:14:45 and 07:15:34 the sessions of 15 of them showed `HANDOFF PREPARATION` naming that hive. All 16 handed off. The observer recorded that the last worker, on Codex, answered the channel order before its hook ran, but that transcript was not retained | works |
| `hooks/context/enforcement.py` | Injects only: the operator's enforcements, once at start and after each compaction | Seen in 1338 sessions, last on 24 December. Kept by the front door master's ruling of 24 December: the text it adds is the operator's own orders | works |
| `hooks/context/file_read_cache.py` | Refuses a second read of lines the session already holds | 1 live refusal, last on 3 December | works |
| `hooks/context/fresh_receipt.py` | Writes the fresh session receipt of a fix at session start, or in up to three later tries of the same session when the store did not answer | Seen on 26 December: the swarm record held 331 receipts with their session ids, 327 of them passed, the newest from a session started at 03:38 UTC | works |
| `hooks/context/gate_import.py` | Support of `conditions` | Takes the mark of `conditions` | works |
| `hooks/context/git_folders.py` | Support of `branch_guard`, `prepush_guard` and `venv_guard` | Takes the mark of `branch_guard` | works |
| `hooks/context/github_endpoint.py` | Support of `master_coding` | Takes the mark of `master_coding` | works |
| `hooks/context/guards_registry.py` | Names the guards a `doctrine.yaml` may name; read by the doctrine check and the render, refuses nothing itself | Played on 28 December: the check of the engineer home named no guard as missing, and named a planted one | works |
| `hooks/context/hidden_commands.py` | Support of `local_test_guard`, `master_coding`, `git_folders`, `branch_guard` and `plan_read_guard` | Takes the mark of `local_test_guard` | works |
| `hooks/context/hive_join.py` | Reports a worker's join steps to the swarm | Seen on 25 December, 21:48 UTC: `agentihooks hive list` read the join report of each of 22 workers on two hives from the swarm record, all complete with no missed step | works |
| `hooks/context/host_masters.py` | Support of `quota_policy`: keeps the newest answer on the live masters for every session of the host | Takes the mark of `quota_policy`. Two records written on the operator's workstation on 28 December, 20:01 UTC | works |
| `hooks/context/inbox_delivery.py` | Delivers inbox messages to the session they are addressed to | Seen in 344 sessions, last on 24 December | works |
| `hooks/context/injection_budget.py` | Support of `enforcement` | Takes the mark of `enforcement` | works |
| `hooks/context/injection_trace.py` | Records what text each hook added to a session | 644 session files, last written on 24 December | works |
| `hooks/context/instructions_loaded.py` | Counts in the injection trace each instruction file Claude Code loads after the start | Seen on 25 December, 11:55 UTC: one `instructions` row in the injection file of a session, for a file loaded from a nested folder | works |
| `hooks/context/keep_going.py` | Lifts a master's context limit on the operator's typed words, takes a waiting handoff back and makes it count again | Played on 26 December: `context_recycle` refused a command of a master past its context limit, and let it through after the typed words `keep going`. The handoff taken back is not seen | works |
| `hooks/context/kubectl_mutation_guard.py` | Refuses live changes to a cluster | 1 live refusal, last on 7 December | works |
| `hooks/context/landing_stop.py` | Support of `blocker_window` and `prod_lockdown`: holds a push to `dev` and a merge into it while a stop of landings runs | Takes the mark of `blocker_window` | works |
| `hooks/context/ledger_request.py` | Support of `prod_lockdown` | Takes the mark of `prod_lockdown` | works |
| `hooks/context/local_test_guard.py` | Refuses local test, mutation and type checker runs | 66 live refusals, last on 24 December | works |
| `hooks/context/master_checkpoints.py` | Keeps what the operator types to a master with the master's answer, one checkpoint each, and tells the master of his time limits | Played on 26 December: the question typed to a master and its answer were kept as one checkpoint, and nothing was kept for an engineer | works |
| `hooks/context/master_coding.py` | Refuses ruleset and branch protection changes and the removal of a repository by the master, sent with gh or curl to the REST paths or as GraphQL, inside eval too, refuses a change at an address it cannot read, one held whole in a variable too when a login goes with it that is one of GitHub or may be, a token variable or a file curl reads, refuses a curl call to GitHub or to no readable address whose settings file cannot be read or holds more than a plain read, and holds the hotfix window | Played on 26 December: refused a master's `gh api` call that creates a ruleset, and let a read of the pull requests through | works |
| `hooks/context/master_question.py` | Refuses a worker's stop with a question, and the master's question tool, while the operator is away | 1 live refusal, on 26 December, 03:27 UTC: a worker's stop with a question. The refused question tool of a master is not seen | works |
| `hooks/context/operator_expiry.py` | Support of `operator_mode` | Takes the mark of `operator_mode` | works |
| `hooks/context/operator_mode.py` | Refuses question tools while the operator is away; adds the away notice; observes quick worker question tools and MCP elicitation before enforcement | 1414 live refusals, last on 14 December, all of the reply limit removed on 15 December; the notice reached 1338 sessions | works |
| `hooks/context/operator_words.py` | Keeps the operator's typed lines so an order can be checked | Its log was written on 24 December | works |
| `hooks/context/pane_texts.py` | Support of `operator_mode` | Takes the mark of `operator_mode` | works |
| `hooks/context/plan_read_guard.py` | Refuses a plan read outside `agentihooks plan read` | 24 live refusals, last on 23 December | works |
| `hooks/context/planner_plan.py` | Accepts a planner's plan from the ledger review | Played on 26 December: a plan of the planner lane was accepted with no prompt, and one of the engineer lane was not | works |
| `hooks/context/preprocessor.py` | Support of `enforcement` | Takes the mark of `enforcement` | works |
| `hooks/context/prepush_guard.py` | Refuses a push whose commit has not passed the prepush check, or that would cancel a running check | 183 live refusals, last on 24 December | works |
| `hooks/context/prod_lockdown.py` | Refuses merges and queue writes that belong to CI | 5 live refusals, last on 23 December | works |
| `hooks/context/profile_chain.py` | Support of `conditions` | Takes the mark of `conditions` | works |
| `hooks/context/progress_email_review.py` | Binds a progress mail review to the harness reading session with a one-use receipt | Helper acceptance, writer refusal and receipt expiry pass in CI. Proof: a released helper-reviewed mail whose stored reading session matches the harness helper and differs from the writing session | unknown |
| `hooks/context/project_bridge.py` | Builds the project banner of the `project-rules` connector, a repository's rules and memory for a harness that does not load them itself, and links the repository's skills where Codex looks for them | Played on 26 December: a Codex start linked the skills of a repository, and a Claude start did not. The banner went on 24 December and came back on 29 December (#17686) | works |
| `hooks/context/project_cache.py` | Support of the consultation record: keeps its receipts apart by installation and brain | Takes the mark of the consultation record | works |
| `hooks/context/project_identity.py` | Support of the session registration and of the brain connector: names the project of a folder | Takes the mark of `broadcast` | works |
| `hooks/context/project_resources.py` | Finds a project's own enforcement and condition files | Played on 26 December: a session start told the enforcement of its repository, and none in a repository without one | works |
| `hooks/context/project_sessions.py` | Support of `brain_writer_hook` | Takes the mark of `brain_writer_hook` | works |
| `hooks/context/quarantine.py` | Support of `enforcement` | Takes the mark of `enforcement` | works |
| `hooks/context/quick_root_cron.py` | Tells a quick swarm master to set its Session Root Cron, at its start and once at each stop, and follows each firing with its reminders | Played on 31 December in a quick swarm of three agents on a hive: the master was told the exact call with its first quick swarm block and set the cron, its successor after a handover was told at its session start, a stop after the cron was deleted was refused once with the call, each firing was followed by the reminder and the crew lines, and neither engineer was ever told | works |
| `hooks/context/quick_swarm.py` | Injects only: the quick swarm block | Played on 26 December: the first prompt of a quick seat received the block, and a session with no quick seat did not. Kept by the front door master's ruling of 24 December: it hands a quick swarm seat its plan and counts its waiting messages | works |
| `hooks/context/quota_policy.py` | Refuses work after a quota handoff; adds the quota alerts | Played on 26 December: refused a command of a session marked as handed off, and let the same command through before | works |
| `hooks/context/quota_refresh.py` | Tells a session once that its quota was refreshed, so older quota warnings no longer count | Played on 26 December: a session warned at 92 percent used was told `QUOTA REFRESHED` on a newer reading of 10, and nothing on one of 95. Kept by the operator's order of 24 December | works |
| `hooks/context/quota_usage.py` | Stores the quota reading of a session and swaps a model that hit its limit | Seen on 25 December, 21:47 UTC: its quota notice with the stored reading, 45 percent of the week left, reached an expert session on a swarm hive. No swapped model seen | works |
| `hooks/context/read_only_shell.py` | Support of `no_shell_writes` | Takes the mark of `no_shell_writes` | works |
| `hooks/context/refusal_trace.py` | Records each refusal a guard makes, by guard | Seen on 26 December, 03:29 UTC: `agentihooks trace refusals` listed 19 guards of a swarm hive with their counts and last times | works |
| `hooks/context/retry_breaker.py` | Refuses the same failing call after its limit | Played on 26 December: refused a command after 10 equal failures, and let it through after 9 | works |
| `hooks/context/rules_refresh.py` | Injects only: the changed profile, once, after `agentihooks doctrine reload`; a session of a rendered home that keeps its doctrine on demand hears nothing when the text is the one it started on | Seen in a running session on 24 December. Kept by the front door master's ruling of 24 December: it speaks once after a run of the refresh command | works |
| `hooks/context/scheduled_prompts.py` | Support of `operator_mode` | Takes the mark of `operator_mode` | works |
| `hooks/context/serena_binding.py` | Support of `serena_edit_guard` | Takes the mark of `serena_edit_guard` | works |
| `hooks/context/serena_edit_guard.py` | Refuses built-in and shell edits of Python in a worktree | 100 live refusals, last on 24 December | works |
| `hooks/context/session_cron_guard.py` | Refuses a recurring schedule owned by a session, but for the Session Root Cron of a quick swarm master | Played on 26 December: refused a recurring schedule of a swarm agent, and let a one shot through | works |
| `hooks/context/session_crons.py` | Support of `quick_root_cron` | Takes the mark of `quick_root_cron` | works |
| `hooks/context/session_primitives.py` | Support of `compaction_handoff`: reads the schedules, live sub agents and open inbox items of a session and keeps its task list and background commands | Takes the mark of `compaction_handoff`. In the JSON of the Claude Code session of the `compaction_gate` row, written again at the session start after its compaction on 1 January 2027: `schedules`, `subagents` and `inbox` are empty lists, `schedules`, `live_subagents` and `open_inbox_items` under `numbers` read 0 and `gaps` is empty, so each of these three sources answered and the session held none. `tasks` and `background` are empty lists too: the session made no tool call that fills them | works |
| `hooks/context/shell_commands.py` | Support of `credential_guard` | Takes the mark of `credential_guard` | works |
| `hooks/context/sidecar_size.py` | Refuses an edit that leaves a digest, the instructions or their opening paragraph of a `doctrine.yaml` over its limit | Played on 26 December: refused a digest of 401 characters, and let one of 400 through | works |
| `hooks/context/swarm_gates.py` | Runs the swarm session gates in order; the first that answers refuses the call | 18 live refusals, last on 23 December | works |
| `hooks/context/swarm_heartbeat.py` | Support of `swarm_gates` | Takes the mark of `swarm_gates` | works |
| `hooks/context/swarm_ledger.py` | Refuses the stop of a session with open ledger events | 4 live refusals, last on 6 December | works |
| `hooks/context/swarm_pin.py` | Support of `swarm_gates` | Takes the mark of `swarm_gates` | works |
| `hooks/context/swarm_refocus.py` | Injects only: the task and phase block, once at start and after each compaction | Seen in 1123 sessions, last on 24 December. Kept by the front door master's ruling of 24 December: it hands a worker the task it claimed | works |
| `hooks/context/swarm_wait_nudge.py` | Refuses loops that poll GitHub checks | 31 live refusals, last on 24 December | works |
| `hooks/context/tool_end.py` | Support of `swarm_gates` | Takes the mark of `swarm_gates` | works |
| `hooks/context/tool_matcher.py` | Support of `conditions` | Takes the mark of `conditions` | works |
| `hooks/context/trace_sweep.py` | Support of `injection_trace` | Takes the mark of `injection_trace` | works |
| `hooks/context/venv_guard.py` | Refuses writes to a venv the project does not own | 2 live refusals on the workstation, last on 3 December | works |
| `hooks/context/version_guard.py` | Refuses edits of version fields | Played on 26 December: refused an edit of the version in `pyproject.toml`, and let an edit of the name through | works |
| `hooks/context/voice_output.py` | Speaks a summary of a reply | Played on 26 December: with voice on, a reply was sent to a stand-in voice service and handed to the player, and without the typed words `enable voice` nothing was | works |
| `hooks/context/worker_mode.py` | Support of `swarm_refocus` | Takes the mark of `swarm_refocus` | works |
| `hooks/context/written.py` | Support of `doctrine_write_guard` and `sidecar_size`: what each file of a write holds before and after it | Takes the mark of `doctrine_write_guard` | works |
| `hooks/filters` | Runs the `.filter.yaml` conditions that send text back | 3 live refusals, last on 1 December, from `ledger_ui` | works |
| `hooks/lifecycle/guard.py` | Refuses a call in a worktree or scratch folder that is being removed; adds a low disk warning | Played on 26 December: refused a command in a folder whose removal was running, and let it through once that ended | works |
| `hooks/secrets.py` | Refuses a write that holds a credential | 11 live refusals, last on 23 December | works |

## Conditions

The scripts live in `profiles/package/conditions`, `.agentihooks/conditions` and
each role's `.claude/conditions`. One name can stand in several roles. Only a
master session may change a condition.

A condition stays only with a refusal on record. On 25 December 2026 the case of
each condition with none was played on a swarm hive. The call went to the
installed hook command in a throwaway home, and for the judge conditions to the
check that `agentihooks judge` calls; nothing a call named ran. Each refused,
stripped or withheld its case and let a harmless call through, `quiet_claim` only
with the swarm set to deny. None was deleted.
The cases and their output are in
[the issue](https://github.com/the-cloud-clockwork/agentihooks/issues/16704).

On 28 December 2026 each condition was judged on its refusals since 24 December.
`bias`, `blind`, `relevance`, `identity_pin` and `no_shell_writes` were left to
end on 31 December, each with its reason in `condition-ends.json`; the others
were renewed for seven days. The figures are in
[the issue](https://github.com/the-cloud-clockwork/agentihooks/issues/17461).

Early on 2 January 2027 the kept ones were judged again and renewed to 9 January. Of
the 49 refusals of `intent_gate` then on record none was shown to be right; it
stays as the last refusal before a task closes with less than its plan. The
figures are in
[the issue](https://github.com/the-cloud-clockwork/agentihooks/issues/18144).

Later that day the operator ordered that conditions are guardrails and never
expire. Since then no condition ends by time: that renewal and the table ended nothing
any more, and the five that were left to end on 31 December run again.

| Condition | Effect | Live evidence | Mark |
|---|---|---|---|
| `bias` | Sends back a judge case that argues for an outcome, up to its round limit | Played on 25 December: a case that called its own outcome obviously right was sent back | works |
| `blind` | Strips author cues from a judge case | Played on 25 December: agent name, model and attempt number were stripped from an evidence item | works |
| `build_gate` | Refuses an edit or commit before a traced plan and outside its areas | 222 live refusals, last on 24 December | works |
| `claim_stop` | Refuses the stop of a seat that holds an open task | 421 live refusals, last on 24 December | works |
| `expert_stop` | Refuses the stop of a running expert lineage | 2 live refusals, last on 11 December | works |
| `first_read` | Refuses every tool until the seat brief is read | 1039 live refusals, last on 24 December | works |
| `first_read_mark` | Records that the seat brief was read, which opens `first_read` | A seat was refused before the read and let through after it, 24 December | works |
| `first_read_reset` | Closes `first_read` again at a new start | Played on 25 December: `first_read` let a call through, and refused the same call after a compaction | works |
| `identity_pin` | Refuses a command under another agent's name | 5 live refusals, last on 23 December | works |
| `intent_gate` | Refuses a pull request that does not fit its task; on a hive it records what the tick's verdict would refuse | 11 live refusals, last on 23 December | works |
| `ledger_ui` | Sends back ledger page text that explains instead of stating | 3 live refusals, last on 1 December | works |
| `no_code_edits` | Refuses edit tools of the read only roles | 1 live refusal on the workstation, in a master session on 2 December | works |
| `no_dev_pull_request` | Refuses a master's pull request into dev | Played on 25 December: refused `gh pr create` into dev from a slave seat, and let one into main through | works |
| `no_serena_writes` | Refuses Serena writes of the read only roles | Played on 25 December: refused a symbol replacement in each of its five roles, and let a symbol search through | works |
| `no_shell_writes` | Refuses shell writes of the `qa` and `reviewer` roles | 212 live refusals, last on 14 December | works |
| `one_push` | Refuses a push that cancels running checks | 73 live refusals, last on 13 December | works |
| `order_limit` | Refuses a new builder while a timed order or a held task has nobody on it | 1 live refusal on the workstation, on 23 December | works |
| `prompt_guard` | Refuses a command that would stop on a prompt nobody answers | 117 live refusals, last on 24 December | works |
| `push_stop` | Refuses the stop after a push with no recorded progress | 469 live refusals, last on 24 December | works |
| `quiet_claim` | Records a tool call of a claim marked quiet; refuses it when the swarm sets `quiet-gate=deny` | Played on 25 December: refused a call of a quiet claim with the swarm set to deny. On log only, the setting of that day, it wrote one row and let the call through | works |
| `relevance` | Strips evidence that does not bear on the case | Played on 25 December: an evidence item about a canteen was dropped from a case about retries | works |
| `rerun_budget` | Refuses CI reruns past the budget | 1 live refusal, last on 7 December, and 1 on the workstation, on 14 December | works |
| `subagent_budget` | Refuses sub-agents past the task's budget | 73 live refusals, last on 24 December | works |
| `ui_slop` | Sends back page code with stock generated patterns | Played on 25 December: sent back a page line that explained a number, and let one that states a value through | works |
| `watch_budget` | Refuses repeated watch calls with no action between them | 8 live refusals, last on 7 December | works |

## Bundle conditions

These scripts live in the operator's bundle repository.

| Condition | Effect | Live evidence | Mark |
|---|---|---|---|
| `ad_spend_cap` | Withholds a campaign page that shows ad spending past the cap | Played on 25 December: withheld a page with a budget of 5,000 euros, and let one with 50 through | works |
| `blank_tab_collect` | Records the tabs a browser result shows and names those left blank, which `blank_tab_guard` reads | Played on 25 December: named the blank tab of a list | works |
| `blank_tab_guard` | Refuses a window resize, a blank tab, and browser work while a blank tab is open | Played on 25 December: refused a resize, and a snapshot while a blank tab was open | works |
| `github_rules_guard` | Refuses edits of rulesets and branch protection | 3 live refusals, last on 23 December | works |
| `no_page_overwrite` | Refuses overwriting a published page | Played on 25 December: refused a render into an existing folder, and let one into a new folder through | works |
| `own_tab_first` | Refuses browser work in the operator's own tab | 2 live refusals, last on 7 December, and 2 on the workstation, last on 23 December | works |
| `own_tab_mark` | Marks the tab a session opened, so `own_tab_first` lets it work there | Played on 25 December: `own_tab_first` refused a browser call, and let it through after the session opened its own tab | works |
| `prompt_guard` | Adds the bundle's folders to the package guard of the same name | Played on 25 December: under a profile that loads only this copy, it refused a forced removal of a variable path | works |
| `review_keyword_guard` | Refuses review comments with the reserved words | Played on 25 December: refused a pull request comment with the keyword, and let one without it through | works |
| `review_resolve_guard` | Refuses resolving a review thread | Played on 25 December: refused the GraphQL call that resolves a thread, and let a read query through | works |
| `root_search_guard` | Refuses recursive searches outside the home folder | 82 live refusals, last on 24 December | works |

## Deleted

| What | What it injected | Commit |
|---|---|---|
| `hooks/tool_memory.py` | Past tool errors before a tool call | [`62553a4e3`](https://github.com/the-cloud-clockwork/agentihooks/commit/62553a4e353cdb07786fde23811147ab94b95f02) |
| `hooks/context/dep_banner.py` | A banner on each package install | [`62553a4e3`](https://github.com/the-cloud-clockwork/agentihooks/commit/62553a4e353cdb07786fde23811147ab94b95f02) |
| `hooks/context/seat_notes.py` | The seat brief reminder; `first_read` refuses instead | [`62553a4e3`](https://github.com/the-cloud-clockwork/agentihooks/commit/62553a4e353cdb07786fde23811147ab94b95f02) |
| `hooks/context/thinking_policy.py` | Effort guidance at start and a model warning on sub-agents | [`62553a4e3`](https://github.com/the-cloud-clockwork/agentihooks/commit/62553a4e353cdb07786fde23811147ab94b95f02) |
| `hooks/context/pane_guard.py` | Nothing: no code called it | [`62553a4e3`](https://github.com/the-cloud-clockwork/agentihooks/commit/62553a4e353cdb07786fde23811147ab94b95f02) |
| MCP hygiene line | A line on unused MCP servers at session start | [`62553a4e3`](https://github.com/the-cloud-clockwork/agentihooks/commit/62553a4e353cdb07786fde23811147ab94b95f02) |
| MCP tool count warning | A line on the number of MCP tools; `agentihooks mcp report` stays | [`62553a4e3`](https://github.com/the-cloud-clockwork/agentihooks/commit/62553a4e353cdb07786fde23811147ab94b95f02) |
| `hooks/context/delivery_requirements.py` | The delivery line at session start and at the end of `agentihooks init` | [`4df43eb98`](https://github.com/the-cloud-clockwork/agentihooks/commit/4df43eb989e1379ec0fcbadb9ed56d8983e2e80b) |
| `hooks/context/compact_advisor.py` | The top consumers in the status line warning; the plain warning stays | [`4df43eb98`](https://github.com/the-cloud-clockwork/agentihooks/commit/4df43eb989e1379ec0fcbadb9ed56d8983e2e80b) |
| `hooks/context/ledger_decision.py` | The plan ingest line after an accepted plan; `operator_mode` holds the binding check it had | [`4df43eb98`](https://github.com/the-cloud-clockwork/agentihooks/commit/4df43eb989e1379ec0fcbadb9ed56d8983e2e80b) |
| Start text of `hooks/context/ci_manifesto.py` | The manifestos at session start and at a sub-agent start | [`4df43eb98`](https://github.com/the-cloud-clockwork/agentihooks/commit/4df43eb989e1379ec0fcbadb9ed56d8983e2e80b) |
| `hooks/context/brain_adapter.py` | The brain's hits for the swarm task, the status and the refresh, all now from the brain connector | [`5d69f16f5`](https://github.com/the-cloud-clockwork/agentihooks/commit/5d69f16f5cd4771ec8f838a96477ce3c63e5c7a0) |
| Feed publish of `hooks/context/brain_adapter.py` | The brain feed at session start and on a count of tool calls; agents read it with the `brain_feed` tool | [`3c2872bcb`](https://github.com/the-cloud-clockwork/agentihooks/commit/3c2872bcbe0d3a13a117a227e4fd8c4f6796756f) |
| `hooks/context/amygdala_hook.py` | The brain's emergency signal at a prompt; an emergency reaches a swarm through the inbox, panic mode refuses its pushes, and agents read the brain's own incident text with the `brain_feed` tool | [`5b4d4593e`](https://github.com/the-cloud-clockwork/agentihooks/commit/5b4d4593e03916303486ae7eb8d6cf27176b0981) |
| `hooks/context/task_context.py` | The project memory pack at session start, at a sub-agent start and on a count of tool calls; agents read a project's lessons and arcs with the `kb_search` and `brain_feed` tools | [`d844c85bf`](https://github.com/the-cloud-clockwork/agentihooks/commit/d844c85bfd3dafac890dd30a1043ffd17927f069) |
| `hooks/context/project_memory.py` | Nothing by itself: it fetched the memory for the pack | [`d844c85bf`](https://github.com/the-cloud-clockwork/agentihooks/commit/d844c85bfd3dafac890dd30a1043ffd17927f069) |
| `hooks/context/project_render.py` | Nothing by itself: it drew the pack | [`d844c85bf`](https://github.com/the-cloud-clockwork/agentihooks/commit/d844c85bfd3dafac890dd30a1043ffd17927f069) |
| `hooks/context/broadcast_text.py` | Broadcast text at session start, at a prompt and around a tool call; `agentihooks broadcast`, `broadcast emit`, `channel publish`, the `channel_publish` tool and fleet timers send one inbox message to every live session that listens | [`31561aa03`](https://github.com/the-cloud-clockwork/agentihooks/commit/31561aa03e6c0f3165a04642871ea6d75dc17232) |
| `hooks/context/scheduled_broadcasts.py` | Nothing by itself: it kept the receipts of scheduled broadcast text | [`31561aa03`](https://github.com/the-cloud-clockwork/agentihooks/commit/31561aa03e6c0f3165a04642871ea6d75dc17232) |

## Quick worker questions

Quick workers use the same check for their question tool and a tool server's
elicitation. Registered launch variables or pane membership identify the worker;
the quick master and plain sessions keep their existing behavior.

The check starts in observation mode. Each attempted question writes a
`quick worker question` entry to the hook log, with mode, quick swarm, seat,
session and source. Question contents are omitted. Logging must be enabled
(`CLAUDE_HOOK_LOG_ENABLED=true`); `CLAUDE_HOOK_LOG_FILE` selects the log,
defaulting to `logs/hooks.log` under the AgentiHooks home.

Read those entries and compare their seats and sources with the actual quick
workers before enabling enforcement in the launch configuration through the
normal code delivery cycle. Set `AGENTIHOOKS_QUICK_WORKER_QUESTIONS=enforce`
only after that review. It declines both question routes, including a worker
with an old operator presence mark, and routes the worker to its quick master
inbox. An unset or other value observes. Live quick worker observations have
not yet been verified.

## Add a module or a condition

Add its row in the same change, with the effect, the live evidence and a mark.
Start with `unknown` and name the proof. `tests/test_docs_hook_modules.py` fails
when a module or condition has no row, when a row has no file, and when a module
that only injects text does not say in its row who keeps it. It also fails when a
row points at the row above or below: the table is sorted by name, so name the
module of the row you mean.
