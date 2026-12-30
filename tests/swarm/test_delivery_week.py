"""The weekly delivery report: merged count, median hours open and median distinct Tests runs per merged pull request."""

import json
import subprocess
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Lock, get_ident
from typing import Any, cast

import pytest

from scripts.swarm import change_class, delivery_week
from scripts.swarm.store import SwarmError

WEEK = datetime(2026, 12, 7, tzinfo=UTC)
FEATURE = "swarm-weekly-delivery-metrics"


def pull(
    n: int,
    created: str = "2026-12-07T00:00:00Z",
    merged: str = "2026-12-07T02:00:00Z",
    shas: tuple[str, ...] = (),
    pushed: tuple[tuple[str, str], ...] = (),
    commit_total: int | None = None,
) -> dict[str, Any]:
    nodes = [{"commit": {"oid": sha}} for sha in shas or (f"s{n}",)]
    events = [{"beforeCommit": {"oid": a}, "afterCommit": {"oid": b}} for a, b in pushed]
    return {
        "number": n,
        "url": f"https://github.com/o/r/pull/{n}",
        "createdAt": created,
        "mergedAt": merged,
        "commits": {"totalCount": commit_total or len(nodes), "nodes": nodes},
        "timelineItems": {"totalCount": len(events), "nodes": events},
    }


def run(
    run_id: int,
    sha: str,
    created: str = "2026-12-07T01:00:00Z",
    event: str = "pull_request",
    attempt: int = 1,
    branch: str = "work",
) -> dict[str, Any]:
    return {
        "id": run_id,
        "head_sha": sha,
        "created_at": created,
        "event": event,
        "run_attempt": attempt,
        "head_branch": branch,
    }


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_the_median_counts_runs_per_pull_request_not_the_window_ratio() -> None:
    pulls = [pull(1), pull(2), pull(3)]
    runs = [run(1, "s1"), run(2, "s2"), *(run(10 + k, "s3") for k in range(7))]
    report = delivery_week.compute(pulls, runs, WEEK)
    assert (report["merged"], report["median_runs_per_merge"], report["median_hours_open"]) == (3, 1, 2.0)
    assert report["complete"] is True
    assert report["until"] == "2026-12-14"
    assert "distinct Tests pull_request run ids" in report["convention"]


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_a_week_is_half_open_from_monday_to_monday() -> None:
    pulls = [
        pull(1, merged="2026-12-07T00:00:00Z"),
        pull(2, created="2026-12-13T00:00:00Z", merged="2026-12-14T00:00:00Z"),
        pull(3, created="2026-12-06T00:00:00Z", merged="2026-12-06T23:59:59Z"),
    ]
    assert delivery_week.compute(pulls, [], WEEK)["merged"] == 1


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_runs_on_earlier_and_force_pushed_heads_count_and_queue_and_push_runs_do_not() -> None:
    merged = pull(1, created="2026-11-30T00:00:00Z", shas=("new",), pushed=(("old", "new"),))
    runs = [
        run(1, "old", created="2026-12-01T00:00:00Z"),
        run(2, "new", created="2026-12-07T01:00:00Z", attempt=3),
        run(3, "new", event="merge_group"),
        run(4, "new", event="push"),
        run(5, "new", branch="dev"),
        run(6, "old", created="2026-11-29T00:00:00Z"),
        run(2, "new", created="2026-12-07T01:00:00Z", attempt=3),
    ]
    report = delivery_week.compute([merged], list({r["id"]: r for r in runs}.values()), WEEK)
    assert report["median_runs_per_merge"] == 2
    assert report["median_attempts_per_merge"] == 4


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_an_empty_week_reports_zero_merges_and_no_medians() -> None:
    report = delivery_week.compute([], [], WEEK)
    assert (report["merged"], report["median_runs_per_merge"], report["median_hours_open"]) == (0, None, None)


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_zero_run_pull_requests_are_kept_and_capped_heads_make_the_week_incomplete() -> None:
    report = delivery_week.compute([pull(1), pull(2, commit_total=150)], [run(1, "s1")], WEEK)
    assert report["zero_run_pulls"] == 1
    assert report["unlinked_pulls"] == ["https://github.com/o/r/pull/2"]
    assert report["complete"] is False


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_recovery_needs_a_complete_week_above_three_hundred() -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    assert delivery_week.recovered(redis) is False
    for landed, complete, expected in ((299, True, False), (300, True, False), (301, True, True), (900, False, False)):
        delivery_week.save(redis, {"week": "2026-12-07", "merged": 0, "landings": landed, "complete": complete})
        assert delivery_week.recovered(redis) is expected
    delivery_week.save(redis, {"week": "2026-12-07", "merged": 900, "landings": 1, "complete": True})
    assert delivery_week.recovered(redis) is False


@pytest.mark.feature("swarm-weekly-delivery-metrics")
@pytest.mark.parametrize(("landed", "lifted"), [(301, True), (300, False)])
def test_a_week_of_direct_pushes_lifts_the_feature_hold(
    monkeypatch: pytest.MonkeyPatch, landed: int, lifted: bool
) -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    pushes = [*(landing(n) for n in range(landed)), *(landing(1000 + n, note=False) for n in range(50))]
    monkeypatch.setattr(delivery_week.merge_path, "_gh", answers([], [], tuple(pushes)))
    delivery_week.finalize(redis, ".", datetime(2026, 12, 16, 12, tzinfo=UTC))
    monkeypatch.setattr(change_class, "_cached", {})
    monkeypatch.setattr(change_class, "_read", lambda: delivery_week.recovered(redis))
    held = change_class.reason({"id": "t1", "territory": ["scripts/swarm/x.py"], "claimed_by": ""}, {"phases": []})
    assert (held == "") is lifted
    assert lifted or "landings on dev" in held


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_a_landing_is_one_push_with_a_new_note_and_the_last_three_weeks_are_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    pushes = (
        landing(1, at="2026-12-14T00:00:00Z"),
        landing(2, at="2026-12-13T23:59:59Z"),
        landing(3, at="2026-12-07T00:00:00Z", kind="merge_queue_merge"),
        landing(4, at="2026-12-07T00:00:00Z", note=False),
        landing(5, at="2026-12-06T23:59:59Z", kind="pr_merge"),
        landing(6, at="2026-12-06T00:00:00Z", kind="branch_creation"),
        landing(7, at="2026-11-23T00:00:00Z"),
        landing(8, at="2026-11-22T23:59:59Z"),
    )
    compared: list[str] = []

    def answer(args: list[str], repo_dir: str, runner: Any) -> str:
        if "/compare/" in args[1]:
            compared.append(args[1].rpartition("...")[2])
        return answers([], [], pushes)(args, repo_dir, runner)

    monkeypatch.setattr(delivery_week.merge_path, "_gh", answer)
    report = delivery_week.finalize(redis, ".", datetime(2026, 12, 16, 12, tzinfo=UTC)) or {}
    assert (report["landings"], report["merged"]) == (2, 0)
    assert report["landing_weeks"] == {"2026-11-23": 1, "2026-11-30": 1, "2026-12-07": 2}
    assert sorted(compared) == ["note2", "note3", "note5", "note7", "repair4"]
    line = delivery_week.render(report)
    assert "2 landings on dev" in line and "2026-11-23 1, 2026-11-30 1, 2026-12-07 2" in line
    assert "one push to dev" in line and "changelog note" in report["landing_rule"]
    compared.clear()
    later = delivery_week.finalize(redis, ".", datetime(2026, 12, 21, 12, tzinfo=UTC)) or {}
    assert later["landing_weeks"] == {"2026-11-30": 1, "2026-12-07": 2, "2026-12-14": 1}
    assert compared == ["note1"]


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_a_complete_report_without_landings_is_computed_again(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    now = datetime(2026, 12, 16, 12, tzinfo=UTC)
    delivery_week.save(redis, {"week": "2026-12-07", "merged": 10, "complete": True})
    monkeypatch.setattr(delivery_week.merge_path, "_gh", answers([], [], (landing(1),)))
    assert delivery_week.due(redis, now) is True
    assert (delivery_week.finalize(redis, ".", now) or {}).get("landings") == 1
    assert delivery_week.due(redis, now) is False


def test_an_unfinished_later_week_leaves_the_last_ended_week_not_due() -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    delivery_week.save(redis, {"week": "2026-12-07", "landings": 301, "complete": True})
    delivery_week.save(redis, {"week": "2026-12-14", "landings": 5, "complete": False})
    assert delivery_week.due(redis, datetime(2026, 12, 16, 12, tzinfo=UTC)) is False


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_an_unread_push_leaves_the_landings_unknown_and_the_week_incomplete(monkeypatch: pytest.MonkeyPatch) -> None:
    compared: list[Any] = [SwarmError("HTTP 404"), ""]

    def answer(args: list[str], repo_dir: str, runner: Any) -> str:
        if "/compare/" in args[1]:
            found = compared.pop(0)
            if isinstance(found, SwarmError):
                raise found
            return found
        return answers([], [], (landing(1),))(args, repo_dir, runner)

    monkeypatch.setattr(delivery_week.merge_path, "_gh", answer)
    now = datetime(2026, 12, 15, tzinfo=UTC)
    old = datetime(2024, 12, 9, tzinfo=UTC)
    for week, error in ((WEEK, "HTTP 404"), (WEEK, "invalid literal"), (old, "more than a year ago")):
        report = delivery_week.collect(".", week, now=now)
        assert (report["landings"], report["complete"]) == (None, False)
        assert error in report["error"]
        line = delivery_week.render(report)
        assert "no counted landings on dev" in line
        assert line.endswith("; incomplete")
    assert compared == []


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_an_older_week_never_moves_the_latest_pointer_back() -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    delivery_week.save(redis, {"week": "2026-12-07", "merged": 400, "complete": True})
    delivery_week.save(redis, {"week": "2026-11-30", "merged": 10, "complete": True})
    assert (delivery_week.read(redis) or {}).get("week") == "2026-12-07"
    assert (delivery_week.read(redis, "2026-11-30") or {}).get("merged") == 10


def landing(n: int, at: str = "2026-12-08T00:00:00Z", note: bool = True, kind: str = "push") -> dict[str, Any]:
    return {"activity_type": kind, "timestamp": at, "before": f"b{n}", "after": f"{'note' if note else 'repair'}{n}"}


def answers(pulls: list[dict[str, Any]], runs: list[dict[str, Any]], landings: tuple[dict[str, Any], ...] = ()) -> Any:
    def answer(args: list[str], repo_dir: str, run: Any) -> str:
        joined = " ".join(args)
        if "full_name" in joined:
            return "o/r"
        if "/activity?" in joined:
            return "\n".join(json.dumps(found) for found in landings)
        if "/compare/" in joined:
            return "2" if "...note" in joined else "0"
        if "graphql" in joined:
            return json.dumps({"issueCount": len(pulls), "pageInfo": {}, "nodes": pulls})
        return json.dumps({"total_count": len(runs), "workflow_runs": runs})

    return answer


def dev_pushes(landings: tuple[dict[str, Any], ...], heads: dict[str, tuple[str, ...]], total: int = 0) -> Any:
    """GitHub's answers for a window of pushes, with the heads of its Dev push runs by conclusion."""
    others = answers([], [], landings)

    def answer(args: list[str], repo_dir: str, run: Any) -> str:
        if "/workflows/dev-push.yml/" not in args[1]:
            return others(args, repo_dir, run)
        found = heads.get(args[1].split("status=")[1].split("&")[0], ())
        return json.dumps({"total": max(total, len(found)), "heads": list(found)})

    return answer


WINDOW = (datetime(2026, 12, 7, tzinfo=UTC), datetime(2026, 12, 9, tzinfo=UTC))


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_red_runs_per_landing_counts_only_landings_whose_run_was_not_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    pushes = (landing(1), landing(2), landing(3, note=False), landing(4), landing(5), landing(6))
    heads = {
        "success": ("note1", "note5"),
        "failure": ("note2", "repair3"),
        "timed_out": ("note6",),
        "cancelled": ("note4",),
    }
    asked: list[str] = []

    def answer(args: list[str], repo_dir: str, runner: Any) -> str:
        asked.append(args[1])
        return dev_pushes(pushes, heads)(args, repo_dir, runner)

    monkeypatch.setattr(delivery_week.merge_path, "_gh", answer)
    assert delivery_week.red_per_landing("o/r", *WINDOW) == pytest.approx(0.75)
    listed = [path for path in asked if "dev-push.yml" in path]
    assert {path.split("status=")[1].split("&")[0] for path in listed} == {
        "failure",
        "timed_out",
        "startup_failure",
        "success",
    }
    for path in listed:
        assert "event=push&branch=dev&" in path
        assert "created=2026-12-07T00:00:00Z..2026-12-08T23:59:59Z" in path
    compared = [path.rpartition("...")[2] for path in asked if "/compare/" in path]
    assert sorted(compared) == ["note1", "note2", "note5", "note6", "repair3"]


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_a_window_whose_runs_all_passed_has_no_red_run_per_landing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(delivery_week.merge_path, "_gh", dev_pushes((landing(1),), {"success": ("note1",)}))
    assert delivery_week.red_per_landing("o/r", *WINDOW) == pytest.approx(0.0)


@pytest.mark.feature("swarm-weekly-delivery-metrics")
@pytest.mark.parametrize(
    ("heads", "total"),
    [({"cancelled": ("note1",)}, 0), ({"failure": ("repair2",)}, 0), ({"success": ("note1",)}, 1001)],
    ids=["only cancelled", "only a repair", "capped listing"],
)
def test_red_runs_per_landing_is_not_measured_without_a_finished_landing_or_a_whole_listing(
    monkeypatch: pytest.MonkeyPatch, heads: dict[str, tuple[str, ...]], total: int
) -> None:
    pushes = (landing(1), landing(2, note=False))
    monkeypatch.setattr(delivery_week.merge_path, "_gh", dev_pushes(pushes, heads, total))
    assert delivery_week.red_per_landing("o/r", *WINDOW) is None


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_red_runs_per_landing_is_not_measured_when_github_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: Any, **__: Any) -> str:
        raise SwarmError("GitHub API failed")

    monkeypatch.setattr(delivery_week.merge_path, "_gh", broken)
    assert delivery_week.red_per_landing("o/r", *WINDOW) is None


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_a_capped_listing_of_dev_push_runs_is_halved_until_it_fits(monkeypatch: pytest.MonkeyPatch) -> None:
    halves = {
        "2026-12-07T00:00:00Z..2026-12-07T23:59:59Z": ("note1", "note2"),
        "2026-12-08T00:00:00Z..2026-12-08T23:59:59Z": ("note3",),
    }

    def answer(args: list[str], repo_dir: str, runner: Any) -> str:
        if "status=failure" not in args[1]:
            return dev_pushes((landing(1), landing(2), landing(3), landing(4)), {"success": ("note4",)})(
                args, repo_dir, runner
            )
        heads = halves.get(args[1].split("created=")[1].split("&")[0])
        return json.dumps({"total": 1001 if heads is None else len(heads), "heads": list(heads or ())})

    monkeypatch.setattr(delivery_week.merge_path, "_gh", answer)
    assert delivery_week.red_per_landing("o/r", *WINDOW) == pytest.approx(0.75)


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_finalize_computes_the_last_ended_week_once_and_keeps_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    now = datetime(2026, 12, 16, 12, tzinfo=UTC)
    monkeypatch.setattr(delivery_week.merge_path, "_gh", answers([pull(1)], [run(1, "s1")]))
    report = delivery_week.finalize(redis, ".", now)
    assert report is not None and report["week"] == "2026-12-07" and report["merged"] == 1 and report["complete"]
    assert delivery_week.finalize(redis, ".", now) is None
    assert delivery_week.due(redis, now) is False


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_a_failed_read_keeps_an_incomplete_week_that_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    now = datetime(2026, 12, 16, 12, tzinfo=UTC)

    def broken(*_: Any, **__: Any) -> Any:
        raise SwarmError("GitHub API failed")

    monkeypatch.setattr(delivery_week, "read_window", broken)
    report = delivery_week.finalize(redis, ".", now)
    assert report is not None and report["complete"] is False and report["merged"] is None
    assert delivery_week.recovered(redis) is False
    assert delivery_week.due(redis, now) is True


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_a_capped_run_listing_is_halved_until_it_fits(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def answer(args: list[str], repo_dir: str, runner: Any) -> str:
        path = args[1]
        calls.append(path)
        span = path.split("created=")[1].split("&")[0]
        whole = span.startswith("2026-12-07T00:00:00Z..2026-12-08T00:00:00Z")
        body = {"total_count": 2000 if whole else 1, "workflow_runs": [run(len(calls), "s1")]}
        return json.dumps(body)

    monkeypatch.setattr(delivery_week.merge_path, "_gh", answer)
    found = delivery_week._runs_in(".", WEEK.timestamp(), WEEK.timestamp() + 86400, lambda: None)
    assert len(found) == 2 and len(calls) > 2


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_only_force_pushes_count_against_the_page_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    def answer(args: list[str], repo_dir: str, runner: Any) -> str:
        busy = pull(1)
        if "totalCount: filteredCount" not in " ".join(args):
            busy["timelineItems"]["totalCount"] = 119
        return answers([busy], [run(1, "s1")])(args, repo_dir, runner)

    monkeypatch.setattr(delivery_week.merge_path, "_gh", answer)
    report = delivery_week.collect(".", WEEK, now=datetime(2026, 12, 15, tzinfo=UTC))
    assert (report["complete"], report["unlinked_pulls"]) == (True, [])


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_a_failed_listing_is_not_split(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def answer(args: list[str], repo_dir: str, runner: Any) -> str:
        calls.append(args[1])
        raise SwarmError("HTTP 403 rate limit")

    monkeypatch.setattr(delivery_week.merge_path, "_gh", answer)
    with pytest.raises(SwarmError, match="403"):
        delivery_week._runs_in(".", WEEK.timestamp(), WEEK.timestamp() + 86400, lambda: None)
    assert len(calls) == 1


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_a_week_that_has_not_ended_is_never_complete(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(delivery_week.merge_path, "_gh", answers([pull(1)], [run(1, "s1")]))
    partial = delivery_week.collect(".", WEEK, now=datetime(2026, 12, 9, tzinfo=UTC))
    assert partial["merged"] == 1 and partial["complete"] is False
    assert delivery_week.collect(".", WEEK, now=datetime(2026, 12, 14, tzinfo=UTC))["complete"] is True


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_the_start_spawns_the_computation_once_per_window_when_due() -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    now = datetime(2026, 12, 16, 12, tzinfo=UTC)
    spawned: list[int] = []
    assert delivery_week.start(redis, now, lambda: spawned.append(1)) is True
    assert delivery_week.start(redis, now, lambda: spawned.append(1)) is False
    assert spawned == [1]


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_render_names_the_three_numbers_and_completeness() -> None:
    line = delivery_week.render(delivery_week.compute([pull(1)], [run(1, "s1")], WEEK))
    assert "1 merged pull requests" in line and "median 2.0 hours open" in line and "median 1 Tests runs" in line
    assert line.endswith("; complete")


def test_adds_note_reads_the_exact_compare_api_call_and_requires_more_than_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[list[str], str, Any]] = []

    def answer(args: list[str], repo_dir: str, runner: Any) -> str:
        calls.append((args, repo_dir, runner))
        return "0" if "zero" in args[1] else "1"

    monkeypatch.setattr(delivery_week.merge_path, "_gh", answer)
    runner = cast(Any, object())
    assert delivery_week._adds_note("repo-dir", runner, {"before": "b1", "after": "zero1"}) is False
    assert delivery_week._adds_note("repo-dir", runner, {"before": "b2", "after": "one2"}) is True
    assert calls[0] == (
        ["api", "repos/{owner}/{repo}/compare/b1...zero1", "--jq", delivery_week.NEW_NOTES],
        "repo-dir",
        runner,
    )
    assert calls[1][1:] == ("repo-dir", runner)


def test_pushes_in_reads_the_exact_activity_api_call_and_filters_by_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[list[str], str, Any]] = []

    def answer(args: list[str], repo_dir: str, runner: Any) -> str:
        calls.append((args, repo_dir, runner))
        return "\n".join(json.dumps(landing(n)) for n in (1,))

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return datetime(2026, 12, 20, tzinfo=UTC)

    monkeypatch.setattr(delivery_week, "datetime", Clock)
    monkeypatch.setattr(delivery_week.merge_path, "_gh", answer)
    runner = cast(Any, object())
    since = datetime(2026, 12, 7, tzinfo=UTC)
    until = datetime(2026, 12, 14, tzinfo=UTC)
    found = delivery_week._pushes_in("repo-dir", since, until, runner)
    path = "repos/{owner}/{repo}/activity?ref=refs/heads/dev&time_period=month&per_page=100"
    assert calls == [(["api", path, "--paginate", "--jq", delivery_week.PUSHES], "repo-dir", runner)]
    assert found == [landing(1)]


def test_the_push_period_widens_only_past_its_exact_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return datetime(2026, 12, 21, tzinfo=UTC)

    monkeypatch.setattr(delivery_week, "datetime", Clock)
    calls: list[str] = []

    def answer(args: list[str], repo_dir: str, runner: Any) -> str:
        calls.append(args[1])
        return ""

    monkeypatch.setattr(delivery_week.merge_path, "_gh", answer)
    since = datetime(2026, 11, 21, tzinfo=UTC)
    delivery_week._pushes_in("repo-dir", since, Clock.now(), lambda *_: None)
    assert "time_period=quarter" in calls[0]


def test_a_push_window_older_than_a_year_names_dev_and_github_exactly(monkeypatch: pytest.MonkeyPatch) -> None:
    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return datetime(2026, 12, 21, tzinfo=UTC)

    monkeypatch.setattr(delivery_week, "datetime", Clock)
    since = datetime(2025, 1, 1, tzinfo=UTC)
    with pytest.raises(SwarmError) as excinfo:
        delivery_week._pushes_in("repo-dir", since, Clock.now(), lambda *_: None)
    assert str(excinfo.value) == "GitHub keeps no push of dev from more than a year ago"


def test_collect_passes_its_own_repo_dir_and_runner_into_the_landing_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = cast(Any, object())
    calls: list[tuple[str, Any]] = []

    def answer(args: list[str], repo_dir: str, run: Any) -> str:
        calls.append((repo_dir, run))
        return answers([], [], (landing(1),))(args, repo_dir, run)

    monkeypatch.setattr(delivery_week.merge_path, "_gh", answer)
    report = delivery_week.collect("repo-dir-xyz", WEEK, runner, now=datetime(2026, 12, 15, tzinfo=UTC))
    assert report["repo"] == "o/r"
    assert calls
    assert all(repo_dir == "repo-dir-xyz" and run is runner for repo_dir, run in calls)


def test_known_skips_an_earlier_report_that_never_settled() -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    delivery_week.save(
        redis, {"week": "2026-11-30", "complete": False, "landings": None, "landing_weeks": {"2026-11-30": 5}}
    )
    delivery_week.save(
        redis, {"week": "2026-11-23", "complete": True, "landings": 2, "landing_weeks": {"2026-11-23": 2}}
    )
    assert delivery_week._known(redis, WEEK) == {"2026-11-23": 2}


def test_finalize_passes_its_own_repo_dir_runner_and_now_into_collect(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    captured: dict[str, Any] = {}

    def fake_collect(repo_dir: str, week: datetime, run: Any, now: datetime, known: dict[str, int]) -> dict[str, Any]:
        captured.update(repo_dir=repo_dir, run=run, now=now)
        return {"week": "2026-12-07", "merged": 0, "landings": 0, "complete": True, "landing_weeks": {}}

    monkeypatch.setattr(delivery_week, "collect", fake_collect)
    runner = cast(Any, object())
    now = datetime(2026, 12, 16, 12, tzinfo=UTC)
    delivery_week.finalize(redis, "repo-dir-xyz", now, runner)
    assert captured == {"repo_dir": "repo-dir-xyz", "run": runner, "now": now}


def test_render_names_no_weeks_counted_when_none_landed() -> None:
    line = delivery_week.render(delivery_week.compute([], [], WEEK))
    assert "last weeks: none counted;" in line


def test_render_names_no_report_exactly() -> None:
    assert delivery_week.render(None) == "no weekly delivery report is kept yet"


def test_collect_reads_the_window_through_the_next_monday(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, datetime, datetime, Any]] = []

    def fake_read_window(repo_dir: str, since: datetime, until: datetime, run: Any) -> tuple[str, list[Any], list[Any]]:
        calls.append((repo_dir, since, until, run))
        return "o/r", [], []

    monkeypatch.setattr(delivery_week, "read_window", fake_read_window)
    monkeypatch.setattr(delivery_week, "count_landings", lambda *_: {})
    runner = cast(Any, object())
    delivery_week.collect(".", WEEK, runner, now=datetime(2026, 12, 15, tzinfo=UTC))
    assert calls == [(".", WEEK, WEEK + delivery_week.WEEK, runner)]


def test_collect_marks_the_week_ended_using_utc_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(delivery_week.merge_path, "_gh", answers([], [], ()))
    monkeypatch.setattr(delivery_week, "count_landings", lambda *_: {})
    seen: list[Any] = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            seen.append(tz)
            return datetime(2026, 12, 20, tzinfo=UTC)

    monkeypatch.setattr(delivery_week, "datetime", Clock)
    report = delivery_week.collect(".", WEEK)
    assert seen == [UTC]
    assert report["complete"] is True


def test_finalize_holds_an_exclusive_lock_that_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    now = datetime(2026, 12, 16, 12, tzinfo=UTC)
    redis.set(delivery_week.LOCK, "held")
    assert delivery_week.finalize(redis, ".", now) is None

    redis.delete(delivery_week.LOCK)
    ttls: list[int | None] = []

    def fake_collect(repo_dir: str, week: datetime, run: Any, now: datetime, known: dict[str, int]) -> dict[str, Any]:
        ttls.append(redis.ttl(delivery_week.LOCK))
        return {"week": "2026-12-07", "merged": 0, "landings": 0, "complete": True, "landing_weeks": {}}

    monkeypatch.setattr(delivery_week, "collect", fake_collect)
    assert delivery_week.finalize(redis, ".", now) is not None
    assert ttls and ttls[0] is not None and ttls[0] > 0


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_landing_counts_keep_at_most_four_compare_reads_in_flight(tmp_path: Path) -> None:
    week = delivery_week.week_start(datetime.now(UTC))
    pushes = [landing(n, at=week.isoformat(), note=n % 2 == 1) for n in range(8)]
    lock = Lock()
    ready, excess, release = Event(), Event(), Event()
    active = peak = 0
    readers: set[int] = set()

    def runner(args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        nonlocal active, peak
        assert options["cwd"] == str(tmp_path)
        path = args[args.index("api") + 1]
        if "/activity?" in path:
            return subprocess.CompletedProcess(
                args, 0, stdout="\n".join(json.dumps(push) for push in pushes), stderr=""
            )
        assert "/compare/" in path
        with lock:
            readers.add(get_ident())
            active += 1
            peak = max(peak, active)
            if active == 4:
                ready.set()
            if active > 4:
                excess.set()
        try:
            assert release.wait(10)
            return subprocess.CompletedProcess(args, 0, stdout="1" if "...note" in path else "0", stderr="")
        finally:
            with lock:
                active -= 1

    def wake_when_done(_: Future[dict[str, int]]) -> None:
        ready.set()

    with ThreadPoolExecutor(max_workers=1) as coordinator:
        count = coordinator.submit(delivery_week.count_landings, str(tmp_path), [week], runner)
        count.add_done_callback(wake_when_done)
        try:
            assert ready.wait(10)
            assert not excess.wait(0.25)
        finally:
            release.set()
        assert count.result(timeout=10) == {week.date().isoformat(): 4}
    assert peak == 4
    assert len(readers) == 4


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_landing_counts_refuse_a_window_older_than_github_keeps(tmp_path: Path) -> None:
    def runner(args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        raise AssertionError("An expired activity window must fail before reading GitHub")

    week = delivery_week.week_start(datetime.now(UTC) - timedelta(days=367))
    with pytest.raises(SwarmError, match="^GitHub keeps no push of dev from more than a year ago$"):
        delivery_week.count_landings(str(tmp_path), [week], runner)


@pytest.mark.feature("swarm-weekly-delivery-metrics")
@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"landings": None},
        {"landings": 0},
        {"landings": False},
        {"landings": ""},
        {"landings": []},
        {"landings": {}},
    ],
)
def test_recovery_keeps_missing_and_falsy_landing_counts_below_the_floor(fields: dict[str, Any]) -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    delivery_week.save(redis, {"week": "2026-12-07", "complete": True, **fields})
    assert delivery_week.recovered(redis) is False
