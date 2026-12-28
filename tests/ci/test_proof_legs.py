import json
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_proof_legs, ci_proof_outcome

ROOT = Path(__file__).resolve().parents[2]
LEG: dict[str, Any] = {"leg": 1, "paths": "tests/test_a.py tests/test_b.py"}
GOOD: dict[str, Any] = {
    "leg": 1,
    "paths": ["tests/test_a.py", "tests/test_b.py"],
    "items": 5,
    "counts": {"passed": 4, "skipped": 1},
}


def _legs(*paths: list[str]) -> list[dict[str, Any]]:
    return [{"leg": number, "paths": " ".join(leg)} for number, leg in enumerate(paths, 1)]


def _record(leg: int, paths: list[str], items: int | None, attempt: int = 1, **counts: int) -> dict[str, Any]:
    return {"leg": leg, "attempt": attempt, "paths": paths, "items": items, "counts": counts}


def _grade_attempts(tmp_path: Path, *records: dict[str, Any]) -> int:
    """Grade records laid out as their artifacts are downloaded, each in a directory of its own."""
    for record in records:
        artifact = tmp_path / f"proof-reports-leg-{record['leg']}-attempt-{record['attempt']}"
        artifact.mkdir()
        (artifact / f"focused-leg-{record['leg']}.json").write_text(json.dumps(record))
    legs = _legs(["tests/test_a.py"], ["tests/test_b.py"])
    environ = {
        "PLAN_RESULT": "success",
        "LEGS_RESULT": "success",
        "MATRIX": json.dumps({"include": legs}),
        "REQUESTED": "tests/test_a.py tests/test_b.py",
    }
    return ci_proof_legs.grade(tmp_path, environ)


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
@pytest.mark.parametrize(("seconds", "count"), [(300.0, 1), (300.5, 2), (600.0, 2), (601.0, 3)])
def test_a_leg_holds_about_three_hundred_recorded_seconds(seconds: float, count: int) -> None:
    paths = [f"tests/test_{index}.py" for index in range(4)]
    legs = ci_proof_legs.plan(paths, {f"{path}::test_case": seconds / 4 for path in paths})
    assert len(legs) == count
    assert sorted(path for leg in legs for path in leg) == paths


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_a_small_request_stays_one_leg_in_request_order() -> None:
    durations = {"tests/test_b.py::test_x": 150.0, "tests/test_a.py::test_y": 150.0}
    assert ci_proof_legs.plan(["tests/test_b.py", "tests/test_a.py"], durations) == [
        ["tests/test_b.py", "tests/test_a.py"]
    ]


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_a_heavy_request_takes_at_most_six_legs() -> None:
    paths = [f"tests/test_{index}.py" for index in range(8)]
    legs = ci_proof_legs.plan(paths, {f"{path}::test_case": 400.0 for path in paths})
    assert len(legs) == 6
    assert sorted(path for leg in legs for path in leg) == paths


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_a_request_never_takes_more_legs_than_it_has_groups() -> None:
    durations = {"tests/test_a.py::test_x": 1000.0, "tests/test_b.py::test_y": 1000.0}
    assert ci_proof_legs.plan(["tests/test_a.py", "tests/test_b.py"], durations) == [
        ["tests/test_a.py"],
        ["tests/test_b.py"],
    ]


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_the_heaviest_group_goes_first_to_the_lightest_leg() -> None:
    durations = {
        "tests/test_a.py::test_x": 250.0,
        "tests/test_b.py::test_x": 150.0,
        "tests/test_c.py::test_x": 100.0,
        "tests/test_d.py::test_x": 50.0,
    }
    requested = ["tests/test_d.py", "tests/test_c.py", "tests/test_b.py", "tests/test_a.py"]
    assert ci_proof_legs.plan(requested, durations) == [
        ["tests/test_d.py", "tests/test_a.py"],
        ["tests/test_c.py", "tests/test_b.py"],
    ]


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
@pytest.mark.parametrize(("files", "count"), [(30, 1), (31, 2)])
def test_a_path_without_a_recorded_duration_weighs_ten_seconds(files: int, count: int) -> None:
    assert len(ci_proof_legs.plan([f"tests/test_{index}.py" for index in range(files)], {})) == count


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
@pytest.mark.parametrize(
    ("requested", "node"),
    [
        ("tests/test_a.py", "tests/test_a.py::test_x"),
        ("tests/test_a.py::TestCase", "tests/test_a.py::TestCase::test_x"),
        ("tests/test_a.py::test_x", "tests/test_a.py::test_x[1]"),
        ("tests/test_a.py::test_x[1]", "tests/test_a.py::test_x[1]"),
        ("tests/test_a.py::TestCase::test_x", "tests/test_a.py::TestCase::test_x"),
        ("tests/unit", "tests/unit/test_a.py::test_x"),
        ("tests/unit/", "tests/unit/test_a.py::test_x"),
        ("tests/./unit", "tests/unit/test_a.py::test_x"),
        ("tests//unit/test_a.py", "tests/unit/test_a.py::test_x"),
        ("tests/./test_a.py::test_x[a//b]", "tests/test_a.py::test_x[a//b]"),
    ],
)
def test_a_request_weighs_the_recorded_seconds_it_selects(requested: str, node: str) -> None:
    assert ci_proof_legs.plan([requested, "tests/test_z.py"], {node: 400.0}) == [[requested], ["tests/test_z.py"]]


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
@pytest.mark.parametrize(
    ("requested", "node"),
    [
        ("tests/test_a.py::test_x", "tests/test_a.py::test_xy"),
        ("tests/unit", "tests/unit_more/test_a.py::test_x"),
        ("tests/test_a.py::test_x", "tests/test_b.py::test_x"),
    ],
)
def test_a_request_does_not_weigh_seconds_it_does_not_select(requested: str, node: str) -> None:
    assert ci_proof_legs.plan([requested, "tests/test_z.py"], {node: 400.0}) == [[requested, "tests/test_z.py"]]


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_a_file_its_node_ids_and_paths_under_a_requested_directory_share_one_leg() -> None:
    requested = [
        "tests/unit/test_a.py",
        "tests/test_b.py::test_x",
        "tests/unit",
        "tests/unit_more/test_c.py",
        "tests/test_b.py",
    ]
    durations = {
        "tests/unit/test_a.py::test_y": 400.0,
        "tests/test_b.py::test_z": 400.0,
        "tests/unit_more/test_c.py::test_w": 400.0,
    }
    assert sorted(ci_proof_legs.plan(requested, durations)) == [
        ["tests/test_b.py::test_x", "tests/test_b.py"],
        ["tests/unit/test_a.py", "tests/unit"],
        ["tests/unit_more/test_c.py"],
    ]


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_node_ids_of_one_file_share_one_leg_without_the_file_requested() -> None:
    requested = ["tests/test_a.py::test_x", "tests/test_a.py::test_y"]
    durations = {"tests/test_a.py::test_x": 400.0, "tests/test_a.py::test_y": 400.0}
    assert ci_proof_legs.plan(requested, durations) == [requested]


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_a_directory_with_a_trailing_slash_or_dot_segment_groups_and_weighs_as_its_normal_form() -> None:
    requested = ["tests/swarm/", "tests/swarm_ledger/", "tests/./swarm/test_a.py", "tests/swarm_ledger//test_b.py"]
    durations = {"tests/swarm/test_a.py::test_x": 400.0, "tests/swarm_ledger/test_b.py::test_y": 400.0}
    assert ci_proof_legs.plan(requested, durations) == [
        ["tests/swarm/", "tests/./swarm/test_a.py"],
        ["tests/swarm_ledger/", "tests/swarm_ledger//test_b.py"],
    ]


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_the_measured_contract_request_lands_every_path_in_exactly_one_leg() -> None:
    requested = [
        "tests/test_gate_protected.py",
        "tests/test_ci_gate_workflow.py",
        "tests/test_ci_reuse.py",
        "tests/test_ci_anton_runners.py",
        "tests/contracts/ci_tiers/test_duration_admission.py",
        "tests/test_gate_protected_lab_queue.py",
        "tests/test_gate_protected.py::test_unknown",
        "tests/test_ci_budget.py",
    ]
    legs = ci_proof_legs.plan(requested, json.loads((ROOT / ci_proof_legs.DURATIONS).read_text()))
    assert 1 <= len(legs) <= ci_proof_legs.MAX_LEGS
    assert sorted(path for leg in legs for path in leg) == sorted(requested)
    assert all(leg for leg in legs)


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_a_leg_that_ran_its_paths_and_every_collected_case_proves_them() -> None:
    assert ci_proof_legs.leg_problems(LEG, GOOD) == []


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (
            {"paths": ["tests/test_a.py"]},
            "leg 1 ran tests/test_a.py instead of its planned tests/test_a.py tests/test_b.py",
        ),
        (
            {"paths": ["tests/test_b.py", "tests/test_a.py"]},
            "leg 1 ran tests/test_b.py tests/test_a.py instead of its planned tests/test_a.py tests/test_b.py",
        ),
        ({"counts": {"passed": 4, "skipped": 1, "failed": 1}}, "leg 1 has 1 failed or errored cases"),
        ({"counts": {"passed": 5, "error": 2}}, "leg 1 has 2 failed or errored cases"),
        ({"counts": {"passed": 5, "errors": 3}}, "leg 1 has 3 failed or errored cases"),
        ({"items": None}, "leg 1 names no collected case"),
        ({"items": 0}, "leg 1 names no collected case"),
        ({"counts": {"passed": 3, "failed": 1, "error": 1}}, "leg 1 has 2 failed or errored cases"),
        ({"counts": {"passed": 3, "xfailed": 1}}, "leg 1 reached an outcome for 4 of the 5 cases it collected"),
    ],
)
def test_a_leg_record_that_misses_a_planned_path_or_case_is_a_problem(change: dict[str, Any], problem: str) -> None:
    assert ci_proof_legs.leg_problems(LEG, {**GOOD, **change}) == [problem]


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
@pytest.mark.parametrize("outcome", ["passed", "skipped", "xfailed", "xpassed"])
def test_every_completed_outcome_counts_toward_the_collected_cases(outcome: str) -> None:
    assert ci_proof_legs.leg_problems(LEG, {**GOOD, "items": 2, "counts": {outcome: 2}}) == []


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_a_leg_with_more_outcomes_than_collected_items_still_proves_its_cases() -> None:
    assert ci_proof_legs.leg_problems(LEG, {**GOOD, "items": 2, "counts": {"passed": 2, "skipped": 1}}) == []


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_a_planned_leg_without_a_record_is_a_problem() -> None:
    assert ci_proof_legs.leg_problems(LEG, None) == ["leg 1 left no case record"]


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_legs_holding_every_requested_path_once_with_good_records_prove_the_request() -> None:
    legs = _legs(["tests/test_a.py"], ["tests/test_b.py", "tests/test_c.py"])
    records = {
        1: _record(1, ["tests/test_a.py"], 2, passed=2),
        2: _record(2, ["tests/test_b.py", "tests/test_c.py"], 3, passed=3),
    }
    requested = ["tests/test_c.py", "tests/test_a.py", "tests/test_b.py"]
    assert ci_proof_legs.verdict(legs, requested, records, "success") == []


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
@pytest.mark.parametrize(
    ("legs", "requested"),
    [
        (_legs(["tests/test_a.py"]), ["tests/test_a.py", "tests/test_b.py"]),
        (_legs(["tests/test_a.py"], ["tests/test_a.py"]), ["tests/test_a.py"]),
    ],
)
def test_legs_that_drop_or_repeat_a_requested_path_fail_the_verdict(
    legs: list[dict[str, Any]], requested: list[str]
) -> None:
    records = {leg["leg"]: _record(leg["leg"], leg["paths"].split(), 1, passed=1) for leg in legs}
    assert ci_proof_legs.verdict(legs, requested, records, "success") == [
        "the legs do not hold every requested path exactly once"
    ]


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped"])
def test_leg_jobs_that_did_not_succeed_fail_the_verdict_with_every_leg_problem(result: str) -> None:
    legs = _legs(["tests/test_a.py"], ["tests/test_b.py"])
    records = {1: _record(1, ["tests/test_a.py"], 1, passed=1)}
    assert ci_proof_legs.verdict(legs, ["tests/test_a.py", "tests/test_b.py"], records, result) == [
        f"the leg jobs ended {result}",
        "leg 2 left no case record",
    ]


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
@pytest.mark.parametrize(
    ("counts", "problems"),
    [
        ({"passed": 2}, []),
        ({"xfailed": 1, "skipped": 1}, []),
        ({"skipped": 2}, ["no leg completed a selected test"]),
    ],
)
def test_a_skipped_only_leg_passes_while_some_leg_completed_a_case(counts: dict[str, int], problems: list[str]) -> None:
    legs = _legs(["tests/test_a.py"], ["tests/test_memory_postgres_parity.py"])
    records = {
        1: _record(1, ["tests/test_a.py"], 2, **counts),
        2: _record(2, ["tests/test_memory_postgres_parity.py"], 3, skipped=3),
    }
    requested = ["tests/test_a.py", "tests/test_memory_postgres_parity.py"]
    assert ci_proof_legs.verdict(legs, requested, records, "success") == problems


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_the_verdict_prints_each_leg_and_the_total_and_passes_when_every_case_ran(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    legs = _legs(["tests/test_a.py"], ["tests/test_b.py", "tests/test_c.py"])
    (tmp_path / "focused-leg-2.json").write_text(
        json.dumps(_record(2, ["tests/test_b.py", "tests/test_c.py"], 5, skipped=1, passed=4))
    )
    (tmp_path / "focused-leg-1.json").write_text(json.dumps(_record(1, ["tests/test_a.py"], 3, passed=3)))
    (tmp_path / "source-7.xml").write_text("<testsuites/>")
    environ = {
        "PLAN_RESULT": "success",
        "LEGS_RESULT": "success",
        "MATRIX": json.dumps({"include": legs}),
        "REQUESTED": "tests/test_a.py tests/test_b.py tests/test_c.py",
    }
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    assert ci_proof_legs.main(["verdict", str(tmp_path)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "leg 1: 1 paths, 3 collected, 3 passed",
        "leg 2: 2 paths, 5 collected, 4 passed, 1 skipped",
        "2 legs collected 8 cases: 7 passed, 1 skipped",
    ]


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_the_verdict_names_every_problem_as_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    legs = _legs(["tests/test_a.py"], ["tests/test_b.py"])
    (tmp_path / "focused-leg-1.json").write_text(json.dumps(_record(1, ["tests/test_a.py"], 2, passed=1, failed=1)))
    (tmp_path / "focused-leg-2.json").write_text(json.dumps(_record(2, ["tests/test_b.py"], None)))
    environ = {
        "PLAN_RESULT": "success",
        "LEGS_RESULT": "failure",
        "MATRIX": json.dumps({"include": legs}),
        "REQUESTED": "tests/test_a.py tests/test_b.py",
    }
    assert ci_proof_legs.grade(tmp_path, environ) == 1
    assert capsys.readouterr().out.splitlines() == [
        "leg 1: 1 paths, 2 collected, 1 failed, 1 passed",
        "leg 2: 1 paths, None collected, ",
        "2 legs collected 2 cases: 1 failed, 1 passed",
        "::error title=Focused proof legs::the leg jobs ended failure",
        "::error title=Focused proof legs::leg 1 has 1 failed or errored cases",
        "::error title=Focused proof legs::leg 2 names no collected case",
    ]


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
@pytest.mark.parametrize(("older", "newer"), [(1, 2), (9, 10)])
@pytest.mark.parametrize("newest_first", [False, True])
@pytest.mark.parametrize(("before", "after", "code"), [("passed", "failed", 1), ("failed", "passed", 0)])
def test_the_newest_attempt_of_a_leg_decides(
    tmp_path: Path, older: int, newer: int, newest_first: bool, before: str, after: str, code: int
) -> None:
    other = _record(2, ["tests/test_b.py"], 1, newer, passed=1)
    attempts = [
        _record(1, ["tests/test_a.py"], 3, older, **{before: 3}),
        _record(1, ["tests/test_a.py"], 3, newer, **{after: 3}),
    ]
    assert _grade_attempts(tmp_path, other, *(attempts[::-1] if newest_first else attempts)) == code


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_a_leg_that_was_not_rerun_keeps_its_older_record(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    records = [
        _record(1, ["tests/test_a.py"], 3, 1, failed=3),
        _record(1, ["tests/test_a.py"], 3, 2, passed=3),
        _record(2, ["tests/test_b.py"], 4, 1, passed=4),
    ]
    assert _grade_attempts(tmp_path, *records) == 0
    assert capsys.readouterr().out.splitlines() == [
        "leg 1: 1 paths, 3 collected, 3 passed",
        "leg 2: 1 paths, 4 collected, 4 passed",
        "2 legs collected 7 cases: 7 passed",
    ]


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped"])
def test_a_plan_that_did_not_succeed_fails_the_verdict_before_any_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], result: str
) -> None:
    monkeypatch.setenv("PLAN_RESULT", result)
    assert ci_proof_legs.main(["verdict", str(tmp_path)]) == 1
    assert capsys.readouterr().out == f"::error title=Focused proof legs::the plan job ended {result}\n"


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_the_plan_writes_the_leg_matrix_and_the_requested_paths_as_job_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / ".test_durations").write_text(
        json.dumps({"tests/test_a.py::test_x": 400.0, "tests/test_b.py::test_y": 5.0, "tests/test_c.py::test_z": 5.0})
    )
    output = tmp_path / "output"
    output.write_text("earlier=1\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TEST_PATHS", "tests/test_b.py tests/test_a.py tests/test_c.py")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert ci_proof_legs.main(["plan"]) == 0
    matrix = {
        "include": [{"leg": 1, "paths": "tests/test_a.py"}, {"leg": 2, "paths": "tests/test_b.py tests/test_c.py"}]
    }
    assert output.read_text() == (
        f"earlier=1\nmatrix={json.dumps(matrix)}\npaths=tests/test_b.py tests/test_a.py tests/test_c.py\n"
    )
    assert capsys.readouterr().out == "leg 1: tests/test_a.py\nleg 2: tests/test_b.py tests/test_c.py\n"


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_a_leg_records_its_paths_collected_items_and_outcomes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = tmp_path / "focused-proof.log"
    log.write_text(
        "created: 2/2 workers\r2 workers [7 items]\n"
        "[gw0] [ 14%] PASSED tests/test_a.py::test_x\n"
        "=== 6 passed, 1 skipped, 2 warnings in 3.10s ===\n"
    )
    reports = tmp_path / "temp" / "proof-reports"
    monkeypatch.setenv("TEST_LEG", "3")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.setenv("TEST_PATHS", "tests/test_a.py tests/test_b.py::test_y")
    monkeypatch.setenv("PROOF_REPORT_DIR", str(reports))
    assert ci_proof_outcome.main([str(log)]) == 0
    assert ci_proof_outcome.main([str(log)]) == 0
    assert json.loads((reports / "focused-leg-3.json").read_text()) == {
        "leg": 3,
        "attempt": 2,
        "paths": ["tests/test_a.py", "tests/test_b.py::test_y"],
        "items": 7,
        "counts": {"passed": 6, "skipped": 1, "warnings": 2},
        "broke": [],
    }


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_a_red_leg_still_records_its_counts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = tmp_path / "focused-proof.log"
    log.write_bytes(
        b"\xff \x1b[1m1 worker [1 item]\x1b[0m\nINTERNALERROR> KeyError\n"
        b"\x1b[31m=== \x1b[1m1 failed\x1b[0m\x1b[31m in 0.20s ===\x1b[0m\n"
    )
    monkeypatch.setenv("TEST_LEG", "1")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("TEST_PATHS", "tests/test_a.py")
    monkeypatch.setenv("PROOF_REPORT_DIR", str(tmp_path))
    assert ci_proof_outcome.main([str(log)]) == 1
    assert json.loads((tmp_path / "focused-leg-1.json").read_text()) == {
        "leg": 1,
        "attempt": 1,
        "paths": ["tests/test_a.py"],
        "items": 1,
        "counts": {"failed": 1},
        "broke": None,
    }


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_a_red_leg_names_the_files_of_its_broken_cases_once() -> None:
    log = (
        "3 workers [9 items]\n"
        "[gw0] [ 14%] FAILED tests/test_a.py::test_x[one two] \n"
        "=========================== short test summary info ============================\n"
        "\x1b[31mFAILED\x1b[0m tests/test_b.py::test_y[tests/test_c.py@1/1] - assert 1 == 2\n"
        "FAILED tests/test_a.py::test_x[one two] - ValueError: ERROR tests/test_d.py\n"
        "ERROR tests/test_a.py::test_z - KeyError\n"
        "ERROR tests/test_e.py - ImportError\n"
        "=== 2 failed, 5 passed, 2 errors in 0.20s ===\n"
    )

    assert ci_proof_outcome.record(log, "1", "tests", "1")["broke"] == [
        "tests/test_a.py",
        "tests/test_b.py",
        "tests/test_e.py",
    ]


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
@pytest.mark.parametrize(
    ("leg", "log", "code"),
    [
        ("2", "2 workers [3 items]\n=== 3 skipped in 0.10s ===\n", 0),
        ("", "2 workers [3 items]\n=== 3 skipped in 0.10s ===\n", 1),
        ("2", "2 workers [0 items]\n=== no tests ran in 0.10s ===\n", 1),
        ("2", "2 workers [3 items]\nINTERNALERROR> KeyError\n=== 3 skipped in 0.10s ===\n", 1),
    ],
)
def test_a_leg_accepts_a_skipped_only_run_while_a_single_proof_needs_a_completed_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, leg: str, log: str, code: int
) -> None:
    path = tmp_path / "focused-proof.log"
    path.write_text(log)
    monkeypatch.setenv("TEST_LEG", leg)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("TEST_PATHS", "tests/test_memory_postgres_parity.py")
    monkeypatch.setenv("PROOF_REPORT_DIR", str(tmp_path))
    assert ci_proof_outcome.main([str(path)]) == code


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_a_log_without_a_collection_line_records_no_items() -> None:
    assert ci_proof_outcome.record("=== 1 passed in 0.10s ===\n", "2", "tests/test_a.py", "3") == {
        "leg": 2,
        "attempt": 3,
        "paths": ["tests/test_a.py"],
        "items": None,
        "counts": {"passed": 1},
        "broke": [],
    }


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
@pytest.mark.parametrize(
    ("log", "counts"),
    [
        ("=== 2 passed in a in 1.00s ===\n", {"passed in a": 2}),
        ("=== 1 passed in 1.00s ===\n=== 3 failed, 4 passed in 2.00s ===\n", {"failed": 3, "passed": 4}),
        ("collecting ...\n", {}),
    ],
)
def test_the_counts_name_each_number_by_every_word_after_it_on_the_last_summary(
    log: str, counts: dict[str, int]
) -> None:
    assert ci_proof_outcome.counts(log) == counts


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
@pytest.mark.parametrize("leg", [None, ""])
def test_a_run_outside_a_leg_writes_no_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, leg: str | None) -> None:
    log = tmp_path / "focused-proof.log"
    log.write_text("2 workers [1 item]\n=== 1 passed in 0.10s ===\n")
    if leg is None:
        monkeypatch.delenv("TEST_LEG", raising=False)
    else:
        monkeypatch.setenv("TEST_LEG", leg)
    monkeypatch.setenv("PROOF_REPORT_DIR", str(tmp_path / "reports"))
    assert ci_proof_outcome.main([str(log)]) == 0
    assert not (tmp_path / "reports").exists()
