"""A flake the CI lab stored reaches the flake budget the swarm tick keeps, over the lab's control port."""

import json
import subprocess
import threading
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.ci_budget import defects
from scripts.ci_budget import flakes as budget
from scripts.ci_lab import flakes, lease_api, objects
from scripts.swarm import lab_control
from tests.ci_lab.test_flakes import FIRST, NOW_S, OLD, SECOND, WEEK_S, rows, stored
from tests.joined_server import joined
from tests.test_ci_budget_flakes import OTHER, TEST, TEXT, _budget, _gh

TOKEN = "tok"
ENVIRON = {lab_control.TOKEN: TOKEN}
NOW_MS = int(NOW_S * 1000)
RUN = "31"
NOW = "2027-01-15T08:00:00+00:00"
WEEK_AGO = "2027-01-08T08:00:00+00:00"
REPAIRED = "2027-01-15T07:00:00Z"
REPAIRED_S = NOW_S - 3600


@pytest.fixture
def lab_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    from tests.store_double import StoreDouble

    read = partial(flakes.week, objects.LocalObjects(tmp_path), lambda: NOW_MS)
    server = joined(
        lease_api.serve_control("127.0.0.1", 0, lease_api.ControlRoutes(StoreDouble(), TOKEN, lambda: NOW_MS, read))
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(lab_control, "CONTROL_PORT", server.server_address[1])
    monkeypatch.setenv(lab_control.TOKEN, TOKEN)
    yield "http://127.0.0.1:8800"
    server.shutdown()
    server.server_close()
    thread.join(10)


def swarm(lab_url: str) -> Any:
    return SimpleNamespace(repo="/repo", lab_url=lab_url)


def refreshed(artifact: dict[str, Any], lab_url: str) -> tuple[list[str], list[str]]:
    from tests.store_double import StoreDouble

    filed: list[str] = []
    ledger: Any = SimpleNamespace(followup=lambda slug, text, **kwargs: filed.append(text))
    store: Any = SimpleNamespace(redis=StoreDouble())
    actions = budget.refresh("sw", swarm(lab_url), store, ledger, defects.REFRESH_MS, run=_gh([], artifact))
    return filed, actions


@pytest.mark.feature("lab-flakes-reach-tick-budget")
def test_a_flake_the_lab_stored_is_in_the_budget_the_tick_reads_with_source_lab_and_is_filed(
    tmp_path: Path, lab_url: str
) -> None:
    stored(tmp_path, FIRST, rows(FIRST, f"{TEST}[dark]", OTHER), NOW_S - WEEK_S)
    stored(tmp_path, OLD, rows(OLD, OTHER), NOW_S - WEEK_S - 1)
    actions_once = {"test": TEST, "count": 1, "runs": [RUN]}
    artifact = {"flaky_tests": 1, "over_budget": [], "retried": [actions_once]}

    assert lab_control.flakes(lab_url, ENVIRON) == [
        {"test": f"{TEST}[dark]", "run": FIRST, "at": WEEK_AGO},
        {"test": OTHER, "run": FIRST, "at": WEEK_AGO},
    ]
    times = {FIRST: WEEK_AGO}
    both = {"test": TEST, "count": 2, "runs": [RUN, FIRST], "sources": {RUN: "actions", FIRST: "lab"}, "times": times}
    once = {"test": OTHER, "count": 1, "runs": [FIRST], "sources": {FIRST: "lab"}, "times": times}
    assert budget.dev_budget(swarm(lab_url), "dev", _gh([], artifact)) == {
        "flaky_tests": 2,
        "over_budget": [both],
        "retried": [both, once],
    }
    assert refreshed(artifact, lab_url) == (
        [TEXT],
        ["filed a ledger follow up for a test flaky in 2 dev runs within seven days"],
    )
    assert artifact["retried"] == [{"test": TEST, "count": 1, "runs": [RUN]}]


@pytest.mark.feature("lab-flakes-reach-tick-budget")
def test_one_lab_run_read_again_counts_once_and_two_lab_runs_alone_are_over_budget() -> None:
    row = {"test": TEST, "run": FIRST}
    assert budget.with_lab({}, [row, row])["over_budget"] == []
    assert budget.with_lab({}, [row, {"test": TEST, "run": SECOND}])["over_budget"] == [
        {"test": TEST, "count": 2, "runs": [FIRST, SECOND], "sources": {FIRST: "lab", SECOND: "lab"}}
    ]


@pytest.mark.feature("lab-flakes-reach-tick-budget")
def test_a_lab_run_the_artifact_already_names_keeps_its_source_and_count() -> None:
    entry = {"test": TEST, "count": 2, "runs": [RUN, FIRST], "sources": {RUN: "actions", FIRST: "lab"}}
    found = {"flaky_tests": 1, "over_budget": [entry], "retried": [entry]}
    assert budget.with_lab(found, [{"test": TEST, "run": FIRST}]) == found


@pytest.mark.feature("lab-flakes-reach-tick-budget")
@pytest.mark.parametrize("error", [lab_control.LabError("the lab is unreachable"), KeyError("flakes")])
def test_a_lab_that_cannot_be_read_leaves_the_actions_budget_as_it_is(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    def failing(url: str, environ: object) -> list[dict[str, str]]:
        raise error

    monkeypatch.setattr(lab_control, "flakes", failing)
    assert budget.dev_budget(swarm("http://lab"), "dev", _gh([], _budget(TEST))) == _budget(TEST)
    assert "ci budget skipped reading the lab flake rows" in capsys.readouterr().err
    filed, _ = refreshed(_budget(TEST), "http://lab")
    assert filed == [TEXT]


@pytest.mark.feature("lab-flakes-reach-tick-budget")
def test_a_branch_with_no_artifact_still_counts_the_lab_rows(tmp_path: Path, lab_url: str) -> None:
    stored(tmp_path, FIRST, rows(FIRST, TEST), NOW_S)
    empty = _gh([], artifact="")
    assert budget.dev_budget(swarm(lab_url), "dev", empty)["retried"] == [
        {"test": TEST, "count": 1, "runs": [FIRST], "sources": {FIRST: "lab"}, "times": {FIRST: NOW}}
    ]


@pytest.mark.feature("lab-flakes-reach-tick-budget")
def test_the_lab_hands_its_flake_rows_only_to_the_control_token_and_a_swarm_without_a_lab_asks_none(
    tmp_path: Path, lab_url: str
) -> None:
    stored(tmp_path, FIRST, rows(FIRST, TEST), NOW_S)
    with pytest.raises(lab_control.LabError, match="refused the control token"):
        lab_control.flakes(lab_url, {lab_control.TOKEN: "other"})
    assert lab_control.flakes("", {}) == []


@pytest.mark.feature("lab-flakes-reach-tick-budget")
def test_the_week_drops_a_row_that_was_not_flaky(tmp_path: Path) -> None:
    failed = rows(SECOND, OTHER).replace(b'"flaky"', b'"failed"')
    stored(tmp_path, FIRST, rows(FIRST, TEST) + b"\n" + failed, NOW_S)
    assert flakes.week(objects.LocalObjects(tmp_path), lambda: NOW_MS) == [{"test": TEST, "run": FIRST, "at": NOW}]


@pytest.mark.feature("lab-flakes-reach-tick-budget")
def test_a_planted_test_flaky_in_two_lab_runs_is_not_filed_and_a_real_one_beside_it_is(
    tmp_path: Path, lab_url: str
) -> None:
    planted = "tests/ci_lab/test_lab_fail_once.py::test_a_planted_test_fails_its_first_lab_attempt_and_passes_the_retry"
    stored(tmp_path, FIRST, rows(FIRST, planted, TEST), NOW_S)
    stored(tmp_path, SECOND, rows(SECOND, planted, TEST), NOW_S)
    assert refreshed({}, lab_url) == (
        [TEXT],
        ["filed a ledger follow up for a test flaky in 2 dev runs within seven days"],
    )


@pytest.mark.feature("lab-flakes-reach-tick-budget")
def test_the_planted_module_left_out_of_the_flake_count_is_the_one_the_retry_plants_add() -> None:
    plants = [json.loads(path.read_text()) for path in (Path(__file__).parent / "plants").glob("*.json")]
    assert {edit["path"] for plant in plants if plant.get("retry") for edit in plant["edits"]} == {budget.PLANTED}


def refreshed_after_repair(lab_url: str) -> tuple[list[str], list[str]]:
    from tests.store_double import StoreDouble

    listing = _gh([], artifact="")

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        if "/actions/artifacts" in command[2]:
            return listing(command, **kwargs)
        answer = REPAIRED if command[2].endswith("/commits/fix-sha/pulls") else "fix-sha"
        return subprocess.CompletedProcess(command, 0, f"{answer}\n", "")

    filed: list[str] = []
    ledger: Any = SimpleNamespace(followup=lambda slug, text, **kwargs: filed.append(text))
    store: Any = SimpleNamespace(redis=StoreDouble())
    actions = budget.refresh("sw", swarm(lab_url), store, ledger, defects.REFRESH_MS, run=run)
    return filed, actions


@pytest.mark.feature("lab-flakes-before-repair-dropped")
@pytest.mark.parametrize(
    ("first_s", "second_s", "counted"),
    [
        (REPAIRED_S - 1, REPAIRED_S + 1, 1),
        (REPAIRED_S - 2, REPAIRED_S - 1, 0),
        (REPAIRED_S, REPAIRED_S + 1, 2),
    ],
    ids=["one-before-one-after", "both-before", "at-repair-and-after"],
)
def test_a_lab_retry_from_before_the_repair_of_its_test_is_dropped_and_a_later_one_raises_it(
    tmp_path: Path, lab_url: str, first_s: float, second_s: float, counted: int
) -> None:
    stored(tmp_path, FIRST, rows(FIRST, TEST), first_s)
    stored(tmp_path, SECOND, rows(SECOND, TEST), second_s)

    dropped = [f"{2 - counted} retry passes were before the newest test change"] if counted < 2 else []
    raised = [f"filed a ledger follow up for a test flaky in {counted} dev runs within seven days"] if counted else []
    assert refreshed_after_repair(lab_url) == (
        [TEXT.replace("in 2 dev runs", f"in {counted} dev runs")] if counted else [],
        dropped + raised,
    )


@pytest.mark.feature("lab-flakes-before-repair-dropped")
def test_a_lab_retry_with_no_known_time_still_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    undated = [{"test": TEST, "run": FIRST}, {"test": TEST, "run": SECOND}]
    monkeypatch.setattr(lab_control, "flakes", lambda url, environ: undated)
    assert refreshed_after_repair("http://lab") == (
        [TEXT],
        ["filed a ledger follow up for a test flaky in 2 dev runs within seven days"],
    )
