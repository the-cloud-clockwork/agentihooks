"""A fix is done only when a session started after its release shows it, checked by code.

A fix task names one check registered here. Closing it registers the fix as pending until a receipt exists. Only the
session start path writes a receipt: a freshly started session whose start is strictly later than the moment its
agentihooks or loaded bundle checkout moved to the running revision, whose revision contains the fix's merge, runs the registered check
and records what it observed. No command, agent, master or operator writes a receipt.
"""

import contextlib
import copy
import http.client
import json
import math
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from hooks.context import profile_chain
from scripts.feature_checks import (
    agent_list_changes,
    automated_note,
    backend_master_attach,
    better_offer_first,
    brain_command,
    brain_connector_counted,
    brain_proxy_session,
    brain_server_once,
    broadcast_held,
    broadcast_record_ended,
    browser_build,
    browser_rules,
    bundle_codex_version,
    bundle_digests,
    bundle_rules_guard,
    bundle_skill_words,
    bus_backup_newest,
    canary_exit_echo,
    changelog_at_home,
    chart_old_volume,
    chart_refuses_redis,
    chart_store_every_part,
    claim_check_count,
    claim_fence_swarm,
    claim_write_rows,
    close_silent_store,
    closed_send_names,
    cluster_log_kept,
    codex_commands_across_disks,
    codex_limit_files,
    codex_limit_owner,
    comment_relay_marks,
    connector_by_home,
    controller_herdr_copy,
    controller_lost_ledger,
    controller_slow_start,
    counted_loops,
    coverage_beside_red,
    dev_log_calls,
    dev_push_at_home,
    dev_push_split,
    direct_fix_wait,
    dispatcher_launch_apart,
    docs_page_selects,
    doctrine_codex_skills,
    doctrine_installed_chain,
    duty_state_shared,
    ended_agent_sender,
    exits_together,
    expert_effort,
    expert_launch_apart,
    expert_on_fable,
    failed_pass_call,
    first_write_lists_nothing,
    fixer_pinned,
    flake_landing,
    forced_master_launch,
    forked_process_bus,
    fresh_wait_overdue,
    front_door_lease,
    front_door_taken_back,
    gate_attempt_shared,
    gate_checkout_room,
    gate_grade_times,
    gate_head_base,
    gate_missing_helper,
    gate_newest_proven,
    gate_record_kept,
    gate_reports_carried,
    gate_reuse_marks,
    gate_steps_kept,
    gate_stored_first,
    gate_unpromoted_again,
    github_reads_staging,
    github_rule_forms,
    google_secret_skipped,
    held_comment_author,
    held_draft_wake,
    hidden_test_runs,
    hive_compare_equal,
    hive_compare_refusal,
    hive_fix_close,
    hive_image_claude,
    hive_listed_repositories,
    hive_members_without_redis,
    hive_pod_order,
    hive_pod_owner,
    hive_pod_parts,
    hive_pod_terminals,
    hive_silent_store,
    hive_start_keeps_drain,
    hive_start_listed,
    home_by_address,
    hook_agent_rows,
    hosted_jobs_exist,
    hub_bus_open,
    hub_leases_together,
    hub_split_leases,
    inbox_backlog,
    inbox_wait_retry,
    install_linked_brain,
    install_record_lock,
    intent_ruling_machines,
    intent_verdict_hives,
    judge_send_backs,
    kept_result_layout,
    killed_master_wakes,
    lab_broken_batch,
    lab_build_behind,
    lab_carried_jobs,
    lab_count_base_packages,
    lab_enqueue_reads,
    lab_event_kept,
    lab_failed_unit_reason,
    lab_finder_depth,
    lab_flake_feed,
    lab_folders,
    lab_grade_links,
    lab_grade_skipped_only,
    lab_graded_commit,
    lab_grades_port,
    lab_joined_units,
    lab_kept_facts,
    lab_kept_sources,
    lab_limit_per_kind,
    lab_manifest_search,
    lab_measured_times,
    lab_mutation_beside,
    lab_mutation_cause,
    lab_native_hang,
    lab_newer_push,
    lab_nothing_to_mutate,
    lab_old_grades,
    lab_pass_line,
    lab_quiet_grades,
    lab_report_reads,
    lab_retired_checks,
    lab_rule_packs,
    lab_sandbox_daily,
    lab_semgrep_offline,
    lab_shared_listing,
    lab_shared_stats,
    lab_silent_end,
    lab_start_branches,
    lab_stats_lanes,
    lab_type_check_order,
    lab_ungraded_jobs,
    landed_branch_leaves,
    landed_commits,
    landing_new_proof,
    landings_lift_hold,
    lane_cap,
    lane_refusal_words,
    lane_settings_stored,
    late_client_opening,
    late_look_up,
    ledger_bytecode,
    ledger_first_visit,
    ledger_light_imports,
    ledger_reads_commit_first,
    ledger_release,
    ledger_stop_order,
    left_claim_ends,
    limit_expert,
    lockdown_typed_words,
    login_clock_starts,
    login_end_warned,
    login_page_clicked,
    login_renewed,
    loop_duties_short,
    lost_answer,
    lost_timer_start,
    manifest_parts_merged,
    master_crossing,
    master_lane_harness,
    master_login_refused,
    master_remote_control,
    master_resume_lock,
    master_revive_elsewhere,
    mcp_changed_code,
    mcp_lean_start,
    memory_owner_unnamed,
    memory_packs_projects,
    merge_own_gate,
    message_server_version,
    module_groups_gone,
    mutation_beside,
    mutation_copy_links,
    mutation_hang_limit,
    mutation_kept_price,
    mutation_left_files,
    mutation_lost_part,
    mutation_part_again,
    mutation_traces_reaching,
    new_store_copies,
    offer_removed_unerased,
    one_agent_count,
    one_mutation_run,
    operator_setup_no_redis,
    operator_words,
    overlay_skills,
    own_checks_wait,
    page_burst_load,
    page_keeps_focus,
    page_keeps_lab,
    page_words,
    pages_from_home,
    paneless_master,
    passing_receipt_kept,
    phases_told_together,
    plain_profile,
    plan_global_first,
    planner_canary_shell,
    plant_expected_text,
    plant_name_refused,
    plant_test_pair,
    prepush_docs_words,
    prepush_fresh_checks,
    priority_sweep_writes,
    progress_email_any_machine,
    progress_email_doc_copy,
    progress_email_hour,
    progress_email_pair,
    progress_email_store,
    promotion_close_batch,
    promotion_sonar_coverage,
    proof_own_ledger,
    proof_own_store,
    proof_tick_ledger,
    proof_wait,
    protected_grader_later_only,
    queued_refusal_told,
    queued_reply_told,
    quick_crew_names,
    quiet_dev_chart,
    quiet_flag_hives,
    quoted_message_text,
    quoted_words,
    record_sweep_pages,
    red_round_blame,
    refused_agent_token,
    registration_export,
    release_notes_cut,
    release_tag_newest,
    release_text_writer,
    remote_paneless_master,
    removed_hook_text,
    repaired_loops,
    reply_wait_stores,
    resend_refused,
    restored_store_copies,
    review_keyword_refused,
    rollout_drain_wait,
    rollout_halt,
    rollout_lost_result,
    rollout_two_pods,
    rule_landing_closes,
    scheduler_holder,
    seat_cron_slot,
    seat_cron_text,
    seat_crons_after_stop,
    seat_feed_round,
    seat_mail_stores,
    seat_timer_moves,
    seat_words_claim,
    serena_idle_loop,
    server_reload,
    session_cron_refused,
    shard_check_closing,
    shell_script_trigger,
    sidecar_guard,
    size_scan_pool,
    slave_seat_mail,
    slot_rule_words,
    smoke_limit,
    snapshots_time_index,
    sonar_findings_named,
    stack_own_database,
    stall_alert_retry,
    stand_in_mail,
    stand_in_operator_answers,
    stand_in_record,
    stats_job_count,
    status_quiet_member,
    stop_order_places,
    swarm_key_reads,
    swarm_lane_read,
    swarm_lane_row_pick,
    swarm_lane_shares,
    sweep_histories,
    time_bound,
    timed_init_env,
    timer_package_build,
    told_record,
    type_gate_borders,
    urgent_fresh_wait,
    urgent_hold_names,
    wait_ends_leases,
    waiting_line_kept,
    week_only_banner,
    week_only_caps,
    week_only_handoff,
    week_only_ranking,
    woken_slave_revive_lock,
    worker_tools_copy,
    workflow_secret_names,
)
from scripts.inbox.record_step import step
from scripts.storage.errors import NotPermitted
from scripts.swarm import (
    coverage_ruling_check,
    fresh_checks,
    full_hive_offer_check,
    hash_pages,
    herdr_resume_check,
    join_answer_check,
    lab_backlog_check,
    lab_job_charge_check,
    lab_room_check,
    lab_start_check,
    recorded_launch_check,
    records_default_check,
)
from scripts.swarm.store import ROOT, SwarmError

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands

PACKAGE = "the-cloud-clockwork/agentihooks"
FIELD = "fresh_check"
PENDING = f"{ROOT}:fresh-proof:pending"
RECEIPTS = f"{ROOT}:fresh-proof:receipts"
BUILDS = f"{ROOT}:fresh-proof:builds"
FRESH = "fresh"
STARTUP = "startup"
SOURCE = Path(__file__).resolve().parents[2]
PULL_RE = re.compile(r"^https://github\.com/([^/]+/[^/]+)/pull/(\d+)$")
COMMIT_RE = re.compile(r"^https://github\.com/([^/]+/[^/]+)/commit/([0-9a-f]{40})$")
REMOTE_RE = re.compile(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$")
REFLOG_RE = re.compile(r"\{(\d+)\}")
HISTORY = 5000
WAITS = "it waits for a session started after its release to show its fix check {check}"
UNANSWERED = (
    "stays open: the hosted ledger service did not say whether it knows the fresh session check {check}, "
    "try again in a minute"
)
SERVED_S, SERVED_TTL_S, SERVED_LOCKED_S = 3, 30, 120
SERVED: dict[str, tuple[float, frozenset[str] | None]] = {}
Runner = Callable[..., Any]


@dataclass(frozen=True)
class Runtime:
    repo: str
    revision: str
    published_ms: int


def _delivery_week() -> bool:
    from scripts.swarm import delivery_week

    pulls: list[dict[str, Any]] = [
        {
            "url": f"u{n}",
            "createdAt": "2026-12-07T00:00:00Z",
            "mergedAt": "2026-12-07T02:00:00Z",
            "commits": {"totalCount": 1, "nodes": [{"commit": {"oid": f"s{n}"}}]},
            "timelineItems": {"totalCount": 0, "nodes": []},
        }
        for n in range(3)
    ]
    runs: list[dict[str, Any]] = [
        {"id": n * 10 + k, "event": "pull_request", "head_branch": "b", "head_sha": f"s{n}", "run_attempt": 1}
        | {"created_at": "2026-12-07T01:00:00Z"}
        for n, count in enumerate((1, 1, 7))
        for k in range(count)
    ]
    report = delivery_week.compute(pulls, runs, datetime(2026, 12, 7, tzinfo=UTC))
    return (
        report["median_runs_per_merge"] == 1
        and report["merged"] == 3
        and math.isclose(report["median_hours_open"], 2.0)
    )


def _feature_restriction() -> bool:
    from scripts.swarm import change_class

    feature = {"territory": ["scripts/tick/steps"], "claimed_by": ""}
    fix = {**feature, "change": "fix"}
    return (
        change_class.held(feature, False) and not change_class.held(fix, False) and not change_class.held(feature, True)
    )


def _slave_lane_held() -> bool:
    """Whether a task held for the slave seat is not ready for a worker while a free one is, and the ledger takes a
    slave as its claimant and refuses an engineer."""
    from scripts.swarm import readiness
    from scripts.swarm_ledger import ledger_tasks

    lanes = {"held": "slave", "free": "eng"}
    rows: dict[str, Any] = {
        name: {"id": name, "title": name, "state": "open", "lane": lane} for name, lane in lanes.items()
    }
    doc: dict[str, Any] = {"overview": "o", "tasks": list(rows.values()), "phases": [], "freezes": []}
    ready: Callable[..., bool] = cast(Any, readiness).ready
    if [name for name, row in rows.items() if ready(row, rows, doc, {}, "", slug="probe")] != ["free"]:
        return False
    check: Callable[[dict[str, Any]], None] = cast(Any, ledger_tasks).check_task
    check({**rows["held"], "claimed_by": "slave@a1b2c3-0001"})
    try:
        check({**rows["held"], "claimed_by": "engineer@a1b2c3-0001"})
    except ValueError as refusal:
        return str(refusal) == ledger_tasks.SLAVE_CLAIMS
    return False


def _hive_pod_identity() -> bool:
    """Whether the hub writes the pod a launch report names on the agent record, and a quiet pod is told from the
    sibling that keeps its hive beating, each only while pod identity is switched on."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch

    from scripts.events.config import BusConfig
    from scripts.events.memory import open_bus
    from scripts.hive import account_slots, pod_identity, presence, registry
    from scripts.hub import admission

    held = {"hive": "probe", "name": "agent", "task": {"seat": "seat"}}
    launch = dict.fromkeys(account_slots.LAUNCH_DECISION, "")
    report = {"task": "t", "generation": 0, "hive": "probe", pod_identity.FIELD: "pod-0", "launch": launch}

    def played(switch: str) -> tuple[str, bool]:
        store: Any = MagicMock()
        store.redis.get.return_value = json.dumps(held)
        store.execution_occupants.return_value = {"seat": SimpleNamespace(name="agent", execution_id="e")}
        bus: Any = open_bus(BusConfig())
        with patch.dict(os.environ, {pod_identity.SETTING: switch}):
            admission.Admission(store, MagicMock(), MagicMock()).launched("probe", report)
            for beats, pod in enumerate(("pod-0", "pod-1")):
                with patch.object(registry, "member_name", return_value=pod):
                    presence.beat(bus, "probe", beats)
            quiet = presence.pod_lost(bus, "probe", "pod-0", presence.TTL_MS)
        bus.close()
        written: dict[str, str] = store.execution_registry.set_launch.call_args.args[2]
        return written.get(pod_identity.FIELD, ""), quiet

    return (played("true"), played("false")) == (("pod-0", True), ("", False))


def _relinked(named: dict[str, str], others: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    """What a task on the plan of its phase holds after a link to its own plan and after the link back."""
    from unittest.mock import MagicMock, patch

    from scripts.swarm_ledger import ledger_tasks, plan_ranges

    texts = {
        "probe:phase": "# Plan\n<!-- slice: first -->\nStep\n",
        "probe:own": "# Own\nIntro\n<!-- slice: first -->\nStep\n",
    }
    task: dict[str, Any] = {"id": "t", "lane": "eng", "phase": "p", "plan_url": "probe:phase", "plan_slice": "first"}
    task |= {"plan_lines": "2-3", "slice": "slices/phase.first"}
    ref = {"artifact": "probe:phase", "lines": "1-3"}
    doc: dict[str, Any] = {
        "plans": [{"id": name, "artifact": f"probe:{name}"} for name in ("phase", "own")],
        "phases": [{"id": "p", "plan": "plans/phase", "plan_ref": ref}],
        "slices": [{"id": "phase.first", "phase": "phases/p", "anchor": "first", "lines": "2-3"}],
        "tasks": [task, *others],
    }

    def stored(ref: dict[str, str], doc: dict[str, Any]) -> str:
        return texts[ref["artifact"]]

    context: Any = MagicMock(refused=[], meta={}, stamps={}, slug="probe", dirty=False)
    seen: list[tuple[Any, ...]] = []
    with patch.object(plan_ranges, "stored_text", side_effect=stored):
        for link in ("probe:own", "probe:phase"):
            write = {"op": "task_update", "by": "planner", "item": "tasks/t", "fields": {"plan_url": link, **named}}
            seen.append((ledger_tasks.apply(doc, write, context), task["plan_lines"], task["slice"]))
    return seen


def _plan_relinked_slice() -> bool:
    """Whether a task linked to its own plan and back takes its slice's lines in each, and its slice record back."""
    return _relinked({}, []) == [(True, "3-4", ""), (True, "2-3", "slices/phase.first")]


def _plan_relinked_named_slice() -> bool:
    """Whether a link back to the phase's plan that names the held slice gives its slice record, and is refused while
    another open task holds that slice."""
    named = {"plan_slice": "first"}
    holder = {"id": "o", "phase": "p", "plan_slice": "first", "plan_lines": "2-3"}
    free, held = _relinked(named, []), _relinked(named, [holder])
    away = (True, "3-4", "")
    return free == [away, (True, "2-3", "slices/phase.first")] and held == [away, (False, "3-4", "")]


def _receipt_rule() -> bool:
    published = Runtime("o/r", "abc", 1000)
    return not admits(published, 1000) and admits(published, 1001)


def _status_mail_open_pulls() -> bool:
    """Whether the loaded bundle's progress email keeps an open pull request in flight, keeps one whose state cannot be
    read and marks it, drops a merged one, and names no task the operator cut as a blocker."""
    from contextlib import redirect_stdout
    from io import StringIO
    from os import environ
    from unittest.mock import Mock, patch

    collect = cast(Any, fresh_checks)._progress_email_collect()
    if collect is None:
        return False
    link = "https://github.com/probe/probe/pull/"
    states = {f"{link}1": "MERGED", f"{link}2": "OPEN", f"{link}3": ""}
    rows = [("Merged", "open", f"{link}1", False), ("Open", "open", f"{link}2", False)]
    rows += [("Unreadable", "open", f"{link}3", False), ("Cut", "blocked", "", True), ("Held", "blocked", "", False)]
    names = ("title", "state", "pr_url", "out_of_scope")
    tasks = [
        {"id": f"t-probe-{row[0]}", "phase": collect.DOC_PHASE, **dict(zip(names, row, strict=True))} for row in rows
    ]
    settings = {"enabled": False, "cadence_hours": None, "recipient": "", "branch": "dev"}

    def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        state = next(states[word] for word in argv if word in states)
        return subprocess.CompletedProcess(argv, 0 if state else 1, state, "")

    printed = StringIO()
    with (
        patch.multiple(
            collect,
            subprocess=Mock(run=run),
            owner_repo=Mock(return_value="probe/probe"),
            read_doc=Mock(return_value={"body": {}}),
            swarm_data=Mock(return_value={"tasks": tasks}),
            swarm_paused=Mock(return_value=False),
            doc_changes=Mock(return_value=([], 0)),
        ),
        patch.multiple(
            collect._state,
            repo_name_from_cwd=Mock(return_value="probe"),
            read_state=Mock(return_value=settings),
            read_history=Mock(return_value={}),
        ),
        patch.dict(environ, AGENTIHOOKS_SWARM="probe"),
        redirect_stdout(printed),
    ):
        collect.main([])
    report = json.loads(printed.getvalue())
    in_flight = [(row["title"], bool(row.get("unread"))) for row in report["in_flight"]]
    blockers = [row["title"] for row in report["blockers"]]
    return in_flight == [("Open", False), ("Unreadable", True)] and blockers == ["Held"]


def _unloaded_repo_fix() -> bool:
    """Whether a fix landed in a repository no live hive loads needs no receipt, while one in a bundle a hive reports,
    and one judged while a hive has not reported, are registered as pending."""
    from unittest.mock import Mock, patch

    from scripts.hive import config, registry

    reports: dict[str, dict[str, list[str]]] = {"one": {"bundle": ["github.com/probe/loaded"]}, "two": {"bundle": []}}
    kept = Mock(hget=Mock(return_value=None))

    def waits(repo: str, known: dict[str, dict[str, list[str]]]) -> bool:
        def read(redis: Any, hive_id: str) -> dict[str, list[str]] | None:
            return known.get(hive_id)

        task = {"id": repo, "change": "fix", FIELD: "fresh-receipt-rule"}
        task["pr_url"] = f"https://github.com/probe/{repo}/pull/1"
        with (
            patch.object(registry, "hives", return_value=[{"id": name} for name in reports]),
            patch.object(registry, "live", return_value=True),
            patch.object(config, "read", read),
        ):
            return "waits for a session" in require(kept, "probe", task)

    asked = (waits("elsewhere", reports), waits("loaded", reports), waits("elsewhere", {"one": reports["one"]}))
    return asked == (False, True, True) and kept.hset.call_count == 2


def _late_store_receipt() -> bool:
    """Whether a start the store did not answer is kept, and a later tool call hands its receipts, with that start, to
    a process of its own."""
    from tempfile import TemporaryDirectory
    from types import SimpleNamespace
    from unittest.mock import Mock, call, patch

    from hooks import _async, config
    from hooks.context import fresh_receipt
    from scripts.swarm import store as stores

    clock = Mock(return_value=1000.5)
    answers = [stores.Unreachable("probe"), SimpleNamespace(redis=None)]
    with (
        TemporaryDirectory() as folder,
        patch.object(config, "AGENTIHOOKS_HOME", Path(folder)),
        patch.object(fresh_receipt, "time", SimpleNamespace(time=clock)),
        patch.object(stores, "connect", side_effect=answers) as connect,
        patch.object(_async, "fork_and_call") as fork,
        patch(f"{__name__}.record", return_value=[]) as recorded,
    ):
        try:
            fresh_receipt.run({"session_id": "probe", "source": "startup"})
        except stores.Unreachable:
            clock.return_value += fresh_receipt.GAPS_S[0]
        fresh_receipt.retry({"session_id": "probe"})
        waited = connect.call_count == 1
        later, *values = fork.call_args.args
        later(*values)
        return waited and recorded.call_args == call(None, "probe", "startup", 1_000_000)


def _thread_patch_scan_offline() -> bool:
    """Whether the shared Thread patch scan asks for no newer Semgrep version, a request a CI lab unit cannot make."""
    from scripts import ci_thread_patches

    return "--disable-version-check" in ci_thread_patches.command(ci_thread_patches.RULE)


def _hold_expiry() -> bool:
    """Whether a number that did not move retires a hold, a hold retired under another number is watched again from a new
    baseline, and a window with a landing and no pull request measures the red dev push runs per landing."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from scripts.swarm import delivery_week, hold_expiry

    def measure(metric: str, since_ms: int, until_ms: int) -> float:
        return 7.0

    now = datetime.now(UTC)
    push = {"activity_type": "push", "timestamp": now.isoformat(), "before": "a", "after": "b"}

    def answer(args: list[str], repo_dir: str, run: Runner) -> str:
        if "/activity?" in args[1]:
            return json.dumps(push)
        if "/compare/" in args[1]:
            return "1"
        heads = ["b"] if "status=failure" in args[1] else []
        return json.dumps({"total": len(heads), "heads": heads})

    spec = hold_expiry.HoldSpec("probe", "median_hours_open", hold_expiry.DOWN, hold_expiry.GITHUB)
    old = {"metric": "merged", "activated_ms": 0, "baseline": 3.0, "status": hold_expiry.RETIRED}
    kept: dict[str, str] = {f"{hold_expiry.KEY}:probe": json.dumps(old)}
    store = SimpleNamespace(get=kept.get, set=kept.__setitem__)
    hold_expiry.evaluate(store, 1, measure, {"probe": spec})
    watch = hold_expiry.state(store, "probe")
    until = int(now.timestamp() * 1000) + 1000
    with patch.object(delivery_week, "READS", SimpleNamespace(_gh=answer)):
        read = hold_expiry.github_measure("o/r")(hold_expiry.RED_PER_LANDING, until - hold_expiry.WINDOW_MS, until)
    return (
        hold_expiry.judged(spec, 10.0, 10.0) == hold_expiry.RETIRED
        and hold_expiry.judged(spec, 10.0, 4.0) == hold_expiry.KEPT
        and watch["status"] == hold_expiry.WATCHING
        and math.isclose(watch["baseline"], 7.0)
        and read is not None
        and math.isclose(read, 1.0)
    )


def _root_slot_count() -> bool:
    from types import SimpleNamespace

    from scripts.swarm import admission_view, readiness
    from scripts.swarm.health import focus_check
    from scripts.swarm.store import SwarmConfig

    rows: list[dict[str, Any]] = [
        {"id": f"w{n}", "phase": "p1", "state": "open", "lane": "eng", "hive": readiness.ROOT} for n in range(3)
    ]
    rows[2]["phase"] = "p2"
    doc: dict[str, Any] = {"tasks": rows, "phases": [{"id": "p1"}, {"id": "p2", "out_of_scope": True}]}
    reads: list[str] = []

    def config(slug: str) -> SwarmConfig:
        return SwarmConfig(slug, "/repo", 1, 1)

    def tasks_where(slug: str, **filters: Any) -> list[dict[str, Any]]:
        return rows if filters.get("pinned") else []

    def judged(slug: str, target: str) -> Any:
        reads.append(target)
        return focus_check.read(doc, f"focus/{target}", "", 0, slug)

    view = admission_view.Narrow(
        lambda: cast(Any, SimpleNamespace(config=config)),
        SimpleNamespace(tasks_where=tasks_where, focus_verdicts=judged),
        cast(Any, None),
        claims=lambda store, slug: lambda task_id: False,
        admitting=lambda store, slug, config, found: lambda task: True,
    )
    return view.waiting("probe", lambda: []) == 2 and len(reads) == 1


def _hive_start_probe() -> bool:
    """Whether a first start probe reading with a pod not ready leaves the scratch lease for a passing retry to free."""
    from types import SimpleNamespace

    from scripts.hive import rollout

    labels = {"matchLabels": {"app": "probe"}}
    owner = [{"uid": "set"}]
    leases: list[dict[str, Any]] = [{"metadata": {}, "spec": {"holderIdentity": "probe"}}]
    readings = ["False"]

    def request(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if "/leases/" in path:
            if body is not None:
                leases.append(body)
            return copy.deepcopy(leases[-1])
        if "/replicasets" in path:
            revision = {rollout.REVISION_ANNOTATION: "1"}
            return {
                "items": [{"metadata": {"uid": "set", "ownerReferences": [{"uid": "hive"}], "annotations": revision}}]
            }
        if "/pods" in path:
            ready = readings.pop() if readings else "True"
            status = {
                "phase": "Running",
                "conditions": [{"type": "Ready", "status": ready}],
                "containerStatuses": [{"ready": True}],
            }
            return {"items": [{"metadata": {"name": "worker", "ownerReferences": owner}, "status": status}]}
        counts = dict.fromkeys(("observedGeneration", "updatedReplicas", "readyReplicas", "availableReplicas"), 1)
        metadata = {"uid": "hive", "generation": 1, "annotations": {rollout.REVISION_ANNOTATION: "1"}}
        return {"metadata": metadata, "spec": {"replicas": 1, "selector": labels}, "status": counts}

    def released() -> bool:
        try:
            rollout.release(cast(Any, SimpleNamespace(request=request)), "n", "l", "probe", "n", "w", 0.01)
        except RuntimeError:
            return False
        return not leases[-1]["spec"]["holderIdentity"]

    return not released() and released()


def _fast_to_dev(package: Path = SOURCE / "profiles" / "package") -> bool:
    """Whether the shipped branch model holds the rule Fast to dev, gate at main and the tiers rule derives from it."""
    title = "Fast to dev, gate at main"
    model = (package / "manifestos" / "CI-MANIFESTO.md").read_text(encoding="utf-8")
    tiers = (package / "rules" / "delivery-tiers.md").read_text(encoding="utf-8")
    return f"\n**{title}**" in model.partition("\n## 3. ")[2].partition("\n## ")[0] and title in tiers


def _branch_lanes_checkout() -> bool:
    from scripts import ci_checkout_imports

    return not ci_checkout_imports.absent(SOURCE)


def _changed_tests_one_fetch() -> bool:
    """Whether the list of changed tests, made in a clone that left old contents behind, is right and took one fetch."""
    from tempfile import TemporaryDirectory
    from unittest.mock import patch

    from scripts.ci_mutation import scope

    plain = ("user.name=probe", "user.email=probe@example.invalid", "commit.gpgsign=false", "core.hooksPath=/dev/null")
    options = [part for setting in plain for part in ("-c", setting)]
    names = [f"tests/test_{number}.py" for number in range(3)]
    with TemporaryDirectory() as folder:
        source, clone, trace = (Path(folder) / name for name in ("source", "clone", "trace"))
        (source / "tests").mkdir(parents=True)

        def git(*words: str) -> None:
            subprocess.run(["git", *options, "-C", str(source), *words], check=True, capture_output=True, timeout=30)

        git("init", "-q", "-b", "dev")
        git("config", "uploadpack.allowFilter", "true")
        git("config", "uploadpack.allowAnySHA1InWant", "true")
        for value in range(2):
            for name in names:
                (source / name).write_text(f"def test_it():\n    assert {value}, {name!r}\n")
            git("add", ".")
            git("commit", "-q", "-m", "probe")
        git("clone", "-q", "--filter=blob:none", source.as_uri(), str(clone))
        with patch.dict(os.environ, {"GIT_TRACE2_EVENT": str(trace)}):
            found = scope.branch_tests(clone, "HEAD~1", "HEAD")
        events = [json.loads(line) for line in trace.read_text().splitlines()]
    fetches = [event for event in events if event["event"] == "child_start" and "fetch" in event["argv"]]
    return found == tuple(f"{name}::test_it" for name in names) and len(fetches) == 1


def _load_shard_median_ratio() -> bool:
    from scripts import ci_load_ratio

    noisy = ([1.000, 0.994, 0.907, 0.999, 1.264], [1.113, 0.982, 0.995, 1.013, 1.005])
    return (
        all(not ci_load_ratio.grade(ratios, 1.1) for ratios in noisy)
        and bool(ci_load_ratio.grade([1.15] * 5, 1.1))
        and bool(ci_load_ratio.grade([1.0] * 4, 1.1))
        and bool(ci_load_ratio.grade([1.0] * 4 + [None], 1.1))
    )


def _ledger_life_leftovers() -> bool:
    from tempfile import TemporaryDirectory
    from unittest.mock import patch

    from hooks.context import keep_going
    from scripts.swarm_ledger import storage

    hook: Any = keep_going
    boundary = json.dumps({"type": "system", "subtype": hook.BOUNDARY})
    with TemporaryDirectory() as folder:
        rows = storage.ledger_life_probe(Path(folder))
        transcript = Path(folder) / "session.jsonl"
        transcript.write_text(f"unreadable {hook.BOUNDARY}\n{boundary}\n")
        with patch.object(hook.common, "log") as logged:
            closes = hook._own_boundary(transcript, 0)
        return [row["created_at"] for row in rows] == [None] and closes and logged.called


def _quota_pass_recovery() -> bool:
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock, patch

    from scripts.swarm import capacity, quota_notice, tick
    from scripts.tick import cpu_worker, quota_path
    from scripts.tick.deadline import Deadline

    reset = 1798329599
    readings: list[int] = []

    def moving(*args: Any) -> dict[str, Any]:
        readings.append(reset + len(readings) * 7 * 24 * 3600)
        return {"prepared": {}, "numeric": {"week_resets_at": readings[-1]}, "details": {}}

    runtime = SimpleNamespace(quota_snapshot=None, quota_accept=Mock(return_value={}))
    reply = SimpleNamespace(value={}, pid=0, cpu_s=0.0)
    with (
        patch.object(tick, "PLACING", nullcontext()),
        patch.object(tick.panic, "state", Mock(return_value=None)),
        patch.object(quota_path, "gather", moving),
        patch.object(cpu_worker.WORKER, "run", Mock(return_value=reply)),
        patch.object(capacity, "apply", Mock(return_value=["stored"])),
        patch.object(quota_notice, "notices", Mock(return_value=[])),
    ):
        store = SimpleNamespace(config=Mock(return_value=None), agents=Mock(return_value=[]))
        stored = quota_path.refresh("probe", None, store, None, runtime, 0, Deadline.after(60))
    return stored == ["stored"] and readings == [reset]


def _slave_reply_route() -> bool:
    from types import SimpleNamespace
    from unittest.mock import patch

    from scripts.inbox.seats import Occupancy, SeatRegistry
    from scripts.swarm.store import RedisStore
    from scripts.swarm_v2 import slave_seats, stand_in

    name = "slave@abcdef-0001"

    def routed(state: str) -> str:
        agents = [SimpleNamespace(name=name, state=state)]
        with (
            patch.object(SeatRegistry, "known_seat", return_value="slave@probe-swarm"),
            patch.object(SeatRegistry, "occupant", return_value=Occupancy(name, 1)),
            patch.object(RedisStore, "agents", return_value=agents),
            patch.object(stand_in, "current", return_value=stand_in.StandIn()),
        ):
            return slave_seats.reroute_item(object(), "engineer@abcdef-0002", name)

    return (routed("working"), routed("ended")) == (name, "master@probe-swarm")


def _memory_packs_by_owner() -> bool:
    """Whether a context pack and a lesson made from sessions of two owners open with the right to both, and answer a
    reader of one owner as if they did not exist."""
    from tempfile import TemporaryDirectory

    from hooks.memory import revocation
    from hooks.memory.api.ingest import Grant, stored_identity
    from hooks.memory.catalog import Catalog, SessionSource

    def read(projects: list[str], key: str) -> list[str]:
        answers: list[str] = []
        for reader in (stored.pack, stored.lesson):
            try:
                answers.append(str(reader(Grant("probe", "probe", frozenset(projects)), "probe", key)["text"]))
            except revocation.Withheld as error:
                answers.append(f"withheld: {error}")
        return answers

    owners = ["probe/a", "probe/b"]
    sessions = [stored_identity(owner, "session") for owner in owners]
    with TemporaryDirectory() as folder:
        catalog: Any = Catalog(Path(folder) / "catalog.sqlite3")
        for uid in sessions:
            catalog.register(SessionSource("probe", uid, "g", "claude", uid, "retain-until-deleted"))
        stored: Any = cast(Any, revocation).Propagator(catalog)
        stored.put_pack("probe", "held", {"text": "held"}, sessions)
        stored.put_lesson("probe", "held", "held", sessions)
        opened, missing = read(owners, "held"), read(owners, "missing")
        narrow = [read([owner], "held") for owner in owners]
        catalog.close()
    return opened == ["held", "held"] and narrow == [missing, missing]


def _hive_request_names_pod() -> bool:
    """Whether a hive names its pod in its refresh and join requests while pod identity is on, and in neither while it
    is off."""
    from tempfile import TemporaryDirectory
    from unittest.mock import patch

    from scripts.hive import auth, cli, join, registry

    grant = {"id": "probe", "redis_url": ""}

    def posted(switch: str) -> list[Any]:
        with TemporaryDirectory() as folder, patch.object(cli, "_post", return_value=grant) as post:
            environ = {
                "AGENTIHOOKS_HOME": folder,
                "AGENTIHOOKS_HIVE_URL": "https://probe",
                "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL": "probe",
                "AGENTIHOOKS_HIVE_POD_IDENTITY": switch,
            }
            cli.refresh_env(environ)
            join.enroll(Path(folder) / auth.ENV_FILE, environ)
        return [made.args[2] for made in post.call_args_list]

    plain = {"ledger_credential": "probe"}
    return posted("") == [plain] * 2 and posted("true") == [{**plain, "member": registry.member_name()}] * 2


def _slave_placement_refusal() -> bool:
    from unittest.mock import Mock, patch

    from scripts.swarm.store import AgentRecord, SwarmConfig
    from scripts.swarm_v2 import slave_seats

    values: dict[str, str] = {}

    def keep(key: str, seat: str, value: str) -> None:
        values[seat] = value

    master = AgentRecord("probe-master", "master", "master", harness="claude", model="model", effort="high")
    replies: dict[str, Any] = {
        "agents.return_value": [master],
        "key.return_value": "slave-respawn",
        "redis.hgetall.return_value": values,
        "redis.hset.side_effect": keep,
    }
    store = cast(Any, Mock(**replies))
    refusal = "no live hive takes slave"
    room = "no hive for slave has room: full"

    def answering(text: str) -> Mock:
        return Mock(placement_refusal=Mock(return_value=text))

    config = SwarmConfig("probe", "/repo", 1, 1)
    payload = {"master": master.name}
    with patch.object(slave_seats.masters, "held", return_value={"master@probe": master.name}):
        refused = slave_seats.launch("probe", config, store, answering(refusal), "slave", payload, 1)
        before = dict(values)
        waited = slave_seats.launch("probe", config, store, answering(room), "slave", payload, 2)
    record = slave_seats.respawn_records(store, "probe").get("slave@probe", {})
    return (
        refused == refusal
        and waited == room
        and record.get("failures") == 1
        and record.get("since_ms") == 1
        and record.get("next_ms") == 60_001
        and record.get("error") == refusal
        and values == before
    )


def _fable_swarm_launch() -> bool:
    from contextlib import redirect_stderr
    from io import StringIO
    from tempfile import TemporaryDirectory
    from unittest.mock import Mock, patch

    from scripts import claude_quota_balancer as quota
    from scripts.swarm import default_models, store

    raw = {"slug": "probe", "repo": "/repo", "max_eng": "1", "max_ci": "1", "state": "open", "claude_model": "sonnet"}
    replies: dict[str, Any] = {"hgetall.return_value": raw}
    client = Mock(**replies)
    empty: dict[str, Any] = {"hgetall.return_value": {}}
    general = Mock(**empty)
    fallback = default_models.DEFAULTS["claude"]
    with TemporaryDirectory() as home:
        environment = {"CLAUDE_CONFIG_DIR": home, "AGENTIHOOKS_SWARM": "probe"}
        args = ["--model=fable", "--resume"]

        def observes(expected: str) -> bool:
            output = StringIO()
            with redirect_stderr(output):
                launched = quota.model_launch_args(args, "__fresh_fable_probe__", environment)
            lines = output.getvalue().splitlines()
            return (
                launched == ["--resume", "--model", expected]
                and len(lines) == 1
                and "Fable" in lines[0]
                and f"launching {expected}" in lines[0]
            )

        with (
            patch.object(store, "shared_client", return_value=general),
            patch.object(store, "redis_client", return_value=client) as reader,
            patch.object(quota, "cached_observations", return_value=[]),
        ):
            if not observes("sonnet"):
                return False
            client.configure_mock(**{"hgetall.return_value": {}})
            if not observes(fallback):
                return False
            reader.configure_mock(side_effect=RuntimeError("store unavailable"))
            if not observes(fallback):
                return False
            with patch.object(quota, "model_eligibility", return_value=(True, "")):
                output = StringIO()
                with redirect_stderr(output):
                    launched = quota.model_launch_args(args, "__fresh_fable_probe__", environment)
                return launched == args and not output.getvalue()


def _seat_launch_lines_kept() -> bool:
    """Whether the result line of a seat launch stays stored when the step that read it fails and until the pass takes
    the return of the step that reports it, and is reported no more after that."""
    from contextlib import suppress
    from types import SimpleNamespace

    from scripts.swarm import launch_lines
    from scripts.tick.step import Write

    told = ["probe launch failed"]
    rows = [json.dumps(told)]
    removals: list[Write] = []

    def key(*parts: str) -> str:
        return ":".join(parts)

    def lrange(name: str, start: int, end: int) -> list[str]:
        return list(rows)

    def ltrim(name: str, start: int, end: int) -> None:
        del rows[:start]

    def failing() -> list[str]:
        raise TimeoutError

    store = SimpleNamespace(key=key, redis=SimpleNamespace(lrange=lrange, ltrim=ltrim))
    token = launch_lines.REMOVALS.set(removals)
    try:
        with suppress(TimeoutError):
            launch_lines.reporting(store, "probe", "slave", failing)
        reported = launch_lines.reporting(store, "probe", "slave", list)
        kept = len(rows)
        for removal in removals:
            launch_lines.remove(store, removal)
        return (reported, kept, launch_lines.reporting(store, "probe", "slave", list)) == (told, 1, [])
    finally:
        launch_lines.REMOVALS.reset(token)


def _agent_member_unwritten() -> bool:
    """Whether an updated agent record without a pod name is stored with no member key, which an older reader refuses,
    and one with a name keeps it."""
    from dataclasses import replace
    from unittest.mock import Mock, patch

    from scripts.swarm import lease
    from scripts.swarm.execution import ExecutionRegistry
    from scripts.swarm.store import AgentRecord

    def stored(member: str) -> dict[str, Any]:
        agent = AgentRecord(
            "probe", "eng", "probe", seat="eng-1@probe", execution_id="probe", generation=1, member=member
        )
        doc: dict[str, Any] = {"executions": {"probe": agent.row()}, "archive": {}, "intents": {}}

        def fenced(_store: object, _slug: str, _epoch: object, change: Callable[[dict[str, Any]], Any]) -> Any:
            return change(doc)

        with patch.object(lease, "fenced", fenced):
            ExecutionRegistry(Mock()).update("probe", replace(agent, pane_id="w1:p1"))
        return cast(dict[str, Any], doc["executions"]["probe"])

    bare, named = stored(""), stored("probe-0")
    return "member" not in bare and bare["pane_id"] == "w1:p1" and AgentRecord(**named).member == "probe-0"


def _doctor_dev_workflow_no_checkout() -> bool:
    """Whether the Doctor finds a red dev workflow by the repository name in the settings of a swarm whose checkout
    folder is missing, and reports a failed read as a failed detector."""
    from functools import partial
    from types import SimpleNamespace
    from unittest.mock import Mock, patch

    from scripts.doctor import ci, ci_read, detect
    from scripts.swarm.store import SwarmConfig

    config = SwarmConfig("probe", "/gone", 1, 0, repo_origin="github.com/o/r")
    store = SimpleNamespace(redis=Mock(), config=Mock(return_value=config))
    red = {"name": "probe", "path": ".github/workflows/probe.yml", "conclusion": "failure"}
    runs = [red | {"id": number, "created_at": "", "html_url": ""} for number in range(ci.DEV_STREAK)]

    def answers(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if "cwd" in options or options["env"]["GH_REPO"] != "o/r":
            raise FileNotFoundError(options.get("cwd"))
        rows = runs if command[2] == ci_read.DEV_PUSHES else []
        return subprocess.CompletedProcess(command, 0, "\n".join(map(json.dumps, rows)), "")

    def read(run: Runner) -> tuple[list[str], list[str]]:
        with patch.object(ci_read, "dev_pushes", partial(cast(Any, ci_read).dev_pushes, run=run)):
            reader = detect.readers(store, None, "probe", 1, environ={})["dev workflow"]
            found, failed = cast(Any, detect).collect({"dev workflow": reader})
        return [finding.id for finding in found], [line.split(": ")[1] for line in failed]

    down = Mock(side_effect=subprocess.CalledProcessError(1, "gh"))
    return read(answers) == (["red-dev-workflow/probe.yml"], []) and read(down) == ([], ["CalledProcessError"])


class _LabRecords:
    """The records of the lab's bucket in a dict, counting the ones a read is sent."""

    def __init__(self) -> None:
        from types import SimpleNamespace

        self.bus = SimpleNamespace(_nc=SimpleNamespace(stats={"reconnects": 0}, is_connected=True))
        self.logins, self.sent, self._revision, self._held = self, 0, 0, dict[str, Any]()

    def put(self, key: str, value: bytes | None) -> None:
        from scripts.inbox.records import Record

        self._revision += 1
        self._held[key] = Record(value, self._revision)

    def get(self, key: str) -> Any:
        return self.many([key])[key]

    def many(self, keys: list[str]) -> dict[str, Any]:
        from scripts.inbox.records import Record

        self.sent += len(keys)
        return {key: self._held.get(key, Record(None, 0)) for key in keys}

    def at_once(self, keys: list[str]) -> tuple[dict[str, Any], bool]:
        return self.many(keys), True

    def below(self, root: str, beside: str = "", revision: int = 0) -> dict[str, Any]:
        return self.since(root, 0, revision)

    def since(self, root: str, after: int, revision: int) -> dict[str, Any]:
        return self.many(
            [key for key, one in self._held.items() if key.startswith(f"{root}.") and one.revision > after]
        )

    def now_ms(self) -> int:
        return 1_800_000_000_000

    def verify(self, step: Any, keys: list[str]) -> None:
        self.sent += len(keys)

    def commit(self, step: Any) -> None:
        for key, write in {**step.fresh, **step.unchecked, **step.writes}.items():
            self.put(key, write.value)


def _lab_client(records: _LabRecords) -> Any:
    """Return a store client over the lab's records in memory."""
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient

    records.put(GATE, ON_RECORDS.encode())
    return StoreClient(lambda: cast(Any, records))


def _lab_queue_reads_changes() -> bool:
    """Whether an ask of a lab worker after one claim is sent a few records and names the same jobs in order without the
    claimed one, and the whole queue is read again once the connection was lost."""
    from scripts.ci_lab.queue import Queue
    from scripts.ci_lab.units import Unit
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient

    records, waiting = _LabRecords(), 450
    records.put(GATE, ON_RECORDS.encode())
    jobs = Queue(StoreClient(lambda: cast(Any, records)))

    def walk() -> tuple[list[str], int]:
        before = records.sent
        found = [name for name, read in jobs.waiting() if read() is not None]
        return found, records.sent - before

    names = jobs.enqueue([Unit("test", f"u{number}", ("tests/a.py::t",), "") for number in range(waiting)], "head", {})
    first, _ = walk()
    job = jobs.job(names[0])
    claimed = job is not None and jobs.claim(job, "worker", "token", 100, 50)
    after, changed = walk()
    records.bus._nc.stats["reconnects"] += 1
    again, whole = walk()
    return claimed and first == names and after == again == names[1:] and changed < 10 and whole > waiting


def _lab_keep_reads_changes() -> bool:
    """Whether the lab scheduler stores a changed grade of many units from the copy its pass read, sent a few records,
    and another scheduler reads that grade whole."""
    from scripts.ci_lab import scheduler
    from scripts.ci_lab.grade_state import Slot, State

    records, units = _LabRecords(), {f"test:{number}": Slot("test", str(number), []) for number in range(450)}
    lab: Any = scheduler.Scheduler
    engine, other = (lab(_lab_client(records), None, None, None) for _ in range(2))
    state = State("run", "o/r", "a" * 40, "b" * 40, 0, "lane", "", "", scheduler.Flags(), {}, [], units=units)
    engine.save(state)
    engine.grade("run")
    before = records.sent
    state.hold = 7
    engine._keep(state)
    return records.sent - before < 40 and other.grade("run") == state


def _lab_load_reads_changes() -> bool:
    """Whether a second load build of the lab scheduler with nothing changed gives the same figures from a few records,
    one after a claim counts that unit as running, and one after a lost connection reads every waiting unit again."""
    from scripts.ci_lab import scheduler
    from scripts.ci_lab.units import Priority, Unit

    records, waiting = _LabRecords(), 450
    client = _lab_client(records)
    engine = scheduler.Scheduler(client, *cast(Any, (None, None, None)))
    units = [Unit("test", f"u{number}", ("tests/a.py::t",), "") for number in range(waiting)]
    names = engine.queue.enqueue(units, "head", {})
    grade = {"revision": 1, "tier": int(Priority.PROMOTION), "hits": 0, "jobs": names}
    client.hset(scheduler.RECORDS, "grade", json.dumps(grade))
    client.hset(scheduler.REVISIONS, "grade", 1)
    client.sadd(scheduler.LIVE, "grade")

    def built() -> tuple[Any, int]:
        before = records.sent
        load = engine.load(1000)
        return load, records.sent - before

    first, _ = built()
    again, quiet = built()
    job = engine.queue.job(names[0])
    claimed = job is not None and engine.queue.claim(job, "worker", "token", 100, 50)
    after, changed = built()
    records.bus._nc.stats["reconnects"] += 1
    whole, sent = built()
    counted = first == again and dict(first.pending_slots) == {"promotion": waiting}
    moved = claimed and after == whole and dict(after.pending_slots) == {"promotion": waiting - 1}
    return counted and moved and dict(after.running) == {"promotion": 1} and max(quiet, changed) < 40 and sent > waiting


CHECKS: dict[str, Callable[[], bool]] = {
    "agent-list-reads-changes": agent_list_changes.followed,
    "agent-member-unwritten": _agent_member_unwritten,
    "another-seat-mail-stores": seat_mail_stores.named,
    "automated-note-sent-once": automated_note.sent_once,
    "backend-master-attach": backend_master_attach.attached,
    "better-offer-first": better_offer_first.taken_first,
    "block-survives-silent-store": close_silent_store.block_survives,
    "blocked-task-reopens": fresh_checks.blocked_task_reopens,
    "brain-command-asks-connector": brain_command.asks_connector,
    "brain-connector-counted": brain_connector_counted.counted,
    "brain-proxy-refused-session": brain_proxy_session.kept,
    "brain-server-once-per-home": brain_server_once.lists_brain_once,
    "branch-lanes-checkout-imports": _branch_lanes_checkout,
    "broadcast-record-forgets-ended-session": broadcast_record_ended.forgets,
    "browser-build-environment": browser_build.judged,
    "browser-rules-told-once": browser_rules.told_once,
    "bundle-codex-version-checked": bundle_codex_version.refused,
    "bundle-doctrine-digested": bundle_digests.digested,
    "bundle-enforcement-ends": fresh_checks.bundle_enforcement_ends,
    "bundle-github-rules-guarded": bundle_rules_guard.judged,
    "bundle-skill-round-words": bundle_skill_words.free_of_rounds,
    "bus-backup-newest-copy": bus_backup_newest.told,
    "canary-exit-echo": canary_exit_echo.passes,
    "changed-tests-one-fetch": _changed_tests_one_fetch,
    "chart-old-volume-stops": chart_old_volume.stops,
    "chart-refuses-redis": chart_refuses_redis.refused,
    "chart-store-every-part": chart_store_every_part.told,
    "claim-check-answers-in-time": claim_check_count.told,
    "claim-fence-own-swarm": claim_fence_swarm.told,
    "claim-write-few-rows": claim_write_rows.few_rows,
    "cleanup-batched-reads": fresh_checks.cleanup_batched_reads,
    "close-survives-silent-store": close_silent_store.survives,
    "closed-message-leaves-no-send-name": closed_send_names.ended,
    "codex-commands-across-disks": codex_commands_across_disks.copied,
    "codex-ended-rows": fresh_checks.codex_ended_rows,
    "codex-limit-bounds-repository-files": codex_limit_files.named,
    "codex-limit-keeps-his-value": codex_limit_owner.kept,
    "comment-relay-marks": comment_relay_marks.refused,
    "commit-close-outcome": fresh_checks.commit_close_outcome,
    "connector-by-home-only": connector_by_home.by_home,
    "counted-check-loop-refused": counted_loops.refused,
    "seat-github-wait-refused": counted_loops.seats_refused,
    "controller-herdr-registry-copy": controller_herdr_copy.released,
    "controller-skips-lost-ledger": controller_lost_ledger.ticks_on,
    "controller-start-slow-store": controller_slow_start.rides_out,
    "cut-holds-and-groups": fresh_checks.cut_holds_and_groups,
    "delivery-week-median": _delivery_week,
    "direct-fix-waits-alone": direct_fix_wait.alone,
    "direct-landing-ends-flake": flake_landing.settled,
    "dispatcher-launch-apart": dispatcher_launch_apart.apart,
    "docs-page-selects-check": docs_page_selects.selected,
    "doctor-dev-workflow-no-checkout": _doctor_dev_workflow_no_checkout,
    "doctrine-check-codex-skills": doctrine_codex_skills.read,
    "doctrine-check-installed-chain": doctrine_installed_chain.read,
    "duty-state-shared": duty_state_shared.shared,
    "done-recheck-dev-commit": fresh_checks.done_recheck_dev_commit,
    "documentation-own-evidence": fresh_checks.documentation_own_evidence,
    "ended-agent-sender-told": ended_agent_sender.told_once,
    "exits-batched-reads": fresh_checks.exits_batched_reads,
    "exits-read-together": exits_together.read_together,
    "expert-effort-kept": expert_effort.kept,
    "expert-landing-and-note": fresh_checks.expert_landing_and_note,
    "expert-launch-apart": expert_launch_apart.apart,
    "expert-room-hold": fresh_checks.expert_room_hold,
    "expert-room-leaves-offers": full_hive_offer_check.expert_room_left,
    "expert-runs-on-fable": expert_on_fable.held,
    "failed-pass-names-call": failed_pass_call.named,
    "fast-to-dev-rule": _fast_to_dev,
    "fable-swarm-launch": _fable_swarm_launch,
    "feature-restriction": _feature_restriction,
    "first-write-lists-nothing": first_write_lists_nothing.held,
    "fix-check-asks-service": fresh_checks.fix_check_asks_service,
    "fix-check-names-command": fresh_checks.fix_check_names_command,
    "fresh-receipt-rule": _receipt_rule,
    "fresh-wait-overdue": fresh_wait_overdue.raised,
    "front-door-lease": front_door_lease.stops_and_returns,
    "front-door-taken-back": front_door_taken_back.counted,
    "full-hive-takes-no-offer": full_hive_offer_check.left_to_others,
    "github-reads-own-staging": github_reads_staging.whole,
    "github-rule-hidden-forms": github_rule_forms.refused,
    "google-secret-skipped": google_secret_skipped.skipped,
    "graphql-protection-refused": fresh_checks.graphql_protection_refused,
    "hand-started-master-record": fresh_checks.hand_started_master_record,
    "hive-code-names": fresh_checks.hive_code_names,
    "hive-compare-equal": hive_compare_equal.tells_needed_name,
    "hive-compare-refusal": hive_compare_refusal.refused,
    "hive-fix-close-waits": hive_fix_close.waits,
    "hive-gone-pod-fence": hive_pod_owner.gone_pod_fence,
    "hive-holds-listed-repositories": hive_listed_repositories.holds,
    "hive-image-claude-names-opus": hive_image_claude.named,
    "hive-image-release": fresh_checks.hive_image_release,
    "hive-members-without-redis": hive_members_without_redis.holds,
    "hive-one-pod-resume": hive_pod_owner.one_pod_resume,
    "hive-pod-identity": _hive_pod_identity,
    "hive-pod-order": hive_pod_order.in_order,
    "hive-pod-owner-acts": hive_pod_owner.left_to_owner,
    "hive-pod-parts": hive_pod_parts.read_as_one,
    "hive-proof-cluster-log": cluster_log_kept.kept,
    "hive-proof-failed-start": cluster_log_kept.ends_at_once,
    "hive-release-heals-lost-result": rollout_lost_result.healed,
    "hive-release-waits-for-drain": rollout_drain_wait.waited_out,
    "hive-rollout-start-probe": _hive_start_probe,
    "hive-silent-store": hive_silent_store.beats_again,
    "hive-store-outage": fresh_checks.hive_store_outage,
    "home-served-by-address": home_by_address.served,
    "ledger-equivalence-holds-the-release": ledger_release.held,
    "ledger-first-visit-warm": ledger_first_visit.read_ahead,
    "ledger-light-imports": ledger_light_imports.light,
    "ledger-reads-commit-first": ledger_reads_commit_first.ended,
    "ledger-start-from-bytecode": ledger_bytecode.kept,
    "ledger-stop-order-kept": ledger_stop_order.kept,
    "hold-expiry-verdict": _hold_expiry,
    "host-copy-in-pieces": fresh_checks.host_copy_in_pieces,
    "hosted-jobs-still-exist": hosted_jobs_exist.kept,
    "hook-caches-without-redis": fresh_checks.hook_caches_without_redis,
    "hooks-read-own-rows": hook_agent_rows.by_name,
    "hub-bus-open-before-ready": hub_bus_open.before_ready,
    "hub-leases-side-by-side": hub_leases_together.together,
    "hub-split-leases-one-home": hub_split_leases.one_home,
    "how-we-work-open": fresh_checks.how_we_work_open,
    "inbox-backlog-one-list": inbox_backlog.listed,
    "inbox-every-hive": fresh_checks.inbox_every_hive,
    "inbox-wait-tries-again": inbox_wait_retry.goes_on,
    "install-keeps-linked-brain": install_linked_brain.kept,
    "install-record-lock": install_record_lock.held,
    "intent-own-text": fresh_checks.intent_own_text,
    "intent-ruling-every-machine": intent_ruling_machines.reached,
    "intent-verdict-over-hives": intent_verdict_hives.reached,
    "join-check-small-read": fresh_checks.join_check_small_read,
    "join-reports-open-only": fresh_checks.join_reports_open_only,
    "judge-send-backs-per-case": judge_send_backs.counted_per_case,
    "manifesto-runner-pools": fresh_checks.manifesto_runner_pools,
    "master-count-lanes": fresh_checks.master_count_lanes,
    "master-crossing-message": master_crossing.crosses,
    "master-fallback-slow-start": fresh_checks.master_fallback_slow_start,
    "master-fence-before-fallback": fresh_checks.master_fence_before_fallback,
    "master-google-grant": fresh_checks.master_google_grant,
    "master-google-launch": fresh_checks.master_google_launch,
    "master-lane-harness": master_lane_harness.holds,
    "master-loop-pooled-item": fresh_checks.master_loop_pooled_item,
    "master-remote-control-seats": master_remote_control.numbered,
    "master-revive-elsewhere": master_revive_elsewhere.served,
    "kept-result-layout": kept_result_layout.outlives,
    "killed-master-wakes-its-slave": killed_master_wakes.woken,
    "master-without-pane-resumes": paneless_master.resumed,
    "remote-master-without-pane-resumes": remote_paneless_master.resumed,
    "woken-slave-revive-lock": woken_slave_revive_lock.kept_and_locked,
    "master-resume-takes-lock": master_resume_lock.locked,
    "forced-master-launch-detached": forced_master_launch.detached,
    "forked-process-own-bus": forked_process_bus.own_connection,
    "master-seat-words": fresh_checks.master_seat_words,
    "hive-pod-terminals": hive_pod_terminals.reached,
    "hive-request-names-pod": _hive_request_names_pod,
    "hive-start-keeps-drain": hive_start_keeps_drain.holds,
    "hive-start-listed-swarm": hive_start_listed.holds,
    "held-comment-author": held_comment_author.signed,
    "held-draft-wakes-once": held_draft_wake.once,
    "own-checks-wait-kept": own_checks_wait.kept,
    "memory-owner-finds-unnamed": memory_owner_unnamed.owner_only,
    "memory-packs-by-owner": _memory_packs_by_owner,
    "memory-packs-kept-per-owner": memory_packs_projects.kept_apart,
    "mcp-registration-export": registration_export.served,
    "mcp-server-changed-code": mcp_changed_code.one_state,
    "mcp-server-hard-link": mcp_changed_code.linked,
    "mcp-server-lean-start": mcp_lean_start.lean,
    "mcp-server-reload": server_reload.answered,
    "merge-waits-own-gate": merge_own_gate.held,
    "message-kept-nats-timeout": fresh_checks.message_kept_nats_timeout,
    "missing-skill-home": fresh_checks.missing_skill_home,
    "package-fastmcp-doctrine": fresh_checks.package_fastmcp_doctrine,
    "master-start-keeps-session": fresh_checks.master_start_keeps_session,
    "message-server-version": message_server_version.started,
    "message-step-expiry": fresh_checks.message_step_expiry,
    "module-groups-gone": module_groups_gone.gone,
    "monitor-stored-reading": fresh_checks.monitor_stored_reading,
    "mutation-copy-links": mutation_copy_links.kept,
    "mutation-hang-limit": mutation_hang_limit.held,
    "rule-landing-closes": rule_landing_closes.closes,
    "mutation-beside-release": mutation_beside.released,
    "mutation-kept-results": fresh_checks.mutation_kept_results,
    "mutation-price-from-kept-rows": mutation_kept_price.priced,
    "mutation-left-files": mutation_left_files.taken_again,
    "mutation-lost-part": mutation_lost_part.graded,
    "manifest-parts-merged": manifest_parts_merged.whole_or_none,
    "mutation-part-run-again": mutation_part_again.run_again,
    "mutation-traces-reaching-tests": mutation_traces_reaching.picked,
    "nats-member-accounts": fresh_checks.nats_member_accounts,
    "new-stores-three-copies": new_store_copies.held,
    "restored-stores-three-copies": restored_store_copies.held,
    "lab-count-base-packages": lab_count_base_packages.lent_to_the_base_alone,
    "lab-count-outside-turn": fresh_checks.lab_count_outside_turn,
    "lab-gate-grade-times": gate_grade_times.told,
    "gate-attempt-shared": gate_attempt_shared.agreed,
    "gate-jobs-hold-slow-checkout": gate_checkout_room.held,
    "gate-keeps-newest-proven": gate_newest_proven.kept,
    "gate-notices-missing-document": gate_missing_helper.document_noticed,
    "gate-notices-missing-helper": gate_missing_helper.noticed,
    "gate-notices-second-missing-file": gate_missing_helper.second_file_noticed,
    "unpromoted-gate-starts-again": gate_unpromoted_again.started_again,
    "gate-record-outlives-deciding-jobs": gate_record_kept.kept_past_deciding_jobs,
    "gate-record-outlives-owners": gate_record_kept.kept,
    "gate-reports-carried": gate_reports_carried.carried,
    "gate-reuses-unmarked-tests": gate_reuse_marks.precise,
    "lab-gate-head-base": gate_head_base.matched,
    "lab-gate-named-base": gate_head_base.followed,
    "lab-gate-head-steps": gate_steps_kept.held,
    "lab-gate-stored-first": gate_stored_first.kept,
    "lab-grade-links-open-port": lab_grade_links.open_port,
    "lab-grade-skipped-only": lab_grade_skipped_only.kept,
    "lab-grade-times-readable": lab_measured_times.readable,
    "lab-graded-commit-read": lab_graded_commit.judged,
    "lab-grades-on-metrics-port": lab_grades_port.answered,
    "lab-carried-jobs-held": lab_carried_jobs.held_only,
    "lab-event-kept": lab_event_kept.kept,
    "lab-joins-small-test-files": lab_joined_units.joined,
    "lab-manifest-one-search": lab_manifest_search.held_once,
    "lab-pass-line-adds-up": lab_pass_line.adds_up,
    "lab-measured-times-kept": lab_measured_times.kept,
    "lab-mutation-beside": lab_mutation_beside.kept,
    "lab-mutation-names-cause": lab_mutation_cause.named,
    "lab-nothing-to-mutate-at-once": lab_nothing_to_mutate.at_once,
    "lab-failed-unit-names-reason": lab_failed_unit_reason.named,
    "lab-finder-as-editable-install": lab_finder_depth.as_an_editable_install,
    "lab-heavy-unit-room": lab_room_check.room_kept,
    "lab-job-memory-charge": lab_job_charge_check.side_by_side,
    "lab-lease-backlog": lab_backlog_check.room_for_a_full_pod,
    "lab-flakes-before-repair-dropped": lab_flake_feed.dated,
    "lab-flakes-in-tick-budget": lab_flake_feed.counted,
    "lab-missing-inputs-named": fresh_checks.lab_missing_inputs_named,
    "lab-plant-expected-text": plant_expected_text.told_apart,
    "lab-plant-retry-pair": plant_test_pair.retry_proven,
    "lab-plant-test-pair": plant_test_pair.proven,
    "lab-plant-unknown-name-refused": plant_name_refused.refused_by_name,
    "lab-plant-without-delivery": fresh_checks.lab_plant_without_delivery,
    "lab-enqueue-reads-parts-together": lab_enqueue_reads.together,
    "lab-keep-reads-changes": _lab_keep_reads_changes,
    "lab-load-reads-changes": _lab_load_reads_changes,
    "lab-queue-reads-changes": _lab_queue_reads_changes,
    "lab-quiet-pass-reads-no-unit-record": lab_quiet_grades.unread,
    "lab-release-lists-refs-once": lab_shared_listing.once,
    "lab-report-large-pages": lab_report_reads.quick,
    "lab-scheduler-first-start": lab_start_check.started_at_first_try,
    "lab-new-folder-named": lab_folders.named,
    "lab-newer-push-ends-mutation": lab_newer_push.ended,
    "lab-new-heads-before-old-grades": lab_old_grades.in_parts_after_new_heads,
    "lab-old-dev-grade-lets-go": lab_newer_push.let_go,
    "lab-retired-grade-ends-its-checks": lab_retired_checks.ended,
    "lab-start-keeps-branch-grades": lab_start_branches.kept,
    "lab-rule-packs-kept": lab_rule_packs.kept,
    "lab-semgrep-offline": lab_semgrep_offline.kept,
    "lab-kept-facts": lab_kept_facts.changed_file_read_again,
    "lab-kept-sources": lab_kept_sources.changed_source_read_again,
    "lab-limit-per-kind": lab_limit_per_kind.named,
    "lab-shared-stats": lab_shared_stats.taken,
    "lab-stopped-trace-shared": lab_shared_stats.kept_when_stopped,
    "lab-stats-side-by-side": lab_stats_lanes.side_by_side,
    "lab-silent-end-told": lab_silent_end.told,
    "lab-broken-batch-is-red": lab_broken_batch.told_apart,
    "lab-build-behind": lab_build_behind.told,
    "lab-native-hang-ends": lab_native_hang.ended,
    "lab-stale-test-names": fresh_checks.lab_stale_test_names,
    "lab-type-check-leases-ahead": lab_type_check_order.kept,
    "lab-unbuilt-head-refused": fresh_checks.lab_unbuilt_head_refused,
    "lab-unexpanded-grade": fresh_checks.lab_unexpanded_grade,
    "lab-names-ungraded-jobs": lab_ungraded_jobs.named,
    "late-client-keeps-fast-opening": late_client_opening.kept,
    "late-store-receipt": _late_store_receipt,
    "launch-check-store-error": fresh_checks.launch_check_store_error,
    "limit-names-its-expert": limit_expert.named,
    "live-agents-sampled": fresh_checks.live_agents_sampled,
    "landed-branch-leaves-github": landed_branch_leaves.leaves,
    "landing-asks-new-type-proof": landing_new_proof.asks,
    "landing-tries-again": fresh_checks.landing_tries_again,
    "landed-commits-counted": landed_commits.counted,
    "landings-lift-hold": landings_lift_hold.lifted,
    "lane-cap-at-hub-claim": lane_cap.holds,
    "lane-refusal-words": lane_refusal_words.holds,
    "lane-settings-stored": lane_settings_stored.stored,
    "left-claim-ends": left_claim_ends.ends,
    "local-session-names-one-read": fresh_checks.local_session_names_one_read,
    "lockdown-typed-words-only": lockdown_typed_words.holds,
    "login-clock-starts-renewal": login_clock_starts.started,
    "login-end-warned": login_end_warned.warned,
    "login-page-clicked": login_page_clicked.clicked,
    "login-quota-account": fresh_checks.login_quota_account,
    "login-renewed-beside-holder": login_renewed.renewed,
    "loop-duties-short": loop_duties_short.short,
    "lost-answer-settled": lost_answer.told_as_it_ends,
    "lost-answer-shared-record": lost_answer.told_in_shared_record,
    "master-login-refused": master_login_refused.refused,
    "master-slot-kept": fresh_checks.master_slot_kept,
    "lost-hive-keeps-lease": fresh_checks.lost_hive_keeps_lease,
    "lost-timer-start": lost_timer_start.runs_again,
    "offer-removed-unerased": offer_removed_unerased.marked,
    "one-agent-count": one_agent_count.equal,
    "one-mutation-run": one_mutation_run.single,
    "operator-setup-no-redis": operator_setup_no_redis.completes,
    "overlay-skills-listed": overlay_skills.listed,
    "page-burst-during-load": page_burst_load.read_again,
    "page-keeps-focus": page_keeps_focus.kept,
    "page-keeps-lab": page_keeps_lab.kept,
    "ledger-page-state-once": page_words.said_once,
    "pages-published-at-home": pages_from_home.published,
    "passing-receipt-kept": passing_receipt_kept.kept,
    "phases-told-together": phases_told_together.once,
    "plain-profile-on-demand": plain_profile.on_demand,
    "plan-own-document": fresh_checks.plan_own_document,
    "plan-own-slice-record": fresh_checks.plan_own_slice_record,
    "plan-relinked-named-slice": _plan_relinked_named_slice,
    "plan-relinked-slice": _plan_relinked_slice,
    "planner-canary-shell": planner_canary_shell.proven,
    "planner-outbox-folder": fresh_checks.planner_outbox_folder,
    "prepush-docs-words": lambda: prepush_docs_words.refuses(),
    "prepush-fresh-checks": lambda: prepush_fresh_checks.told(),
    "prepush-line-limit": fresh_checks.prepush_line_limit,
    "prepush-map-entries": fresh_checks.prepush_map_entries,
    "prepush-type-proof": fresh_checks.prepush_type_proof,
    "prepush-untested-module": fresh_checks.prepush_untested_module,
    "priorities-sweep-in-writes": priority_sweep_writes.every_one_cleared,
    "priorities-sweep-past-refusal": priority_sweep_writes.goes_past_a_refusal,
    "private-pools-without-oracle": fresh_checks.private_pools_without_oracle,
    "promotion-close-in-batches": promotion_close_batch.bounded,
    "promotion-fixer-closes-pinned": fixer_pinned.by_a_test_only,
    "promotion-red-quoting-outage": fresh_checks.promotion_red_quoting_outage,
    "promotion-sonar-without-coverage": promotion_sonar_coverage.told_apart,
    "promotion-unread-unit-log": fresh_checks.promotion_unread_unit_log,
    "proof-session-own-ledger": proof_own_ledger.holds,
    "proof-session-own-store": proof_own_store.holds,
    "proof-tick-own-ledger": proof_tick_ledger.holds,
    "proof-wait-reads-type-gate": proof_wait.reads_type_gate,
    "protected-grader-later-only": protected_grader_later_only.holds,
    "dev-log-few-git-calls": dev_log_calls.few,
    "dev-push-jobs-at-home": dev_push_at_home.holds,
    "changelog-jobs-at-home": changelog_at_home.holds,
    "dev-push-red-told": fresh_checks.dev_push_red_told,
    "dev-push-short-gate-promotes": dev_push_split.split,
    "red-round-names-cancelled": red_round_blame.named_first,
    "refused-agent-token-line": refused_agent_token.told,
    "scheduled-run-failure-told": fresh_checks.scheduled_run_failure_told,
    "lab-sandbox-daily": lab_sandbox_daily.holds,
    "push-stop-late-push-mark": fresh_checks.push_stop_late_push_mark,
    "progress-email-acting-pair": progress_email_pair.only_the_acting_pair_sends,
    "progress-email-check-any-machine": progress_email_any_machine.holds,
    "progress-email-doc-copy": progress_email_doc_copy.holds,
    "progress-email-keeps-hour": progress_email_hour.kept,
    "progress-email-letter-case": fresh_checks.progress_email_letter_case,
    "progress-email-list-read-again": fresh_checks.progress_email_list_read_again,
    "progress-email-shared-record": progress_email_store.shared,
    "status-mail-open-pulls": _status_mail_open_pulls,
    "swarm-key-reads": swarm_key_reads.read,
    "swarm-lane-read": swarm_lane_read.reads,
    "swarm-lane-row-pick": swarm_lane_row_pick.picked,
    "swarm-lane-shares": swarm_lane_shares.answers,
    "queued-refusal-told": queued_refusal_told.told,
    "queued-reply-told": queued_reply_told.told,
    "quick-crew-names": quick_crew_names.kept,
    "quick-master-grace": fresh_checks.quick_master_grace,
    "quick-room-after-read": fresh_checks.quick_room_after_read,
    "quick-short-limit-and-place": fresh_checks.quick_short_limit_and_place,
    "quiet-dev-chart": quiet_dev_chart.published_once,
    "quiet-flag-over-hives": quiet_flag_hives.reached,
    "quiet-records-outlive-roll": quiet_flag_hives.outlived,
    "quota-late-look-up": late_look_up.quick,
    "quote-skips-pasted-text": quoted_words.typed_alone,
    "quoted-message-text": quoted_message_text.read_as_text,
    "hidden-test-runs": hidden_test_runs.refused,
    "quota-refresh-answer": fresh_checks.quota_refresh_answer,
    "quota-refreshed-notice": fresh_checks.quota_refreshed_notice,
    "ledger-life-leftovers": _ledger_life_leftovers,
    "rollout-halt-by-release": rollout_halt.listed,
    "rollout-two-pods": rollout_two_pods.waits_for_both,
    "root-slot-count-one-gate-read": _root_slot_count,
    "quota-pass-recovery": _quota_pass_recovery,
    "slave-reply-route": _slave_reply_route,
    "slave-placement-refusal": _slave_placement_refusal,
    "load-shard-median-ratio": _load_shard_median_ratio,
    "reap-batched-reads": fresh_checks.reap_batched_reads,
    "refresh-job-ends-itself": fresh_checks.refresh_job_ends_itself,
    "refresh-job-no-checkout": fresh_checks.refresh_job_no_checkout,
    "refused-token-unshown": fresh_checks.openbao_header_refusal,
    "launch-slot-refusals": fresh_checks.launch_slot_refusals,
    "login-folder-current": fresh_checks.login_folder_current,
    "operator-behavior-words": operator_words.kept,
    "ops-commit-close": fresh_checks.ops_commit_close,
    "batch-read-current": fresh_checks.batch_read_current,
    "record-sweep-pages": record_sweep_pages.paged,
    "release-notes-cut": release_notes_cut.counted,
    "release-tag-newest": release_tag_newest.held,
    "release-text-writer": release_text_writer.kept,
    "removed-hook-text": removed_hook_text.silent,
    "reply-wait-every-store": reply_wait_stores.found,
    "resend-skips-refused": resend_refused.goes_on,
    "review-keyword-refused": review_keyword_refused.refused,
    "recorded-launch-kept": recorded_launch_check.recorded_launch_kept,
    "records-by-default": records_default_check.records_by_default,
    "join-answer-own-bus": join_answer_check.sends_own_bus,
    "compose-bus-login": join_answer_check.names_password,
    "scheduler-names-holder": scheduler_holder.named,
    "scope-ruling-verdict": fresh_checks.scope_ruling_verdict,
    "coverage-beside-red-shard": coverage_beside_red.named,
    "coverage-ruling-verdict": coverage_ruling_check.coverage_ruling_verdict,
    "weaken-ruling-verdict": coverage_ruling_check.weaken_ruling_verdict,
    "herdr-pane-own-account": herdr_resume_check.herdr_pane_own_account,
    "herdr-pane-own-login": herdr_resume_check.herdr_pane_own_login,
    "herdr-resume-reported": herdr_resume_check.herdr_resume_reported,
    "seat-cron-slot-kept": seat_cron_slot.kept,
    "seat-cron-text-once": seat_cron_text.once,
    "seat-crons-end-with-swarm": seat_crons_after_stop.cancelled,
    "seat-timer-moves": seat_timer_moves.moved,
    "seat-feed-asks-once": seat_feed_round.once,
    "seat-launch-lines-kept": _seat_launch_lines_kept,
    "seat-words-one-claim": seat_words_claim.once_per_image,
    "serena-router-idle-loop": serena_idle_loop.survives,
    "service-loops-survive-errors": repaired_loops.survives,
    "session-cron-refused": session_cron_refused.refused,
    "shard-check-closing-step": shard_check_closing.folded,
    "shared-inbox-new-swarm": fresh_checks.shared_inbox_new_swarm,
    "shell-script-trigger": shell_script_trigger.named,
    "sidecar-size-guard": sidecar_guard.held,
    "size-cap-current-dev": fresh_checks.size_cap_current_dev,
    "size-scan-four-processes": size_scan_pool.held,
    "slave-lane-held": _slave_lane_held,
    "slave-mail-flood": slave_seat_mail.notices_end,
    "slave-seat-mail-kept": slave_seat_mail.kept,
    "slot-rule-words": slot_rule_words.stated,
    "smoke-job-holds-slow-checkout": smoke_limit.held,
    "snapshots-time-index": snapshots_time_index.born,
    "sonar-findings-named": sonar_findings_named.named,
    "stack-own-database": stack_own_database.kept,
    "stall-alert-logged-and-retried": stall_alert_retry.kept,
    "stand-in-operator-answers": stand_in_operator_answers.only_the_acting_seat,
    "stand-in-record": stand_in_record.one_acts,
    "stand-in-seat-mail": stand_in_mail.moved,
    "standing-broadcast-sent-once": broadcast_held.sent_once,
    "stats-jobs-count-fixed-time": stats_job_count.counted,
    "status-batched-reads": fresh_checks.status_batched_reads,
    "status-quiet-member": status_quiet_member.own_only,
    "step-starvation-rounds": fresh_checks.step_starvation_rounds,
    "stop-order-ends-hub-and-controller": stop_order_places.kept,
    "storage-own-errors": fresh_checks.storage_own_errors,
    "sweep-histories-past-events": sweep_histories.past_events,
    "test-plan-global-first": plan_global_first.kept,
    "test-time-bound": time_bound.named,
    "thread-patch-scan-offline": _thread_patch_scan_offline,
    "tick-master-start-keeps-session": fresh_checks.tick_master_start_keeps_session,
    "timed-init-env": timed_init_env.unset,
    "timer-service-package-build": timer_package_build.followed,
    "told-record-names-section": told_record.names_section,
    "transfer-write-retries": fresh_checks.transfer_write_retries,
    "troubleshoot-commit-close": fresh_checks.troubleshoot_commit_close,
    "tune-commit-close": fresh_checks.tune_commit_close,
    "type-gate-borders": type_gate_borders.kept,
    "unloaded-repo-fix-closes": _unloaded_repo_fix,
    "unmarked-landing-judged": fresh_checks.unmarked_landing_judged,
    "unstarted-session-freed": fresh_checks.unstarted_session_freed,
    "urgent-fresh-wait-named": urgent_fresh_wait.named,
    "urgent-hold-hive-names": urgent_hold_names.named,
    "wait-ends-own-leases": wait_ends_leases.taken,
    "waiting-line-kept": waiting_line_kept.kept,
    "warm-writer-loads-first": fresh_checks.warm_writer_loads_first,
    "week-only-account-ranking": week_only_ranking.ordered,
    "week-only-quota-banner": week_only_banner.told,
    "week-only-quota-handoff": week_only_handoff.quiet,
    "week-only-worker-caps": week_only_caps.kept,
    "work-sources-read": fresh_checks.work_sources_read,
    "worker-question-route": fresh_checks.worker_question_route,
    "worker-tools-cut-goes-on": worker_tools_copy.cut_goes_on,
    "worker-tools-registry-copy": worker_tools_copy.read_first,
    "workflow-secret-names": workflow_secret_names.told_apart,
}


def admits(runtime: Runtime, started_ms: int) -> bool:
    """Whether a session that started at the moment may prove fixes in the runtime: strictly after it went live."""
    return started_ms > runtime.published_ms


def field_key(slug: str, task_id: str) -> str:
    return f"{slug}/{task_id}"


def _git(source: Path, args: list[str], run: Runner) -> str:
    done = run(["git", "-C", str(source), *args], capture_output=True, text=True, timeout=20)
    return done.stdout.strip() if done.returncode == 0 else ""


def runtime(source: Path = SOURCE, run: Runner = subprocess.run) -> Runtime | None:
    """The repository, revision and go live moment of the agentihooks source this process runs from."""
    revision = _git(source, ["rev-parse", "HEAD"], run)
    moved = REFLOG_RE.search(_git(source, ["reflog", "-1", "--date=unix", "--format=%gd", "HEAD"], run))
    remote = REMOTE_RE.search(_git(source, ["remote", "get-url", "origin"], run))
    if not (revision and moved and remote):
        return None
    return Runtime(remote.group(1).lower(), revision, int(moved.group(1)) * 1000)


def contains(source: Path, found: Runtime, pr_url: str, run: Runner = subprocess.run) -> bool:
    """Whether the runtime revision holds the fix: the landed commit its url names, not reverted since, or a pull
    request's squash merge into dev, with more commits whose subject ends with its number than reverts of them."""
    if commit := COMMIT_RE.match(pr_url or ""):
        if commit.group(1).lower() != found.repo:
            return False
        sha = commit.group(2)
        reverted = ["log", "-1", "--fixed-strings", f"--grep=This reverts commit {sha}", "--format=%H", found.revision]
        held = _git(source, ["merge-base", sha, found.revision], run) == sha
        return held and not _git(source, reverted, run)
    pull = PULL_RE.match(pr_url or "")
    if pull is None or pull.group(1).lower() != found.repo:
        return False
    mark = f"(#{pull.group(2)})"
    args = ["log", "-n", str(HISTORY), "--fixed-strings", f"--grep={mark}", "--format=%s", found.revision]
    subjects = _git(source, args, run).splitlines()
    reverts = sum(subject.startswith("Revert") and mark in subject for subject in subjects)
    merges = sum(subject.endswith(mark) and not subject.startswith("Revert") for subject in subjects)
    return merges > reverts


def _load(raw: Any) -> dict[str, Any]:
    return json.loads(raw) if raw else {}


def passed(redis: Any, slug: str, task: dict[str, Any]) -> bool:
    """Whether a receipt shows the task's check passing in a session started after its release."""
    receipt = _load(redis.hget(RECEIPTS, field_key(slug, task["id"])))
    return bool(
        receipt.get("passed")
        and receipt.get("check") == task.get(FIELD)
        and receipt.get("pr_url") == task.get("pr_url")
        and int(receipt.get("started_ms", 0)) > int(receipt.get("published_ms", 0))
    )


def marked(task: dict[str, Any]) -> bool:
    """Whether the task itself says it needs a receipt: a fix, a task naming a check or one already waiting for it."""
    from scripts.swarm import change_class

    return change_class.classify(task) == change_class.FIX or bool(task.get(FIELD)) or task.get("awaiting") == FRESH


def _loaded(repo: str) -> bool:
    """Whether sessions load the repository: agentihooks itself or a bundle of this machine."""
    if repo == PACKAGE:
        return True
    roots = profile_chain.bundle_roots(cast(Any, profile_chain).read_state())
    return any(found.repo == repo for _, root in roots if (found := runtime(root)) is not None)


def _unloaded(redis: Any, url: str) -> bool:
    """Whether a landing link names a repository no session loads: not this machine, which may be a service without a
    bundle, and none of the live hives, each of which must have reported its bundle."""
    from scripts.hive import config, registry

    link = COMMIT_RE.match(url) or PULL_RE.match(url)
    if link is None or _loaded(repo := link.group(1).lower()):
        return False
    at = registry.wall_ms()
    read: Callable[[Any, str], dict[str, Any] | None] = cast(Any, config).read
    reports = [read(redis, hive["id"]) for hive in registry.hives(redis) if registry.live(hive, at)]
    reported: list[list[str] | None] = [report.get("bundle") if report else None for report in reports]
    return bool(reported) and all(found is not None and f"github.com/{repo}" not in found for found in reported)


def _read(path: str) -> Any:
    from scripts.swarm import github_reads, merge_queue

    with github_reads.calling("swarm.fresh_proof"):
        return merge_queue.rest(path, subprocess.run)


def unmarked(task: dict[str, Any]) -> str:
    """Why a task nobody marked may not close: its landing, the link in pr_url, changed what an agent or the operator
    sees and no check is named. Empty when it is marked, landed nothing or landed where no session loads it."""
    from scripts.swarm import done_gate

    url = task.get("pr_url") or ""
    link = COMMIT_RE.match(url) or PULL_RE.match(url)
    if marked(task) or link is None or not _loaded(link.group(1).lower()):
        return ""
    try:
        path = done_gate.visible_change(task, link.group(1), link.group(2), _read)
    except (SwarmError, KeyError, TypeError) as exc:
        raise SwarmError(f"could not read what {url} changed on GitHub, try again when it answers: {exc}") from exc
    if not path:
        return ""
    return (
        f"tasks/{task['id']} is not marked as a fix, but its landing changed {path}, which an agent or the operator "
        f"sees, so it closes only on a registered fresh session check: send the front door master {url} to set "
        f"{FIELD}= one of {', '.join(sorted(CHECKS))}"
    )


def unmarked_landing(task: dict[str, Any], *links: str) -> str:
    """As ``unmarked``, for the first of the task's landing links that refuses."""
    return next(filter(None, (unmarked({**task, "pr_url": link}) for link in links if link)), "")


def require_landed(redis: Any, slug: str, task: dict[str, Any]) -> str:
    """As ``require``, and also why an unmarked task may not close, judged by what it landed."""
    return unmarked(task) or require(redis, slug, task)


def _listed(url: str) -> frozenset[str] | None:
    from scripts.swarm_ledger import ledger_link

    try:
        with cast(Any, ledger_link).urlopen(urllib.request.Request(f"{url}/api/v1/fresh-checks"), SERVED_S) as response:
            names: Any = json.loads(response.read())["data"]
            return frozenset(cast(list[str], names)) if isinstance(names, list) else None
    except urllib.error.HTTPError as exc:
        return frozenset() if exc.code == 404 else None
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException, SystemExit):
        return None


def served(kept_s: float = SERVED_TTL_S) -> frozenset[str] | None:
    """The check names the hosted ledger service lists, whose package may be newer than this host's: none without a
    service or from one too old to list them, None when it did not answer. An answer younger than kept_s is reused."""
    from scripts.swarm_ledger import hosted_probe

    url: str = cast(Any, hosted_probe).address() or os.environ.get("SWARM_URL", "").strip().rstrip("/")
    if not url:
        return frozenset()
    kept = SERVED.get(url)
    if kept is None or time.monotonic() - kept[0] >= kept_s:
        names = _listed(url)
        kept = SERVED[url] = (time.monotonic(), names)
    return kept[1]


class Unregistered(SwarmError):
    """The waits text of a fix whose check this login may not register; the controller's merge pass registers it."""


def require(redis: Any, slug: str, task: dict[str, Any], kept_s: float = SERVED_TTL_S) -> str:
    """Why a marked task may not close yet, registering it as pending; empty when unmarked, landed where no session
    loads it or its receipt passed. An answer of the hosted ledger service younger than kept_s is reused. Raises
    Unregistered when the login may not write the pending list."""
    if not marked(task) or _unloaded(redis, task.get("pr_url") or ""):
        return ""
    check = task.get(FIELD) or ""
    if check not in CHECKS:
        names = served(kept_s) if check else frozenset[str]()
        if names is None:
            return f"tasks/{task['id']} {UNANSWERED.format(check=check)}"
        if check not in names:
            known = ", ".join(sorted(CHECKS))
            return f"a fix closes only on a registered fresh session check: set {FIELD}= one of {known}"
    if passed(redis, slug, task):
        return ""
    entry = {"slug": slug, "task": task["id"], "check": check, "pr_url": task.get("pr_url", "")}
    waits = f"tasks/{task['id']} {WAITS.format(check=check)}"
    try:
        redis.hset(PENDING, field_key(slug, task["id"]), json.dumps(entry))
    except NotPermitted as exc:
        raise Unregistered(waits) from exc
    return waits


def _observe(check: str) -> bool:
    try:
        return CHECKS[check]() is True
    except lab_start_check.CannotTell:
        raise
    except Exception:
        return False


def _answer(check: str) -> dict[str, Any]:
    """Return what a receipt records of a check: whether it passed, and why when this machine cannot tell."""
    try:
        return {"passed": _observe(check)}
    except lab_start_check.CannotTell as reason:
        return {"passed": False, "cannot_tell": str(reason)}


def _unless_proven(redis: Any, name: str, key: str, entry: dict[str, Any], value: dict[str, Any]) -> bool:
    """Whether value was written to the hash name, which it is unless the kept receipt passed for the landing and check
    of the pending entry. The compare and the write are one step, so a pass written meanwhile is seen."""

    def body(commands: "Commands") -> bool:
        kept = _load(commands.hget(RECEIPTS, key))
        if kept.get("passed") and all(kept.get(part) == entry.get(part) for part in ("pr_url", "check")):
            return False
        commands.hset(name, key, json.dumps(value))
        return True

    return step(redis, body, (RECEIPTS, name))


def _note_builds(redis: Any, held: dict[str, dict[str, Any]], pending: dict[str, str]) -> None:
    """Keep, once per landing, the first running build a session start saw holding a pending fix, and none for a fix
    proven meanwhile. A login that may not write it proves no fix either, so its build is left out."""
    noted = hash_pages.picked(redis, BUILDS, held)
    with contextlib.suppress(NotPermitted):
        for key, build in held.items():
            if _load(noted.get(key)).get("pr_url") != build["pr_url"]:
                _unless_proven(redis, BUILDS, key, _load(pending[key]), build)


def waits(redis: Any, slug: str, tasks: list[dict[str, Any]]) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    """By task id, the first running build noted for the task's landing and the last receipt of its check on that
    landing, each empty when there is none."""
    keys = {task["id"]: field_key(slug, task["id"]) for task in tasks}
    builds, receipts = (hash_pages.picked(redis, name, keys.values()) for name in (BUILDS, RECEIPTS))
    found: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for task in tasks:
        build, receipt = (_load(kept.get(keys[task["id"]])) for kept in (builds, receipts))
        landed = task.get("pr_url") or ""
        answered = receipt.get("pr_url") == landed and receipt.get("check") == task.get(FIELD)
        found[task["id"]] = (build if build.get("pr_url") == landed else {}, receipt if answered else {})
    return found


def record(
    redis: Any,
    session: str,
    kind: str,
    started_ms: int,
    source: Path = SOURCE,
    run: Runner = subprocess.run,
) -> list[dict[str, Any]]:
    """At a session start, write a receipt for every pending fix this fresh session can prove and note the first
    running build that holds each one still pending. An answer that is no pass leaves a receipt that passed meanwhile
    for the same landing and check, and is not returned."""
    pending: dict[str, str] = hash_pages.fields(redis, PENDING) if kind == STARTUP else {}
    roots = (
        [source, *(root for _, root in profile_chain.bundle_roots(cast(Any, profile_chain).read_state()))]
        if pending
        else []
    )
    loaded = [(root, found) for root in roots if (found := runtime(root, run)) is not None]
    written: list[dict[str, Any]] = []
    held: dict[str, dict[str, Any]] = {}
    for key, raw in pending.items():
        entry = _load(raw)
        if entry.get("check") not in CHECKS:
            continue
        landed: str = entry.get("pr_url", "")
        holding = [found for root, found in loaded if contains(root, found, landed, run)]
        if not holding:
            continue
        found = next((found for found in holding if admits(found, started_ms)), holding[0])
        build = {"repo": found.repo, "revision": found.revision, "published_ms": found.published_ms}
        held[key] = {"pr_url": landed, **build}
        if not admits(found, started_ms):
            continue
        receipt = {
            **entry,
            **build,
            "session": session,
            "started_ms": started_ms,
            **_answer(entry["check"]),
            "at": int(time.time() * 1000),
        }
        if receipt["passed"]:
            redis.hset(RECEIPTS, key, json.dumps(receipt))
            redis.hdel(PENDING, key)
            redis.hdel(BUILDS, key)
            del held[key]
        elif not _unless_proven(redis, RECEIPTS, key, entry, receipt):
            continue
        written.append(receipt)
    _note_builds(redis, held, pending)
    return written


def reason(task: dict[str, Any]) -> str:
    """The claim hold text for a fix waiting on its fresh session receipt."""
    return WAITS.format(check=task.get(FIELD) or "unnamed") if task.get("awaiting") == FRESH else ""
