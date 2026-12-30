import argparse
import json
from typing import Any
from unittest import mock

import pytest

from scripts.swarm import cli, tick_report

pytestmark = pytest.mark.unit


@pytest.mark.feature("swarm-tick-cost-report")
def test_report_aggregates_step_costs_and_pass_gaps() -> None:
    passes = [
        {"pass_id": "a", "start_ms": 1000, "end_ms": 11000, "wall_s": 10.0},
        {"pass_id": "b", "start_ms": 16000, "end_ms": 36000, "wall_s": 20.0},
    ]
    steps = [
        step("a", "launch", 2.0, 1.0, 1.0),
        step("b", "launch", 6.0, 4.0, 3.0),
        step("b", "inspect", 4.0, 3.0, 0.0),
        step("a", "run_tick", 10.0, 5.0, 5.0),
        step("orphan", "inspect", 2.0, 1.0, 0.0),
    ]
    report = tick_report.summarize(passes, steps)
    assert report == {
        "pass_count": 2,
        "pass_p95_s": 20.0,
        "gap_p95_s": 5.0,
        "gap_max_s": 5.0,
        "passes_without_steps": 0,
        "orphan_steps": 1,
        "steps": [
            {
                "step": "launch",
                "count": 2,
                "median_s": 4.0,
                "p95_s": 6.0,
                "cpu_share": 62.5,
                "process_child_cpu_s": 4.0,
            },
            {
                "step": "inspect",
                "count": 1,
                "median_s": 4.0,
                "p95_s": 4.0,
                "cpu_share": 37.5,
                "process_child_cpu_s": 0.0,
            },
        ],
        "lanes": [],
        "critical_end_p95_s": None,
        "records": [],
        "ready_gaps": [],
        "rows_read_max": None,
    }


@pytest.mark.feature("swarm-tick-cost-report")
def test_report_gives_each_lane_its_share_of_all_step_cpu() -> None:
    passes = [{"pass_id": "a", "start_ms": 1000, "end_ms": 11000, "wall_s": 10.0}]
    steps = [
        {**step("a", "spawn", 1.0, 3.0, 1.0), "lane": "critical"},
        {**step("a", "reap", 1.0, 1.0, 0.0), "lane": "critical"},
        {**step("a", "sweep", 1.0, 2.0, 1.0), "lane": "slow"},
        step("a", "legacy", 1.0, 2.0, 0.0),
        {**step("a", "run_tick", 10.0, 9.0, 0.0), "lane": "critical"},
    ]
    assert tick_report.summarize(passes, steps)["lanes"] == [
        {"lane": "critical", "count": 2, "cpu_share": 50.0},
        {"lane": "slow", "count": 1, "cpu_share": 25.0},
    ]


def test_tick_report_prints_each_lane_share(capsys: pytest.CaptureFixture[str]) -> None:
    report = {
        "pass_count": 1,
        "pass_p95_s": 1.0,
        "gap_p95_s": None,
        "gap_max_s": None,
        "passes_without_steps": 0,
        "steps": [],
        "lanes": [{"lane": "critical", "count": 2, "cpu_share": 41.5}],
        "critical_end_p95_s": 12.5,
        "records": [
            {"step": "spawn", "records": 4, "late_share": 25.0, "abandoned": 1, "held": 2, "skipped": 3, "dropped": 5}
        ],
    }
    with mock.patch.object(tick_report, "read", return_value=report):
        tick_report.command(object(), argparse.Namespace(slug="sw", passes=1))
    out = capsys.readouterr().out
    assert "Lane critical  2 steps  41.50% CPU share" in out
    assert "Critical lane end p95: 12.500s" in out
    assert "Step  Records  Late share  Abandoned  Held  Skipped  Dropped\nspawn  4  25.00%  1  2  3  5\n" in out


@pytest.mark.feature("swarm-tick-live-rows")
def test_report_names_the_most_task_rows_a_pass_read(capsys: pytest.CaptureFixture[str]) -> None:
    passes = [
        {"pass_id": "a", "start_ms": 1000, "end_ms": 2000, "wall_s": 1.0, "rows_read": 997},
        {"pass_id": "b", "start_ms": 3000, "end_ms": 4000, "wall_s": 1.0, "rows_read": 990},
        {"pass_id": "c", "start_ms": 5000, "end_ms": 6000, "wall_s": 1.0},
    ]
    report = tick_report.summarize(passes, [])
    assert report["rows_read_max"] == 997
    with mock.patch.object(tick_report, "read", return_value=report):
        tick_report.command(object(), argparse.Namespace(slug="sw", passes=3))
    assert "Task rows read per pass, most: 997\n" in capsys.readouterr().out


@pytest.mark.feature("swarm-tick-ready-gap")
def test_report_prints_each_step_ready_to_start_gap(capsys: pytest.CaptureFixture[str]) -> None:
    passes = [{"pass_id": "a", "start_ms": 1000, "end_ms": 20000, "wall_s": 19.0}]
    counts = {"outcome": "ok", "abandoned": False, "held": False, "skipped": False, "dropped": 0}
    records = [
        {**counts, "pass_id": "a", "step": "waits", "ready_s": 1.0, "start_s": 2.0},
        {**counts, "pass_id": "a", "step": "waits", "ready_s": 1.0, "start_s": 4.5},
        {**counts, "pass_id": "a", "step": "waits", "ready_s": 2.0, "start_s": 13.7},
        {**counts, "pass_id": "a", "step": "merge pass", "ready_s": 3.0, "start_s": 3.0},
        {**counts, "pass_id": "a", "step": "legacy", "start_s": 3.0},
        {**counts, "pass_id": "a", "step": "waits", "ready_s": 5.0, "start_s": 5.0, "skipped": True},
        {**counts, "pass_id": "a", "step": "waits", "ready_s": 6.0, "start_s": 6.0, "held": True},
        {**counts, "pass_id": "other", "step": "waits", "ready_s": 0.0, "start_s": 90.0},
    ]
    report = tick_report.summarize(passes, [], records)
    assert report["ready_gaps"] == [
        {"step": "merge pass", "count": 1, "median_s": 0.0, "max_s": 0.0},
        {"step": "waits", "count": 3, "median_s": 3.5, "max_s": pytest.approx(11.7)},
    ]
    with mock.patch.object(tick_report, "read", return_value=report):
        tick_report.command(object(), argparse.Namespace(slug="sw", passes=1))
    out = capsys.readouterr().out
    assert (
        "Step  Ready to start median  Ready to start max\nmerge pass  0.000s  0.000s\nwaits  3.500s  11.700s\n" in out
    )


def test_lane_share_is_zero_when_no_step_cpu_was_spent() -> None:
    rows = [{**step("a", "spawn", 1.0, 0.0, 0.0), "lane": "critical"}]
    assert tick_report.lane_shares(rows, 0.0) == [{"lane": "critical", "count": 1, "cpu_share": 0.0}]


def step(pass_id: str, name: str, wall: float, own: float, child: float) -> dict[str, Any]:
    return {"pass_id": pass_id, "step": name, "wall_s": wall, "own_cpu_s": own, "reaped_child_cpu_s": child}


@pytest.mark.feature("tick-report-ranks-own-thread-cpu")
def test_a_step_that_overlapped_busy_children_ranks_below_the_one_that_did_the_work() -> None:
    passes = [{"pass_id": "a", "start_ms": 1000, "end_ms": 2000, "wall_s": 1.0}]
    steps = [
        {**step("a", "bystander", 1.0, 1.0, 40.0), "lane": "slow"},
        {**step("a", "bystander", 1.0, 0.0, 50.0), "lane": "slow"},
        {**step("a", "worker", 1.0, 2.0, 0.0), "lane": "tick"},
        {**step("a", "also", 1.0, 1.0, 0.0), "lane": "tick"},
    ]
    report = tick_report.summarize(passes, steps)
    assert [(row["step"], row["cpu_share"], row["process_child_cpu_s"]) for row in report["steps"]] == [
        ("worker", 50.0, 0.0),
        ("also", 25.0, 0.0),
        ("bystander", 25.0, 90.0),
    ]
    assert [(row["lane"], row["cpu_share"]) for row in report["lanes"]] == [("slow", 25.0), ("tick", 75.0)]


@pytest.mark.feature("tick-report-ranks-own-thread-cpu")
def test_the_report_prints_reaped_child_cpu_in_a_process_wide_column(capsys: pytest.CaptureFixture[str]) -> None:
    passes = [{"pass_id": "a", "start_ms": 1000, "end_ms": 2000, "wall_s": 1.0}]
    steps = [step("a", "bystander", 1.0, 1.0, 90.0), step("a", "worker", 1.0, 3.0, 0.5)]
    with mock.patch.object(tick_report, "read", return_value=tick_report.summarize(passes, steps)):
        tick_report.command(object(), argparse.Namespace(slug="sw", passes=1))
    out = capsys.readouterr().out
    assert (
        "Step  Count  Median  P95  CPU share  Process wide child CPU\n"
        "worker  1  1.000s  1.000s  75.00%  0.500s\n"
        "bystander  1  1.000s  1.000s  25.00%  90.000s\n"
    ) in out


@pytest.mark.feature("tick-report-ranks-own-thread-cpu")
def test_the_fresh_check_refuses_a_report_that_charges_child_cpu_to_its_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import tick_report_own_cpu

    assert tick_report_own_cpu.ranked()
    summarize = tick_report.summarize

    def charged(passes: list[dict[str, Any]], steps: list[dict[str, Any]]) -> dict[str, Any]:
        summed = [{**row, "own_cpu_s": row["own_cpu_s"] + row["reaped_child_cpu_s"]} for row in steps]
        return summarize(passes, summed)

    monkeypatch.setattr(tick_report, "summarize", charged)
    assert not tick_report_own_cpu.ranked()


def test_report_reads_only_the_requested_latest_passes() -> None:
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    for number in range(3):
        record = {"pass_id": str(number), "start_ms": number * 10000, "end_ms": number * 10000 + 1000, "wall_s": 1.0}
        store.redis.xadd(store.key("sw", "tick:passes"), {"record": json.dumps(record)})
        store.redis.xadd(store.key("sw", "tick:steps"), {"record": json.dumps(step(str(number), "launch", 1, 0, 0))})
    report = tick_report.read(store, "sw", 2)
    assert report["pass_count"] == 2
    assert report["steps"] == [
        {"step": "launch", "count": 2, "median_s": 1.0, "p95_s": 1.0, "cpu_share": 0.0, "process_child_cpu_s": 0}
    ]
    assert report["orphan_steps"] == 0


def test_empty_report_and_missing_step_history_are_explicit() -> None:
    assert tick_report.summarize([], []) == {
        "pass_count": 0,
        "pass_p95_s": None,
        "gap_p95_s": None,
        "gap_max_s": None,
        "passes_without_steps": 0,
        "orphan_steps": 0,
        "steps": [],
        "lanes": [],
        "critical_end_p95_s": None,
        "records": [],
        "ready_gaps": [],
        "rows_read_max": None,
    }
    passes = [{"pass_id": "a", "start_ms": 1000, "end_ms": 2000, "wall_s": 1.0}]
    assert tick_report.summarize(passes, [])["passes_without_steps"] == 1


def test_report_uses_nearest_rank_p95() -> None:
    passes = [{"pass_id": str(n), "start_ms": n * 1000, "end_ms": n * 1000, "wall_s": float(n)} for n in range(1, 21)]
    assert tick_report.summarize(passes, [])["pass_p95_s"] == 19.0


def test_tick_report_parser_preserves_pass_limit() -> None:
    args = cli.build_parser().parse_args(["sw", "tick-report", "--passes", "3"])
    assert args.slug == "sw"
    assert args.passes == 3
    assert cli.build_parser().parse_args(["sw", "tick-report"]).passes == 100
    assert args.handler is tick_report.command
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["sw", "tick-report", "--passes", "0"])


@pytest.mark.parametrize("value", ["0", "-1", "50001"])
def test_report_rejects_out_of_range_history(value: str) -> None:
    import argparse

    with pytest.raises(argparse.ArgumentTypeError) as caught:
        tick_report.pass_count(value)
    assert str(caught.value) == "passes must be between 1 and 50000"


def test_report_history_crosses_page_boundaries() -> None:
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    for number in range(300):
        store.redis.xadd(store.key("sw", "tick:steps"), {"record": json.dumps({"n": number})})
    rows = tick_report.history(store, "sw", "tick:steps", 257)
    assert rows == [{"n": number} for number in range(299, 42, -1)]
    assert tick_report.history(store, "sw", "tick:steps", 1) == [{"n": 299}]
    assert tick_report.pass_count("1") == 1
    assert tick_report.pass_count("50000") == 50000


def test_report_command_prints_all_requested_metrics(capsys: pytest.CaptureFixture[str]) -> None:
    import argparse

    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    row = {"pass_id": "a", "start_ms": 1000, "end_ms": 2000, "wall_s": 1.0, "critical_end_s": 1.25}
    store.redis.xadd(store.key("sw", "tick:passes"), {"record": json.dumps(row)})
    store.redis.xadd(store.key("sw", "tick:steps"), {"record": json.dumps(step("a", "launch", 1, 1, 0))})
    outcome = {
        "pass_id": "a",
        "step": "launch",
        "lane": "tick",
        "outcome": "late",
        "wall_s": 1.0,
        "budget_s": 0.5,
        "start_s": 0.25,
        "abandoned": True,
        "held": False,
        "skipped": False,
        "dropped": 2,
        "conflicts": 0,
    }
    store.redis.xadd(store.key("sw", "tick:records"), {"record": json.dumps(outcome)})
    tick_report.command(store, argparse.Namespace(slug="sw", passes=1))
    assert capsys.readouterr().out == (
        "Tick report: 1 recorded passes\n"
        "Pass p95: 1.000s\n"
        "Gap p95: n/a; largest gap: n/a\n"
        "Passes without retained steps: 0\n"
        "Step  Count  Median  P95  CPU share  Process wide child CPU\n"
        "launch  1  1.000s  1.000s  100.00%  0.000s\n"
        "Critical lane end p95: 1.250s\n"
        "Task rows read per pass, most: n/a\n"
        "Step  Records  Late share  Abandoned  Held  Skipped  Dropped\n"
        "launch  1  100.00%  1  0  0  2\n"
        "Step  Ready to start median  Ready to start max\n"
        "CPU share uses the own thread CPU of retained steps, excluding the whole pass. Process wide child CPU counts"
        " every child the tick reaped while the step ran, so steps can count the same child.\n"
        "Pass errors, newest first: 0\n"
    )


def test_report_counts_all_orphans_and_keeps_later_steps() -> None:
    passes = [{"pass_id": "a", "start_ms": 1000, "end_ms": 2000, "wall_s": 1.0}]
    rows = [step("orphan", "ignored", 1, 1, 0), step("other", "ignored", 1, 1, 0), step("a", "launch", 1, 1, 0)]
    report = tick_report.summarize(passes, rows)
    assert report["orphan_steps"] == 2
    assert report["passes_without_steps"] == 0
    assert report["steps"] == [
        {"step": "launch", "count": 1, "median_s": 1.0, "p95_s": 1.0, "cpu_share": 100.0, "process_child_cpu_s": 0}
    ]


def test_report_keeps_subsecond_gaps_and_clamps_overlaps() -> None:
    passes = [
        {"pass_id": "a", "start_ms": 1000, "end_ms": 2000, "wall_s": 1.0},
        {"pass_id": "b", "start_ms": 2200, "end_ms": 3200, "wall_s": 1.0},
    ]
    assert tick_report.summarize(passes, [])["gap_p95_s"] == 0.2
    passes[1]["start_ms"] = 1900
    assert tick_report.summarize(passes, [])["gap_p95_s"] == 0.0


def test_report_command_prints_measured_gaps(capsys: pytest.CaptureFixture[str]) -> None:
    import argparse

    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    for number in range(2):
        row = {"pass_id": str(number), "start_ms": number * 10000, "end_ms": number * 10000 + 1000, "wall_s": 1.0}
        store.redis.xadd(store.key("sw", "tick:passes"), {"record": json.dumps(row)})
    tick_report.command(store, argparse.Namespace(slug="sw", passes=2))
    assert "Gap p95: 9.000s; largest gap: 9.000s\n" in capsys.readouterr().out


@pytest.mark.feature("swarm-tick-pass-errors")
def test_tick_report_prints_each_kept_pass_error(capsys: pytest.CaptureFixture[str]) -> None:
    report = {
        "pass_count": 0,
        "pass_p95_s": None,
        "gap_p95_s": None,
        "gap_max_s": None,
        "passes_without_steps": 0,
        "steps": [],
        "lanes": [],
        "critical_end_p95_s": None,
        "records": [],
        "pass_errors": [{"pass_id": "abc", "end_ms": 1794377295000, "error": "LedgerUnreachable: refused"}],
    }
    with mock.patch.object(tick_report, "read", return_value=report):
        tick_report.command(object(), argparse.Namespace(slug="sw", passes=1))
    out = capsys.readouterr().out
    assert "Pass errors, newest first: 1\n" in out
    assert "abc  2026-11-11T06:08:15Z  LedgerUnreachable: refused\n" in out


BEGAN = 1_798_434_300_000
ROWS = 3


def store_of(passes: range, apart_ms: int = 200_000, running: int | None = None) -> Any:
    """A store that holds the numbered passes, each ``apart_ms`` after the one before, and one that never ended."""
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    for number in [*passes, *([] if running is None else [running])]:
        start = BEGAN + number * apart_ms
        for at in range(ROWS):
            stored(store, "tick:steps", start + at, step(f"p{number}", "launch", 1.0, 1.0, 0.0))
            stored(store, "tick:records", start + at, outcome_of(f"p{number}"))
        if number != running:
            ended = {"pass_id": f"p{number}", "start_ms": start, "end_ms": start + 9000, "wall_s": 9.0}
            stored(store, "tick:passes", start + 9000, ended)
    return store


def stored(store: Any, stream: str, at: int, row: dict[str, Any]) -> None:
    store.redis.xadd(store.key("sw", stream), {"record": json.dumps(row)}, id=f"{at}-0")


def outcome_of(pass_id: str) -> dict[str, Any]:
    counts = {"abandoned": False, "held": False, "skipped": False, "dropped": 0}
    return {"pass_id": pass_id, "step": "launch", "outcome": "ok", "start_s": 0.0, **counts}


def printed(store: Any, passes: int, capsys: pytest.CaptureFixture[str]) -> str:
    tick_report.command(store, argparse.Namespace(slug="sw", passes=passes))
    return capsys.readouterr().out


def counting_rows(store: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    read, rows = store.redis.xrevrange, dict[str, int]()

    def counted(name: str, **bounds: Any) -> Any:
        found = read(name, **bounds)
        stream = name.rpartition("tick:")[2]
        rows[stream] = rows.get(stream, 0) + len(found)
        return found

    monkeypatch.setattr(store.redis, "xrevrange", counted)
    return rows


@pytest.mark.feature("tick-report-reads-asked-passes")
def test_the_report_reads_only_the_rows_of_the_passes_it_is_asked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    store = store_of(range(300))
    rows = counting_rows(store, monkeypatch)
    assert tick_report.read(store, "sw", 2)["steps"][0]["count"] == 2 * ROWS
    assert rows == {"passes": 2, "steps": 2 * ROWS, "records": 2 * ROWS}


@pytest.mark.feature("tick-report-reads-asked-passes")
def test_a_report_with_no_recorded_pass_reads_no_step_or_record_row(monkeypatch: pytest.MonkeyPatch) -> None:
    store = store_of(range(0), running=0)
    rows = counting_rows(store, monkeypatch)
    assert tick_report.read(store, "sw", 2)["pass_count"] == 0
    assert rows == {"passes": 0, "steps": 0, "records": 0}


@pytest.mark.feature("tick-report-reads-asked-passes")
def test_the_text_for_the_asked_passes_is_the_same_behind_any_history(capsys: pytest.CaptureFixture[str]) -> None:
    texts = []
    for passes in (range(300), range(298, 300)):
        store = store_of(passes)
        late = BEGAN + 299 * 200_000 + 60_000
        stored(store, "tick:steps", late, step("p298", "left running", 70.0, 1.0, 0.0))
        texts.append(printed(store, 2, capsys))
    assert texts[0] == texts[1]
    assert "launch  6  1.000s" in texts[0]
    assert "left running  1  70.000s" in texts[0]


@pytest.mark.feature("tick-report-reads-asked-passes")
def test_a_step_the_store_clock_stamped_before_its_pass_began_still_counts() -> None:
    store = store_of(range(0))
    stored(store, "tick:steps", BEGAN - 30_000, step("a", "launch", 1.0, 1.0, 0.0))
    stored(store, "tick:passes", BEGAN, {"pass_id": "a", "start_ms": BEGAN, "end_ms": BEGAN + 1, "wall_s": 1.0})
    assert tick_report.read(store, "sw", 1)["passes_without_steps"] == 0


@pytest.mark.feature("tick-report-reads-asked-passes")
@pytest.mark.parametrize("held", [True, False])
def test_the_report_names_the_pass_that_still_runs_and_does_not_count_it(
    held: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm import controller

    def ticking(*_: Any) -> bool:
        return held

    monkeypatch.setattr(controller, "ticking", ticking)
    store = store_of(range(3), running=3)
    refused = BEGAN + 3 * 200_000 + 50
    stored(store, "tick:steps", refused, step("refused", "run_tick", 0.1, 0.1, 0.0))
    stored(store, "tick:passes", refused, {"pass_id": "refused", "start_ms": refused, "end_ms": refused, "wall_s": 0.1})
    text = printed(store, 2, capsys)
    assert ("Pass still running, not counted: p3, 3 steps so far\n" in text) is held
    assert "launch  3  1.000s" in text


@pytest.mark.feature("tick-report-reads-asked-passes")
def test_a_finished_pass_that_was_not_asked_for_is_never_named_as_running(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm import controller

    def ticking(*_: Any) -> bool:
        return True

    monkeypatch.setattr(controller, "ticking", ticking)
    assert "still running" not in printed(store_of(range(2), apart_ms=10_000), 1, capsys)


@pytest.mark.feature("tick-report-reads-asked-passes")
def test_the_registered_check_fails_once_the_report_reads_the_whole_history(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import tick_report_asked_passes
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["tick-report-reads-asked-passes"] is tick_report_asked_passes.bounded
    assert tick_report_asked_passes.bounded() is True
    history = tick_report.history

    def whole(store: Any, slug: str, stream: str, limit: int, _since: str = "-") -> list[dict[str, Any]]:
        return history(store, slug, stream, limit)

    monkeypatch.setattr(tick_report, "history", whole)
    assert tick_report_asked_passes.bounded() is False
