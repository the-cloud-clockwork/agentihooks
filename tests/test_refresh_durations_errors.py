import json
import runpy
import sys
from pathlib import Path

import pytest

from tests import duration_coverage, refresh_durations
from tests.test_docs_sanity import test_each_token_shape_is_flagged_by_its_own_rule as docs_shapes

pytestmark = pytest.mark.unit


def _shard(samples, run, version, shard, durations):
    path = samples / run / f"durations-{version}-{shard}"
    path.mkdir(parents=True)
    (path / "durations.json").write_text(durations if isinstance(durations, str) else json.dumps(durations))


def test_refresh_records_every_collected_test_with_a_measured_default(tmp_path, monkeypatch):
    samples = tmp_path / "samples"
    measured = {f"t.py::test_{index}": float(index + 1) for index in range(10)}
    _shard(samples, "12", "3.12", 1, {f"{node}@serial": value for node, value in measured.items()})
    collected = [*measured, "t.py::new"]
    monkeypatch.setattr(refresh_durations, "_ROOT", tmp_path)
    monkeypatch.setattr(refresh_durations, "collected_tests", lambda root: collected)
    refresh_durations.main(["--samples", str(samples), "--ci-run", "12", "--ci", "5"])
    for name in (".test_durations", ".test_durations-3.12"):
        refreshed = json.loads((tmp_path / name).read_text())
        assert refreshed == {**measured, "t.py::new": 5.5}


@pytest.mark.feature("duration-newest-test-sample")
def test_a_refresh_keeps_the_newest_sample_of_each_test_beyond_five_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    samples = tmp_path / "samples"
    collected = ["t.py::oldest_only", "t.py::repeated"]
    versions = ("3.12", "3.13")
    monkeypatch.setattr(refresh_durations, "VERSIONS", versions)
    for index, version in enumerate(versions):
        offset = index * 100
        for run in range(7, 13):
            durations = {f"t.py::repeated@group{run}": float(run + offset)}
            if run == 7:
                durations.update({"t.py::oldest_only": float(2 + offset), "t.py::removed": 999.0})
            _shard(samples, str(run), version, 1, durations)
    monkeypatch.setattr(refresh_durations, "_ROOT", tmp_path)
    monkeypatch.setattr(refresh_durations, "collected_tests", lambda root: collected)
    refresh_durations.main(["--samples", str(samples), "--ci-run", "12", "--ci", "5"])
    for index, version in enumerate(versions):
        assert json.loads((tmp_path / f".test_durations-{version}").read_text()) == {
            "t.py::oldest_only": float(2 + index * 100),
            "t.py::repeated": float(12 + index * 100),
        }
    assert json.loads((tmp_path / ".test_durations").read_text()) == {
        "t.py::oldest_only": 52.0,
        "t.py::repeated": 62.0,
    }


def _reused_run(samples: Path) -> None:
    _shard(samples, "11", "3.12", 1, {"t.py::a@g": 3.0, "t.py::removed": 9.0})
    for shard in range(1, refresh_durations.SHARDS + 1):
        _shard(samples, "12", "3.12", shard, {})


@pytest.mark.feature("durations-kept-across-full-reuse")
def test_a_run_that_reused_every_test_takes_the_durations_of_the_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    samples = tmp_path / "samples"
    _reused_run(samples)
    monkeypatch.setattr(refresh_durations, "_ROOT", tmp_path)
    monkeypatch.setattr(refresh_durations, "collected_tests", lambda root: ["t.py::a"])
    refresh_durations.main(["--samples", str(samples), "--ci-run", "12", "--ci", "5"])
    for name in (".test_durations", ".test_durations-3.12"):
        assert json.loads((tmp_path / name).read_text()) == {"t.py::a": 3.0}


@pytest.mark.feature("durations-kept-across-full-reuse")
def test_a_run_that_reused_every_test_is_refused_for_a_test_measured_nowhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    samples = tmp_path / "samples"
    _reused_run(samples)
    assert _refresh(monkeypatch, samples, ["t.py::a", "t.py::nowhere"]) == 1
    assert capsys.readouterr().out == "::error::refresh durations: 1 of 2 tests have no stored duration\n"


def test_a_refresh_leaves_out_names_shaped_like_a_credential_measured_or_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    samples = tmp_path / "samples"
    measured = {f"t.py::test_{index}": float(index + 1) for index in range(20)}
    planted = "t.py::t[https://user:fixture-" + "password@github.com/o/r.git]"
    unmeasured = "t.py::t[" + "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8]"
    _shard(samples, "12", "3.12", 1, {**measured, planted: 1.0})
    monkeypatch.setattr(refresh_durations, "_ROOT", tmp_path)
    monkeypatch.setattr(refresh_durations, "collected_tests", lambda root: [*measured, planted, unmeasured])
    refresh_durations.main(["--samples", str(samples), "--ci-run", "12", "--ci", "5"])
    for name in (".test_durations", ".test_durations-3.12"):
        assert json.loads((tmp_path / name).read_text()) == measured


def test_a_refresh_leaves_out_every_token_shape_the_docs_check_makes_up() -> None:
    (rows,) = (mark for mark in vars(docs_shapes)["pytestmark"] if mark.name == "parametrize")
    names = {f"tests/test_docs_sanity.py::test_each[{rule}-{sample}]": rule for rule, sample in rows.args[1]}
    assert {"google-api-key", "jwt", "private-key"} < set(names.values())
    kept = refresh_durations.without_credential_names({**dict.fromkeys(names, 1.0), "t.py::plain": 2.0})
    assert ([names[name] for name in kept if name in names], kept.get("t.py::plain")) == ([], 2.0)


def _refresh(monkeypatch, samples, collected):
    monkeypatch.setattr(duration_coverage, "collected_tests", lambda root: collected)
    monkeypatch.setattr(sys, "argv", ["refresh_durations", "--samples", str(samples), "--ci-run", "12", "--ci", "5"])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_module("tests.refresh_durations", run_name="__main__")
    return stopped.value.code


def test_a_refresh_missing_one_shard_names_it_in_one_error_line(tmp_path, monkeypatch, capsys):
    samples = tmp_path / "samples"
    for version in refresh_durations.VERSIONS:
        _shard(samples, "11", version, 2, {"t.py::old@g": 1.0})
        for shard in range(1, refresh_durations.SHARDS + 1):
            if shard != 2:
                _shard(samples, "12", version, shard, {"t.py::a@g": 1.0})

    assert _refresh(monkeypatch, samples, ["t.py::a", "t.py::b"]) == 1
    assert capsys.readouterr().out == (
        "::error::refresh durations: 1 of 2 tests have no stored duration;"
        " run 12 kept no samples from durations-3.12-2\n"
    )


def test_a_run_that_lost_every_shard_names_them_all(tmp_path, monkeypatch, capsys):
    samples = tmp_path / "samples"
    samples.mkdir()

    assert _refresh(monkeypatch, samples, ["t.py::a"]) == 1
    lost = ", ".join(f"durations-3.12-{shard}" for shard in range(1, refresh_durations.SHARDS + 1))
    assert capsys.readouterr().out == (
        f"::error::refresh durations: run 12 kept no durations for Python 3.12; run 12 kept no samples from {lost}\n"
    )


def test_a_malformed_sample_file_is_named(tmp_path, monkeypatch, capsys):
    samples = tmp_path / "samples"
    _shard(samples, "12", "3.12", 1, "{not json")
    _shard(samples, "12", "3.12", 2, {"t.py::a@g": 1.0})

    assert _refresh(monkeypatch, samples, ["t.py::a"]) == 1
    line = capsys.readouterr().out
    assert line.startswith(
        f"::error::refresh durations: malformed sample file {samples}/12/durations-3.12-1/durations.json: "
    )
    assert line.count("\n") == 1


@pytest.mark.parametrize(
    ("error", "line"),
    [
        (RuntimeError(), "RuntimeError"),
        (RuntimeError("collection\nfailed"), "collection failed"),
        (SystemExit("run 3 kept no durations"), "run 3 kept no durations"),
    ],
)
def test_every_failure_prints_one_named_line(monkeypatch, capsys, error, line):
    def fail(argv):
        raise error

    monkeypatch.setattr(refresh_durations, "main", fail)
    with pytest.raises(SystemExit) as stopped:
        refresh_durations.cli(["--ci-run", "3"])
    assert stopped.value.code == 1
    assert capsys.readouterr().out == f"::error::refresh durations: {line}\n"


def test_a_success_returns_and_a_usage_exit_keeps_its_code_with_a_named_line(monkeypatch, capsys):
    monkeypatch.setattr(refresh_durations, "main", lambda argv: None)
    assert refresh_durations.cli(["--ci-run", "3"]) is None
    assert capsys.readouterr().out == ""
    with pytest.raises(SystemExit) as stopped:
        refresh_durations.cli(["--unknown"])
    assert stopped.value.code == 2
    assert capsys.readouterr().out == "::error::refresh durations: invalid arguments --unknown\n"
