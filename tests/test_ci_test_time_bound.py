import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _records(folder: Path, *rows: tuple[str, float, float | None]) -> Path:
    path = folder / "cpu.jsonl"
    path.write_text(
        "".join(json.dumps({"nodeid": name, "seconds": took, "limit": limit}) + "\n" for name, took, limit in rows)
    )
    return path


@pytest.mark.feature("measured-test-time-bound")
@pytest.mark.parametrize(
    ("took", "limit", "named"),
    [
        (54.1, 60.0, True),
        (54.0, 60.0, False),
        (54.1, 180.0, False),
        (170.0, 180.0, True),
        (500.0, None, False),
        (500.0, 0.0, False),
    ],
)
def test_a_test_close_to_its_own_limit_fails_the_leg_by_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], took: float, limit: float | None, named: bool
) -> None:
    from scripts.ci_test_time_bound import main

    path = _records(tmp_path, ("t.py::test_quick", 1.0, 60.0), ("t.py::test_slow", took, limit))
    assert main([str(path)]) == int(named)
    message = f"::error title=Test close to its limit::t.py::test_slow took {took:.1f} of its {limit or 0:g} seconds\n"
    assert capsys.readouterr().out == (message if named else "")


@pytest.mark.feature("measured-test-time-bound")
def test_a_report_names_every_close_test_and_does_not_fail_the_leg(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.ci_test_time_bound import main

    path = _records(tmp_path, ("t.py::test_a", 55.0, 60.0), ("t.py::test_a", 56.0, 60.0), ("t.py::test_b", 59.0, 60.0))
    assert main([str(path), "--report"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "::warning title=Test close to its limit::t.py::test_a took 55.0 of its 60 seconds",
        "::warning title=Test close to its limit::t.py::test_a took 56.0 of its 60 seconds",
        "::warning title=Test close to its limit::t.py::test_b took 59.0 of its 60 seconds",
    ]


@pytest.mark.feature("measured-test-time-bound")
@pytest.mark.parametrize("content", [None, ""])
def test_a_leg_without_records_is_not_graded_as_fast(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str | None
) -> None:
    from scripts.ci_test_time_bound import main

    path = tmp_path / "cpu.jsonl"
    if content is not None:
        path.write_text(content)
    assert main([str(path)]) == 1
    assert capsys.readouterr().out == f"::error::No test times at {path}, so no test can be graded.\n"


@pytest.mark.feature("measured-test-time-bound")
def test_the_unit_legs_grade_the_time_of_every_test_that_ran() -> None:
    import yaml

    steps = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["unit"]["steps"]
    names = [step.get("name") for step in steps]
    step = steps[names.index("Name tests close to their limit")]
    assert names.index("Run tests") < names.index("Name tests close to their limit")
    assert step["run"] == "python -m scripts.ci_test_time_bound cpu.jsonl --report"
    assert step["if"] == "${{ !cancelled() && hashFiles('cpu.jsonl') != '' }}"


@pytest.mark.feature("measured-test-time-bound")
@pytest.mark.parametrize(
    "fault",
    [
        "",
        "SHARE = 0.9|SHARE = 0.95",
        "SHARE = 0.9|SHARE = 0.1",
        "{row['nodeid']} took|A test took",
        "return int(bool(close) and not report)|return 0",
        "return int(bool(close) and not report)|return 1",
    ],
)
def test_the_registered_check_fails_once_a_close_test_is_not_named_or_does_not_fail_the_leg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import time_bound
    from scripts.swarm import fresh_proof

    old, _, new = fault.partition("|")
    source = (ROOT / "scripts/ci_test_time_bound.py").read_text()
    assert old in source
    script = tmp_path / "bound.py"
    script.write_text(source.replace(old, new) if fault else source)
    monkeypatch.setattr(time_bound, "SCRIPT", script)

    assert fresh_proof.CHECKS["test-time-bound"]() is not bool(fault)
