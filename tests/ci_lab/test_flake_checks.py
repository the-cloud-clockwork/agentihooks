from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import checks, flakes
from scripts.ci_lab.objects import LocalObjects
from tests import flake_budget
from tests.ci_lab import test_scheduler as fixtures
from tests.ci_lab.test_flakes import FIRST, NOW_S, SECOND, rows, stored

lab = fixtures.lab


def row(run: str = FIRST, at: float = NOW_S - 60) -> dict[str, str]:
    return {
        "test": "tests/test_x.py::test_flaky",
        "run": run,
        "outcome": "flaky",
        "at": datetime.fromtimestamp(at, UTC).isoformat(),
    }


def output(records: tuple[dict[str, str], ...]) -> checks.Output:
    return checks.Output("Grade", "Done", (), "grade", "b" * 40, "https://example.test/grade", flakes=records)


def payload(records: list[dict[str, str]]) -> str:
    return "\n\n```lab-flakes-v1\n" + "".join(json.dumps(item) + "\n" for item in records) + "```\n"


def carrier(records: list[dict[str, str]], **changes: Any) -> dict[str, Any]:
    return {
        "id": 9,
        "name": checks.GATE_REQUIRED,
        "status": "completed",
        "completed_at": datetime.fromtimestamp(NOW_S - 10, UTC).isoformat(),
        "app": {"slug": "lab-app"},
        "output": {"text": payload(records)},
        **changes,
    }


def fetcher(listings: dict[str, list[dict[str, Any]]]) -> Callable[[str], Any]:
    def fetch(path: str) -> Any:
        if "/check-runs?" not in path:
            return [{"sha": sha} for sha in listings]
        sha = path.split("/commits/", 1)[1].split("/", 1)[0]
        return {"check_runs": listings[sha]}

    return fetch


@pytest.mark.feature("lab-flakes-check-transport")
def test_snapshot_is_newest_first_and_contains_only_public_fields(tmp_path: Path) -> None:
    stored(tmp_path, FIRST, rows(FIRST, "tests/test_x.py::test_flaky"), NOW_S - 60)
    stored(tmp_path, SECOND, rows(SECOND, "tests/test_x.py::test_flaky"), NOW_S - 10)
    assert flakes.snapshot(LocalObjects(tmp_path), lambda: int(NOW_S * 1000)) == (
        row(SECOND, NOW_S - 10),
        row(),
    )


@pytest.mark.parametrize("budget", [checks.CHECK_RUN_BUDGET, checks.DISPATCH_BUDGET])
@pytest.mark.feature("lab-flakes-check-transport")
def test_check_cuts_whole_oldest_rows_and_never_publishes_private_fields(
    budget: checks.Budget, capsys: pytest.CaptureFixture[str]
) -> None:
    records = tuple(
        {**row(str(index)), "test": "tests/" + 'é\\"' * 200 + str(index), "tracebacks": "PRIVATE"}
        for index in range(500)
    )
    rendered = checks.render(output(records), budget)
    assert budget.size(rendered["text"]) <= budget.text
    assert budget.size(rendered["summary"]) <= budget.summary
    block = rendered["text"].split("```lab-flakes-v1\n", 1)[1].split("\n```", 1)[0]
    kept = [json.loads(line) for line in block.splitlines()]
    assert 0 < len(kept) < len(records)
    assert [item["run"] for item in kept] == [str(index) for index in range(len(kept))]
    assert all(set(item) == {"test", "run", "outcome", "at"} for item in kept)
    assert "PRIVATE" not in json.dumps(rendered)
    log = capsys.readouterr().out
    assert f"published: {len(kept)}" in log
    assert f"cut: {len(records) - len(kept)}" in log
    assert "tests/" not in log


@pytest.mark.feature("lab-flakes-check-transport")
def test_empty_snapshot_and_an_oversized_row_still_have_a_complete_marker() -> None:
    empty = checks.render(output(()))
    assert "lab-flakes-v1" not in empty["text"]
    assert "Lab flake snapshot: empty (lab-flakes-v1)" in empty["summary"]
    oversized = checks.render(output(({**row(), "test": "x" * 100_000},)))["text"]
    assert "```lab-flakes-v1\n```" in oversized
    assert len(oversized) <= checks.TEXT_LIMIT


@pytest.mark.feature("lab-flakes-check-transport")
def test_reader_chooses_newest_trusted_snapshot_and_keeps_source_time(tmp_path: Path) -> None:
    listings = {
        "a" * 40: [carrier([row(SECOND)], app={"slug": "untrusted"})],
        "b" * 40: [carrier([row(), row(SECOND, NOW_S - 8 * 86400)])],
    }
    target = flakes.checks_export("owner/repo", "lab-app", NOW_S, tmp_path, fetcher(listings))
    assert [json.loads(line) for line in target.read_text().splitlines()] == [{**row(), "at": NOW_S - 60}]


@pytest.mark.feature("lab-flakes-check-transport")
def test_reader_uses_newest_check_not_listing_order_and_empty_snapshot_stops_fallback(tmp_path: Path) -> None:
    older = carrier([row()], id=8, completed_at=datetime.fromtimestamp(NOW_S - 20, UTC).isoformat())
    target = flakes.checks_export(
        "owner/repo",
        "lab-app",
        NOW_S,
        tmp_path,
        fetcher({"a" * 40: [older, carrier([], output=checks.render(output(())))]}),
    )
    assert target.read_text() == ""


@pytest.mark.feature("lab-flakes-check-transport")
def test_reader_chooses_newest_snapshot_across_development_heads(tmp_path: Path) -> None:
    listings = {
        "a" * 40: [carrier([row()])],
        "b" * 40: [carrier([], id=10, completed_at=datetime.fromtimestamp(NOW_S - 1, UTC).isoformat())],
    }
    target = flakes.checks_export("owner/repo", "lab-app", NOW_S, tmp_path, fetcher(listings))
    assert target.read_text() == ""


@pytest.mark.feature("lab-flakes-check-transport")
def test_no_snapshot_is_a_plain_failure_without_a_report(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="snapshot"):
        flakes.checks_export("owner/repo", "lab-app", NOW_S, tmp_path, fetcher({"a" * 40: []}))
    assert not list(tmp_path.glob("*.jsonl"))


@pytest.mark.feature("lab-flakes-check-transport")
def test_reader_pages_checks_and_ignores_pending_or_old_carriers(tmp_path: Path) -> None:
    paths: list[str] = []

    def fetch(path: str) -> Any:
        paths.append(path)
        if "/check-runs?" not in path:
            return [{"sha": "a" * 40}]
        if path.endswith("page=1"):
            return {"check_runs": [carrier([row(SECOND)], status="in_progress")] * 100}
        return {"check_runs": [carrier([row()])]}

    target = flakes.checks_export("owner/repo", "lab-app", NOW_S, tmp_path, fetch)
    assert json.loads(target.read_text())["run"] == FIRST
    assert len(paths) == 3


@pytest.mark.feature("lab-flakes-check-transport")
def test_reader_rejects_private_fields_and_naive_time_without_writing_a_report(tmp_path: Path) -> None:
    for record in ({**row(), "tracebacks": "PRIVATE"}, {**row(), "at": "2027-01-02T00:00:00"}):
        with pytest.raises(ValueError):
            flakes.checks_export("owner/repo", "lab-app", NOW_S, tmp_path, fetcher({"a" * 40: [carrier([record])]}))
        assert not list(tmp_path.glob("*.jsonl"))


@pytest.mark.feature("lab-flakes-check-transport")
def test_snapshot_read_failure_does_not_expose_provider_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(*args: object) -> list[dict[str, str]]:
        raise OSError("PRIVATE provider address and credential")

    monkeypatch.setattr(flakes, "week", fail)
    assert flakes.snapshot(LocalObjects(tmp_path)) is None
    assert "PRIVATE" not in capsys.readouterr().out


@pytest.mark.feature("lab-flakes-check-transport")
def test_scheduler_attaches_snapshot_only_to_completed_required_output(
    lab: Callable[..., fixtures.Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    item = fixtures.unit(1)
    run = lab({fixtures.HEAD_A: fixtures.pull_plan({"lint": (item,)})})
    run.push(fixtures.HEAD_A)
    run.tick(0)
    state = run.grade(fixtures.HEAD_A)
    monkeypatch.setattr(flakes, "snapshot", lambda _: (row(),))
    assert run.engine._output(state, "lint", "completed").flakes is None
    assert run.engine._output(state, fixtures.scheduler.REQUIRED, "queued").flakes is None
    assert run.engine._output(state, fixtures.scheduler.REQUIRED, "completed").flakes == (row(),)


@pytest.mark.feature("lab-flakes-check-transport")
@pytest.mark.parametrize("shadow", [False, True])
def test_required_snapshot_round_trips_the_real_writer_name_and_output(
    lab: Callable[..., fixtures.Run], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shadow: bool
) -> None:
    item = fixtures.unit(1)
    run = lab({fixtures.HEAD_A: fixtures.pull_plan({"lint": (item,)})})
    run.push(fixtures.HEAD_A)
    run.tick(0)
    state = run.grade(fixtures.HEAD_A)
    monkeypatch.setattr(flakes, "snapshot", lambda _: (row(),))
    written = carrier(
        [],
        name=checks.name(fixtures.scheduler.REQUIRED, shadow),
        output=checks.render(run.engine._output(state, fixtures.scheduler.REQUIRED, "completed")),
    )
    target = flakes.checks_export("owner/repo", "lab-app", NOW_S, tmp_path, fetcher({fixtures.HEAD_A: [written]}))
    assert [json.loads(line) for line in target.read_text().splitlines()] == [{**row(), "at": NOW_S - 60}]


@pytest.mark.feature("lab-flakes-check-transport")
@pytest.mark.parametrize("name", ["lab/lint", "lab-shadow/lint", "required", "lab/required-extra"])
def test_reader_rejects_snapshots_on_other_lab_checks(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="snapshot"):
        flakes.checks_export(
            "owner/repo", "lab-app", NOW_S, tmp_path, fetcher({"a" * 40: [carrier([row()], name=name)]})
        )
    assert not list(tmp_path.glob("*.jsonl"))


@pytest.mark.feature("lab-flakes-check-transport")
def test_check_and_store_transport_count_one_run_and_do_not_renew_its_time(tmp_path: Path) -> None:
    reports = tmp_path / "reports" / "lab"
    reports.mkdir(parents=True)
    (reports / "lab-flakes.jsonl").write_text(
        json.dumps({key: row()[key] for key in ("test", "run", "outcome")}) + "\n"
    )
    flakes.checks_export("owner/repo", "lab-app", NOW_S, reports, fetcher({"a" * 40: [carrier([row()])]}))
    history, budget = tmp_path / "history", tmp_path / "budget"
    args = ["--history", str(history), "--reports", str(reports.parent), "--out", str(budget), "--now", str(NOW_S)]
    assert flake_budget.main(args) == 0
    [entry] = json.loads(budget.read_text())["retried"]
    assert entry["count"] == 1
    assert entry["sources"] == {FIRST: "lab"}
    [line] = [json.loads(item) for item in history.read_text().splitlines()]
    assert line["at"] == NOW_S - 60
    assert flake_budget.gather([line], [{**row(), "at": NOW_S - 60}], NOW_S + 8 * 86400, "lab") == []
