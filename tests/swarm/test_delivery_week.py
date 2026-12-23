"""The weekly delivery report: merged count, median hours open and median distinct Tests runs per merged pull request."""

import json
from datetime import UTC, datetime
from typing import Any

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
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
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
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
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
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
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
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    now = datetime(2026, 12, 16, 12, tzinfo=UTC)
    delivery_week.save(redis, {"week": "2026-12-07", "merged": 10, "complete": True})
    monkeypatch.setattr(delivery_week.merge_path, "_gh", answers([], [], (landing(1),)))
    assert delivery_week.due(redis, now) is True
    assert (delivery_week.finalize(redis, ".", now) or {}).get("landings") == 1
    assert delivery_week.due(redis, now) is False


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
        assert "no counted landings on dev" in delivery_week.render(report)
    assert compared == []


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_an_older_week_never_moves_the_latest_pointer_back() -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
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


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_finalize_computes_the_last_ended_week_once_and_keeps_it(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    now = datetime(2026, 12, 16, 12, tzinfo=UTC)
    monkeypatch.setattr(delivery_week.merge_path, "_gh", answers([pull(1)], [run(1, "s1")]))
    report = delivery_week.finalize(redis, ".", now)
    assert report is not None and report["week"] == "2026-12-07" and report["merged"] == 1 and report["complete"]
    assert delivery_week.finalize(redis, ".", now) is None
    assert delivery_week.due(redis, now) is False


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_a_failed_read_keeps_an_incomplete_week_that_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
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
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    now = datetime(2026, 12, 16, 12, tzinfo=UTC)
    spawned: list[int] = []
    assert delivery_week.start(redis, now, lambda: spawned.append(1)) is True
    assert delivery_week.start(redis, now, lambda: spawned.append(1)) is False
    assert spawned == [1]


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_render_names_the_three_numbers_and_completeness() -> None:
    line = delivery_week.render(delivery_week.compute([pull(1)], [run(1, "s1")], WEEK))
    assert "1 merged pull requests" in line and "median 2.0 hours open" in line and "median 1 Tests runs" in line
    assert line.endswith("complete")
