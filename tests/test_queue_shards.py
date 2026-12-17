import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scripts.shard_sizing import SLOWDOWN
from tests import refresh_durations
from tests.dev_durations import CPU_DURATIONS
from tests.queue_shards import STARTUP_SECONDS

_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _versioned_cpu_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI_CPU_REQUEST_MILLICORES", raising=False)


@pytest.fixture(autouse=True)
def _a_420_second_step(monkeypatch):
    from tests import queue_shards

    monkeypatch.setattr(queue_shards, "STEP_SECONDS", 420)
    monkeypatch.setattr(queue_shards, "SLOWDOWN", 1.15)
    monkeypatch.setattr(queue_shards, "MAX_SHARDS", 40)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)


def test_the_planner_step_timeout_is_the_unit_run_tests_step_timeout():
    steps = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]["unit"]["steps"]
    minutes = next(step for step in steps if step.get("name") == "Run tests")["timeout-minutes"]
    result = subprocess.run(
        [sys.executable, "-c", "from tests.queue_shards import STEP_SECONDS; print(STEP_SECONDS)"],
        cwd=_ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert int(result.stdout) == minutes * 60


def test_a_merge_group_over_the_target_asks_for_twenty_four_unit_shards_of_the_shared_queue_pool(
    tmp_path: Path,
) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_parallel.py").write_text("")
    script = (
        "import sys; from pathlib import Path; from tests.queue_shards import MAX_SHARDS, matrix;"
        " root = Path(sys.argv[1]);"
        " print(len(matrix(root, {'3.12': {f'tests/test_parallel.py::test_{i}': 6.0 for i in range(4000)}})) == MAX_SHARDS)"
    )
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)], cwd=_ROOT, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "True"


# Forty merge group runs of 27 October planned at forty shards from one durations snapshot: every even shard carried a
# 100.0s four worker share and the first shard a 174.2s serial group; each value is a run's slowest Run tests step.
_RECORDED_EVEN_SHARE = 100.0
_RECORDED_SERIAL_GROUP = 174.2
_RECORDED_SLOWEST_SHARDS = [
    211, 206, 181, 191, 194, 217, 218, 199, 164, 173, 168, 183, 182, 162, 183, 174, 177, 203, 222, 207,
    210, 196, 197, 225, 210, 244, 199, 204, 182, 175, 195, 199, 212, 196, 219, 371, 200, 209, 200, 254,
]  # fmt: skip


def test_the_planned_slowest_queue_shard_matches_the_recorded_real_slowest_shards():
    planned = STARTUP_SECONDS + max(SLOWDOWN * _RECORDED_EVEN_SHARE, _RECORDED_SERIAL_GROUP)
    ratios = sorted(planned / real for real in _RECORDED_SLOWEST_SHARDS)

    assert 0.95 <= ratios[len(ratios) // 2] <= 1.05
    # Runner speed varies between runs; percentiles drop the one 371s outlier, and planning slow is the safe side.
    assert 0.85 <= ratios[len(ratios) // 10] and ratios[len(ratios) * 9 // 10] <= 1.2


def test_queue_durations_keep_the_median_recent_measurement_and_expire_old_runs(tmp_path, monkeypatch):
    samples = tmp_path / "samples"
    for run, seconds in [("10", 99), ("11", 1), ("12", 9), ("13", 2)]:
        folder = samples / run / "durations-3.12-1"
        folder.mkdir(parents=True)
        (folder / "durations.json").write_text(json.dumps({"tests/t.py::test_a@serial": seconds}))
    monkeypatch.setattr(refresh_durations, "_ROOT", tmp_path)
    monkeypatch.setattr(refresh_durations, "collected_tests", lambda root: ["tests/t.py::test_a"])

    refresh_durations.main(["--samples", str(samples), "--ci-run", "13", "--ci", "3"])

    assert json.loads((tmp_path / ".test_durations-3.12").read_text()) == {"tests/t.py::test_a": 2}
    assert not list(tmp_path.glob(".test_durations-slowest*"))


def test_queue_sizing_reads_the_median_durations_only():
    jobs = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    step = next(
        step for step in jobs["split"]["steps"] if step.get("name") == "Size queue shards from median durations"
    )
    assert "slowest" not in step["run"]


def test_queue_sizing_splits_a_serial_group_until_it_has_half_timeout_margin(tmp_path):
    from tests.queue_shards import matrix

    path = tmp_path / "tests/test_serial.py"
    path.parent.mkdir()
    path.write_text("import pytest\npytestmark = pytest.mark.xdist_group('serial')\n")
    measured = {f"tests/test_serial.py::test_{i}": 40.0 for i in range(48)}
    plan = matrix(tmp_path, {"3.12": measured})

    legs = [leg for leg in plan if leg["python-version"] == "3.12"]
    assert len(legs) == 12
    assert [leg["shard"] for leg in legs] == list(range(1, 13))
    assert {leg["total"] for leg in legs} == {12}


@pytest.mark.parametrize(("step", "tests", "shards", "target"), [(720, 1920, 21, 195), (300, 1200, 18, 150)])
def test_queue_sizing_targets_195_seconds_or_half_a_shorter_step_timeout(
    tmp_path, monkeypatch, step, tests, shards, target
):
    from tests import queue_shards

    monkeypatch.setattr(queue_shards, "STEP_SECONDS", step)
    path = tmp_path / "tests/test_parallel.py"
    path.parent.mkdir()
    path.write_text("")
    measured = {f"tests/test_parallel.py::test_{i}": 6.0 for i in range(tests)}

    plan = queue_shards.matrix(tmp_path, {"3.12": measured})

    assert len(plan) == shards
    assert max(leg["predicted_seconds"] for leg in plan) < target


def test_queue_sizing_keeps_independent_worker_groups_parallel(tmp_path):
    from tests.queue_shards import matrix

    for group in range(4):
        path = tmp_path / f"tests/test_group_{group}.py"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"import pytest\npytestmark = pytest.mark.xdist_group('group_{group}')\n")
    measured = {f"tests/test_group_{group}.py::test_{i}": 30.0 for group in range(4) for i in range(12)}

    assert len(matrix(tmp_path, {"3.12": measured})) == 12


@pytest.mark.feature("queue-plan-fits-requested-cpu")
def test_a_single_test_that_cannot_fit_reports_the_queue_budget(tmp_path: Path) -> None:
    from tests.queue_shards import matrix

    path = tmp_path / "tests/test_slow.py"
    path.parent.mkdir()
    path.write_text("")
    with pytest.raises(SystemExit, match="350s safe budget"):
        matrix(tmp_path, {"3.12": {"tests/test_slow.py::test_slow": 400.0}})


def test_the_unit_command_uses_the_computed_queue_partition(tmp_path: Path) -> None:
    import os
    import subprocess
    from pathlib import Path

    import yaml

    workflow = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github/workflows/test.yml").read_text())
    step = next(step for step in workflow["jobs"]["unit"]["steps"] if step.get("name") == "Run tests")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "__init__.py").touch()
    (scripts / "ci_cpu_quota.py").write_text("print(4)\n")
    (tmp_path / "pytest.py").write_text(
        "import json\nfrom pathlib import Path\ndef main(args):\n    Path('args.json').write_text(json.dumps(args))\n    return 0\n"
    )
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=tmp_path,
        env={
            **os.environ,
            "SHARD": "7/12",
            "QUEUE_SHARDS": "48",
            "PYTEST_ADDOPTS": "",
            "GITHUB_EVENT_NAME": "pull_request",
        },
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    args = json.loads((tmp_path / "args.json").read_text())
    assert args[args.index("--shard") + 1] == "7/48"
    assert workflow["jobs"]["unit"]["strategy"]["matrix"]["include"] == (
        "${{ fromJSON(github.event_name == 'merge_group' && format('[{0}]', needs.split.outputs.queue_312)"
        ' || needs.split.outputs.source != \'\' && \'[{"python-version":"3.12","shard":"copy"}]\' || \'[]\') }}'
    )


def test_queue_plan_prices_new_cases_and_publishes_one_immutable_partition(tmp_path):
    import hashlib

    from tests.queue_shards import main

    root = tmp_path / "root"
    tests = root / "tests"
    tests.mkdir(parents=True)
    (tests / "test_old.py").write_text("")
    (tests / "test_new.py").write_text("")
    (root / ".test_durations").write_text(json.dumps({"tests/test_old.py::test_old": 40.0}))
    collection = root / "collected.json"
    collection.write_text(json.dumps(["tests/test_old.py::test_old", "tests/test_new.py::test_new"]))
    output = tmp_path / "output"

    main(["--root", str(root), "--collection", str(collection), "--version", "3.12", "--output", str(output)])

    measured = (root / ".test_durations").read_bytes()
    assert json.loads(measured) == {"tests/test_old.py::test_old": 40.0, "tests/test_new.py::test_new": 40.0}
    assert (root / "durations.sha256").read_text().strip() == hashlib.sha256(measured).hexdigest()
    key, value = output.read_text().strip().split("=", 1)
    assert key == "queue_312"
    plan = json.loads("[" + value + "]")
    assert len(plan) == 12
    assert {leg["python-version"] for leg in plan} == {"3.12"}


def test_queue_sizing_uses_the_smallest_count_with_timeout_margin(tmp_path):
    from tests.queue_shards import matrix

    path = tmp_path / "tests/test_serial.py"
    path.parent.mkdir()
    path.write_text("import pytest\npytestmark = pytest.mark.xdist_group('serial')\n")
    measured = {f"tests/test_serial.py::test_{i}": 90.0 for i in range(13)}

    assert len(matrix(tmp_path, {"3.12": measured})) == 13


def test_queue_sizing_skips_counts_whose_even_share_misses_the_target(tmp_path, monkeypatch):
    from tests import queue_shards

    path = tmp_path / "tests/test_even.py"
    path.parent.mkdir()
    path.write_text("")
    measured = {f"tests/test_even.py::test_{i}": 10.0 for i in range(1200)}
    monkeypatch.setattr(queue_shards, "TARGET_SECONDS", 240)
    sized = []
    predicted = queue_shards._predicted
    monkeypatch.setattr(
        queue_shards,
        "_predicted",
        lambda durations, count, *rest: sized.append(count) or predicted(durations, count, *rest),
    )

    plan = queue_shards.matrix(tmp_path, {"3.12": measured})

    assert sized == [20]
    assert len(plan) == 20


def test_queue_sizing_uses_idle_runners_to_finish_serial_work_within_four_minutes(tmp_path, monkeypatch):
    from tests import queue_shards

    monkeypatch.setattr(queue_shards, "STEP_SECONDS", 720)
    path = tmp_path / "tests/test_serial.py"
    path.parent.mkdir()
    path.write_text("import pytest\npytestmark = pytest.mark.xdist_group('serial')\n")
    measured = {f"tests/test_serial.py::test_{i}": 60.0 for i in range(48)}

    plan = queue_shards.matrix(tmp_path, {"3.12": measured})

    assert len(plan) == 24
    assert {leg["total"] for leg in plan} == {24}
    assert all(leg["predicted_seconds"] == pytest.approx(150.0, abs=0.001) for leg in plan)


@pytest.mark.parametrize(("seconds", "warned", "shards"), [(70.0, False, 24), (100.0, True, 40)])
def test_a_capped_plan_over_the_queue_target_warns_in_the_annotations_and_the_job_summary(
    tmp_path, monkeypatch, capsys, seconds, warned, shards
):
    from tests import queue_shards

    monkeypatch.setattr(queue_shards, "STEP_SECONDS", 720)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    path = tmp_path / "tests/test_serial.py"
    path.parent.mkdir()
    path.write_text("import pytest\npytestmark = pytest.mark.xdist_group('serial')\n")
    measured = {f"tests/test_serial.py::test_{i}": seconds for i in range(48)}

    plan = queue_shards.matrix(tmp_path, {"3.12": measured})

    assert {leg["total"] for leg in plan} == {shards}
    message = "Python 3.12: the shard cap of 40 predicts the slowest queue shard at 230.0s, over the 195s target"
    out = capsys.readouterr().out
    if warned:
        assert f"::warning title=Queue shard pool cannot reach the target::{message}\n" in out
        assert summary.read_text() == f"{message}\n"
    else:
        assert "::warning" not in out
        assert not summary.exists()


def test_unknown_cases_use_module_maxima_and_the_global_tail_for_new_modules(tmp_path):
    from tests.queue_shards import main

    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_old.py").write_text("")
    (tests / "test_new.py").write_text("")
    known = {f"tests/test_old.py::test_{i}": 0.2 for i in range(200)}
    known["tests/test_old.py::test_slow"] = 40.0
    (tmp_path / ".test_durations").write_text(json.dumps(known))
    collected = [*known, "tests/test_old.py::test_added", "tests/test_new.py::test_added"]
    collection = tmp_path / "collected.json"
    collection.write_text(json.dumps(collected))

    main(
        [
            "--root",
            str(tmp_path),
            "--collection",
            str(collection),
            "--version",
            "3.12",
            "--output",
            str(tmp_path / "out"),
        ]
    )

    measured = json.loads((tmp_path / ".test_durations").read_text())
    assert measured["tests/test_old.py::test_added"] == 40.0
    assert measured["tests/test_new.py::test_added"] == 0.2


def test_combined_queue_plan_refuses_more_jobs_than_the_runner_pool(capsys):
    import pytest

    from tests.queue_shards import main

    plan = [
        {"python-version": "3.12", "shard": shard, "total": 40, "predicted_seconds": 150.0} for shard in range(1, 41)
    ]
    main(["combine", "--plans", json.dumps(plan[:12])[1:-1], json.dumps(plan[12:])[1:-1]])
    assert "40 queue jobs fit one wave of 40 runners" in capsys.readouterr().out

    extra = {"python-version": "3.12", "shard": 41, "total": 41, "predicted_seconds": 150.0}
    with pytest.raises(SystemExit, match="41 queue jobs exceed the pool of 40"):
        main(["combine", "--plans", json.dumps(plan)[1:-1], json.dumps([extra])[1:-1]])


def _overflowing_plan(tmp_path, seconds, total=45, tests=60):
    root = tmp_path / "root"
    (root / "tests").mkdir(parents=True)
    (root / "tests/test_12.py").write_text("")
    folder = tmp_path / "queue-input" / "3.12"
    folder.mkdir(parents=True)
    durations = {f"tests/test_12.py::test_{i}": seconds for i in range(tests)}
    (folder / ".test_durations").write_text(json.dumps(durations))
    output = tmp_path / "queue-plan.txt"
    legs = [
        {"python-version": "3.12", "shard": s, "total": total, "predicted_seconds": 200.0} for s in range(1, total + 1)
    ]
    output.write_text(f"queue_312={json.dumps(legs)[1:-1]}\n")
    return root, output


def test_an_overflowing_queue_plan_is_capped_at_the_runner_pool(tmp_path, capsys):
    from tests.queue_shards import STEP_SECONDS, main

    root, output = _overflowing_plan(tmp_path, 1.0, total=45)

    main(["combine", "--from-output", str(output), "--root", str(root), "--inputs", str(tmp_path / "queue-input")])

    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert set(outputs) == {"queue_312"}
    plan = json.loads("[" + outputs["queue_312"] + "]")
    assert [leg["shard"] for leg in plan] == list(range(1, 41))
    assert {leg["total"] for leg in plan} == {40}
    assert all(leg["predicted_seconds"] < STEP_SECONDS for leg in plan)
    out = capsys.readouterr().out
    assert "45 queue jobs exceed the pool of 40; capped at 40 shards" in out
    assert "40 queue jobs fit one wave of 40 runners" in out


def test_a_fifty_job_queue_plan_is_capped_to_the_forty_shard_queue_pool(tmp_path, capsys):
    from tests.queue_shards import main

    root, output = _overflowing_plan(tmp_path, 1.0, total=50)

    main(["combine", "--from-output", str(output), "--root", str(root), "--inputs", str(tmp_path / "queue-input")])

    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
    totals = {leg["total"] for leg in json.loads("[" + outputs["queue_312"] + "]")}
    assert totals == {40}
    assert "50 queue jobs exceed the pool of 40; capped at 40 shards" in capsys.readouterr().out


@pytest.mark.feature("queue-plan-fits-requested-cpu")
def test_a_capped_queue_plan_over_the_step_timeout_is_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.queue_shards import main

    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    root, output = _overflowing_plan(tmp_path, 400.0)
    original = output.read_text()
    with pytest.raises(SystemExit, match="350s safe budget"):
        main(["combine", "--from-output", str(output), "--root", str(root), "--inputs", str(tmp_path / "queue-input")])
    assert output.read_text() == original
    assert "fit one wave" not in capsys.readouterr().out
    assert not summary.exists()


@pytest.mark.feature("queue-plan-fits-requested-cpu")
def test_a_capped_plan_at_the_step_timeout_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests import queue_shards

    monkeypatch.setattr(queue_shards, "STEP_SECONDS", 450)
    root, output = _overflowing_plan(tmp_path, 420.0)
    with pytest.raises(SystemExit, match="375s safe budget"):
        queue_shards.main(
            ["combine", "--from-output", str(output), "--root", str(root), "--inputs", str(tmp_path / "queue-input")]
        )


@pytest.mark.parametrize("seconds", [210.0, 349.9, 350.0, 368.8, 420.0, 500.0])
@pytest.mark.feature("queue-plan-fits-requested-cpu")
def test_a_ceiling_sized_queue_plan_must_stay_inside_the_safe_budget(tmp_path: Path, seconds: float) -> None:
    from tests.queue_shards import MAX_SHARDS, main

    plan = [
        {"python-version": "3.12", "shard": shard, "total": MAX_SHARDS, "predicted_seconds": seconds}
        for shard in range(1, MAX_SHARDS + 1)
    ]
    output = tmp_path / "queue-plan.txt"
    contents = f"queue_312={json.dumps(plan)[1:-1]}\n"
    output.write_text(contents)
    if seconds >= 350:
        with pytest.raises(SystemExit, match="350s safe budget"):
            main(["combine", "--from-output", str(output)])
    else:
        main(["combine", "--from-output", str(output)])
    assert output.read_text() == contents


@pytest.mark.parametrize("seconds", [210.0, 349.9, 350.0, 500.0])
@pytest.mark.feature("queue-plan-fits-requested-cpu")
def test_an_uncapped_plan_must_stay_inside_the_safe_budget(seconds: float) -> None:
    from tests.queue_shards import main

    plan = [{"python-version": "3.12", "shard": 1, "total": 1, "predicted_seconds": seconds}]
    if seconds >= 350:
        with pytest.raises(SystemExit, match="350s safe budget"):
            main(["combine", "--plans", json.dumps(plan)[1:-1]])
    else:
        main(["combine", "--plans", json.dumps(plan)[1:-1]])


def test_merge_group_runs_unit_shards_on_python_312_only() -> None:
    from pathlib import Path

    import yaml

    workflow = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github/workflows/test.yml").read_text())
    legs = workflow["jobs"]["unit"]["strategy"]["matrix"]
    assert legs["python-version"] == ["3.12"]
    queue_only = "${{ github.event_name == 'merge_group' && '3.12' || '' }}"
    floor = [entry for entry in legs["exclude"] if "shard" in entry]
    assert {entry["python-version"] for entry in floor} == {queue_only}
    assert [entry["shard"] for entry in floor] == legs["shard"][12:]
    assert [entry for entry in legs["exclude"] if "shard" not in entry] == [
        {"python-version": "${{ needs.split.outputs.source != '' && '3.12' || '' }}"}
    ]
    shard_check = workflow["jobs"]["shard-check"]["strategy"]["matrix"]["python-version"]
    assert shard_check == ["3.12"]


def test_queue_prediction_pins_the_first_shard_files_and_ignores_removed_files(tmp_path):
    from tests.queue_shards import matrix

    (tmp_path / "tests/routing").mkdir(parents=True)
    (tmp_path / "tests/routing/test_codex_api.py").write_text("")
    (tmp_path / "tests/test_a.py").write_text("")
    durations = {
        **{f"tests/routing/test_codex_api.py::test_pinned_{i}": 100.0 for i in range(8)},
        "tests/test_gone.py::test_removed": 1000.0,
        **{f"tests/test_a.py::test_{i}": 1.0 for i in range(9)},
    }

    plan = matrix(tmp_path, {"3.12": durations}, {"3.12": 2})

    assert {leg["predicted_seconds"] for leg in plan} == {261.4375}


def test_queue_capacity_admission_precedes_the_unit_matrix() -> None:
    from pathlib import Path

    import yaml

    jobs = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github/workflows/test.yml").read_text())["jobs"]
    split = jobs["split"]
    assert split["strategy"]["matrix"]["python-version"] == ["3.12"]
    step = next(step for step in split["steps"] if step.get("name") == "Size queue shards from median durations")
    assert step["run"].index("combine --from-output") < step["run"].index('cat queue-plan.txt >> "$GITHUB_OUTPUT"')
    assert "queue-plan" not in jobs
    assert jobs["unit"]["needs"] == ["split", "select", "reuse", "admission", "lab-authority", "queue-order"]
    assert "split" in jobs["gate-required"]["needs"]


def test_queue_sizing_writes_the_queue_input_durations_and_hash_for_the_single_version(tmp_path: Path) -> None:
    import hashlib
    import os
    import subprocess
    import sys
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[1]
    jobs = yaml.safe_load((root / ".github/workflows/test.yml").read_text())["jobs"]
    step = next(
        step for step in jobs["split"]["steps"] if step.get("name") == "Size queue shards from median durations"
    )
    case = {"tests/test_one.py::test_one": 1.0}
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_one.py").write_text("")
    restored = tmp_path / "home/dev-durations"
    restored.mkdir(parents=True)
    (restored / ".test_durations").write_text(json.dumps(case))
    (restored / ".test_durations-3.12").write_text(json.dumps(case))
    (tmp_path / ".test_durations").write_text(json.dumps(case))
    (tmp_path / "collected.json").write_text(json.dumps(list(case)))
    binaries = tmp_path / "bin"
    binaries.mkdir()
    python = binaries / "python"
    python.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'if [[ "${1:-}" == -m && "${2:-}" == tests.dev_durations ]]; then\n'
        '  exec "$REAL_PYTHON" -c \'import sys; from pathlib import Path; from tests import dev_durations as d; d._ROOT = Path.cwd(); d.main(sys.argv[1:])\' "${@:3}"\n'
        "fi\n"
        'exec "$REAL_PYTHON" "$@"\n'
    )
    python.chmod(0o755)
    gh = binaries / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'if [[ "${1:-}" == api ]]; then\n'
        "  echo 1\n"
        "else\n"
        '  mkdir -p "${@: -1}"\n'
        '  cp "$HOME/dev-durations/.test_durations" "${@: -1}/.test_durations"\n'
        "fi\n"
    )
    gh.chmod(0o755)
    output = tmp_path / "output"
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=tmp_path,
        env={
            **os.environ,
            "HOME": str(tmp_path / "home"),
            "PATH": f"{binaries}:{os.environ['PATH']}",
            "PYTHONPATH": str(root),
            "REAL_PYTHON": sys.executable,
            "PYTHON_VERSION": "3.12",
            "GITHUB_OUTPUT": str(output),
            "GITHUB_REPOSITORY": "owner/repo",
            "RUNNER_TEMP": str(tmp_path),
        },
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    plans = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert set(plans) == {"queue_312"}
    assert json.loads("[" + plans["queue_312"] + "]")
    snapshot = tmp_path / "queue-input/3.12"
    data = (snapshot / ".test_durations").read_bytes()
    assert json.loads(data) == case
    assert (snapshot / "durations.sha256").read_text().strip() == hashlib.sha256(data).hexdigest()
    assert json.loads((tmp_path / ".test_durations").read_text()) == case


def test_the_reused_tests_step_deselects_against_the_single_collection(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[1]
    steps = yaml.safe_load((root / ".github/workflows/test.yml").read_text())["jobs"]["collect"]["steps"]
    runner = tmp_path / "runner"
    (runner / "planner/scripts").mkdir(parents=True)
    (runner / "planner/scripts/__init__.py").write_text("")
    (runner / "planner/scripts/dep_manifest.py").write_text((root / "scripts/dep_manifest.py").read_text())
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    common = "tests/test_common.py::test_common"
    first = "tests/test_312.py::test_one"
    (workspace / "reused-tests.json").write_text(json.dumps({"tests": [common, first]}))
    (runner / "collected.json").write_text(json.dumps([common, first]))
    step = next(step for step in steps if step.get("name") == "Deselect the reused tests")
    assert "QUEUE_BOTH_VERSIONS" not in step.get("env", {})
    env = {
        **os.environ,
        "RUNNER_TEMP": str(runner),
        "GITHUB_WORKSPACE": str(workspace),
        "PYTHON_PATH": sys.executable,
        "PYTHONPATH": str(root),
        "DEV_PLAN": str(workspace / "reused-tests.json"),
    }
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads((runner / "reused.json").read_text())["tests"] == sorted([common, first])
    uploads = {step.get("with", {}).get("name"): step for step in steps if "upload" in step.get("uses", "")}
    assert uploads["reused-tests-${{ matrix.python-version }}"]["with"]["path"] == "reused-tests.json"
    assert uploads["reused-${{ matrix.python-version }}"]["with"]["path"] == "${{ runner.temp }}/reused.json"
    early = uploads["early-collected-${{ matrix.python-version }}"]["with"]["path"].splitlines()
    assert "${{ runner.temp }}/reused.json" in early
    assert "${{ runner.temp }}/plan-outputs.txt" in early
    for name in ("reused-tests-${{ matrix.python-version }}", "reused-${{ matrix.python-version }}"):
        assert "steps.plan.outputs.reused" in uploads[name]["if"]
        assert "merge_group" not in uploads[name]["if"]


def test_queue_plan_excludes_reused_work_before_matching_the_unit_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import pytest

    from tests import conftest
    from tests.queue_shards import main, matrix

    tests = tmp_path / "tests"
    tests.mkdir()
    for name in ("partial", "whole", "fresh"):
        (tests / f"test_{name}.py").write_text("")
    reused_node = "tests/test_partial.py::test_reused"
    grouped_node = reused_node + "@worker"
    whole = "tests/test_whole.py::test_old"
    remaining = {"tests/test_partial.py::test_run": 8.0, "tests/test_fresh.py::test_new": 4.0}
    measured = {**remaining, grouped_node: 9000.0, whole: 9000.0}
    snapshot = tmp_path / ".test_durations"
    snapshot.write_text(json.dumps(measured))
    collection = tmp_path / "collected.json"
    collection.write_text(json.dumps(list(measured)))
    reused = tmp_path / "reused.json"
    reused.write_text(json.dumps({"tests": [reused_node], "files": ["tests/test_whole.py"]}))
    output = tmp_path / "output"
    monkeypatch.setenv("CI_CPU_REQUEST_MILLICORES", "1850")

    main(
        [
            "--root",
            str(tmp_path),
            "--collection",
            str(collection),
            "--version",
            "3.12",
            "--output",
            str(output),
            "--reused",
            str(reused),
        ]
    )

    plan = json.loads("[" + output.read_text().strip().split("=", 1)[1] + "]")
    assert len(plan) == 12
    assert json.loads(snapshot.read_text()) == remaining
    snapshot.write_text(json.dumps(measured))
    monkeypatch.setenv("CI_REUSED", str(reused))
    config = SimpleNamespace(getoption=lambda name: "1/12", stash=pytest.Stash(), rootpath=tmp_path)
    conftest._shard_files(config)
    assigned = config.stash[conftest.NODE_SHARDS]
    assert set(assigned) == set(remaining)
    assert plan == matrix(tmp_path, {"3.12": {node: measured[node] for node in assigned}}, cpu_request=1.85)


def test_queue_sizing_consumes_reuse_after_deselection():
    from pathlib import Path

    import yaml

    steps = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github/workflows/test.yml").read_text())["jobs"][
        "split"
    ]["steps"]
    names = [step.get("name") for step in steps]
    assert names.index("Download the early collection") < names.index("Size queue shards from median durations")
    assert names.index("Adopt the test plan") < names.index("Size queue shards from median durations")
    count = [
        step.get("name")
        for step in yaml.safe_load((Path(__file__).resolve().parents[1] / ".github/workflows/test.yml").read_text())[
            "jobs"
        ]["collect"]["steps"]
    ]
    assert count.index("Deselect the reused tests") < count.index("Upload the early collection")
    sizing = next(step for step in steps if step.get("name") == "Size queue shards from median durations")
    assert "--reused" in sizing["run"]


@pytest.mark.feature("queue-shards-balance-cpu-seconds")
def test_the_refresh_keeps_the_median_cpu_seconds_of_the_kept_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    samples = tmp_path / "samples"
    for run, seconds in [("10", 99.0), ("11", 1.0), ("12", 9.0), ("13", 2.0)]:
        folder = samples / run / "durations-3.12-1"
        folder.mkdir(parents=True)
        (folder / "durations.json").write_text(json.dumps({"tests/t.py::test_a@serial": 1.0}))
        spent = {"tests/t.py::test_a@serial": seconds, "tests/gone.py::test_b": 5.0}
        (folder / "cpu.json").write_text(json.dumps(spent))
    monkeypatch.setattr(refresh_durations, "_ROOT", tmp_path)
    monkeypatch.setattr(refresh_durations, "collected_tests", lambda root: ["tests/t.py::test_a"])

    refresh_durations.main(["--samples", str(samples), "--ci-run", "13", "--ci", "3"])

    assert json.loads((tmp_path / CPU_DURATIONS).read_text()) == {"tests/t.py::test_a": 2.0}


@pytest.mark.feature("queue-shards-balance-cpu-seconds")
def test_the_refresh_writes_no_cpu_seconds_when_no_kept_run_measured_any(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "samples" / "13" / "durations-3.12-1"
    folder.mkdir(parents=True)
    (folder / "durations.json").write_text(json.dumps({"tests/t.py::test_a": 1.0}))
    monkeypatch.setattr(refresh_durations, "_ROOT", tmp_path)
    monkeypatch.setattr(refresh_durations, "collected_tests", lambda root: ["tests/t.py::test_a"])

    refresh_durations.main(["--samples", str(tmp_path / "samples"), "--ci-run", "13", "--ci", "3"])

    assert (tmp_path / ".test_durations").exists()
    assert not (tmp_path / CPU_DURATIONS).exists()


@pytest.mark.feature("queue-shards-balance-cpu-seconds")
def test_every_module_the_queue_split_runs_imports_without_site_packages() -> None:
    root = _ROOT.parent if _ROOT.name == "mutants" else _ROOT
    steps = yaml.safe_load((root / ".github/workflows/test.yml").read_text())["jobs"]["split"]["steps"]
    modules = {module for step in steps for module in re.findall(r"\bpython3? -m ([\w.]+)", step.get("run", ""))}
    assert {"tests.dev_durations", "tests.queue_shards"} <= modules

    failures: dict[str, str] = {}
    for module in sorted(modules):
        result = subprocess.run(
            [sys.executable, "-S", "-c", f"import {module}"], cwd=root, capture_output=True, text=True
        )
        if result.returncode:
            failures[module] = result.stderr
    assert failures == {}


def _grouped_queue_repo(root: Path) -> dict[str, float]:
    tests = root / "tests"
    tests.mkdir()
    (tests / "test_group.py").write_text('import pytest\npytestmark = pytest.mark.xdist_group("g")\n')
    for name in ("a", "b", "c", "d"):
        (tests / f"test_{name}.py").write_text("")
    durations = {
        "tests/test_group.py::t": 40.0,
        "tests/test_a.py::t": 50.0,
        "tests/test_b.py::t": 50.0,
        "tests/test_c.py::t": 40.0,
        "tests/test_d.py::t": 30.0,
    }
    (root / ".test_durations").write_text(json.dumps(durations))
    return durations


def _priced_partitions(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, list[list[str]]]]:
    from tests import queue_shards

    priced: list[tuple[int, list[list[str]]]] = []
    assign = queue_shards.assign_nodes

    def recorded(
        durations: dict[str, float],
        shards: int,
        grouped: set[str] | dict[str, str],
        workers: int,
        sizes: dict[str, int] | None = None,
    ) -> list[list[str]]:
        parts = assign(durations, shards, grouped, workers, sizes=sizes)
        priced.append((workers, parts))
        return parts

    monkeypatch.setattr(queue_shards, "assign_nodes", recorded)
    return priced


def _queue_shard_config(root: Path, shard: str) -> SimpleNamespace:
    def option(name: str) -> str:
        return shard

    return SimpleNamespace(getoption=option, stash=pytest.Stash(), rootpath=root)


@pytest.mark.feature("queue-shards-balance-wall-seconds")
@pytest.mark.parametrize(("cpu_request", "workers"), [(1.85, 2), (2.5, 3), (2.0, 2), (None, 4)])
def test_the_queue_planner_splits_with_the_workers_a_queue_shard_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cpu_request: float | None, workers: int
) -> None:
    from tests.queue_shards import matrix

    durations = _grouped_queue_repo(tmp_path)
    priced = _priced_partitions(monkeypatch)

    matrix(tmp_path, {"3.12": durations}, cpu_request=cpu_request)

    assert priced
    assert {used for used, _ in priced} == {workers}


@pytest.fixture
def _production_queue_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests import queue_shards

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from tests.queue_shards import STEP_SECONDS, MAX_SHARDS; print(STEP_SECONDS, MAX_SHARDS)",
        ],
        cwd=_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    step_seconds, max_shards = map(int, result.stdout.split())
    monkeypatch.setattr(queue_shards, "STEP_SECONDS", step_seconds)
    monkeypatch.setattr(queue_shards, "MAX_SHARDS", max_shards)


@pytest.mark.usefixtures("_production_queue_limits")
@pytest.mark.feature("queue-shards-test-step-margin")
@pytest.mark.parametrize("total_seconds", [15245.9, 15952.0, 18077.4])
def test_recorded_queue_workloads_fit_the_existing_runner_pool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, total_seconds: float
) -> None:
    from tests.queue_shards import STEP_SECONDS, matrix

    path = tmp_path / "tests/test_recorded.py"
    path.parent.mkdir()
    path.write_text("")
    measured = {f"tests/test_recorded.py::test_{index}": total_seconds / 4000 for index in range(4000)}
    priced = _priced_partitions(monkeypatch)

    planned = matrix(tmp_path, {"3.12": measured}, {"3.12": 24}, cpu_request=1.85)

    assert STEP_SECONDS == 720
    assert len(planned) == 24
    assert planned[0]["predicted_seconds"] < 600
    assert {workers for workers, _ in priced} == {2}


@pytest.mark.usefixtures("_production_queue_limits")
@pytest.mark.feature("queue-shards-test-step-margin")
@pytest.mark.parametrize(
    ("total_seconds", "expected_shards"), [(15245.9, 25), (15952.0, 27), (18077.4, 28), (100.0, 12)]
)
def test_recorded_queue_workloads_add_capacity_for_runner_variation(
    tmp_path: Path, total_seconds: float, expected_shards: int
) -> None:
    from tests.queue_shards import MAX_SHARDS, matrix

    expected_shards = min(MAX_SHARDS, expected_shards)
    path = tmp_path / "tests/test_recorded.py"
    path.parent.mkdir()
    path.write_text("")
    measured = {f"tests/test_recorded.py::test_{index}": total_seconds / 4000 for index in range(4000)}

    planned = matrix(tmp_path, {"3.12": measured}, cpu_request=1.85)

    assert len(planned) == expected_shards
    assert {entry["total"] for entry in planned} == {expected_shards}


@pytest.mark.usefixtures("_production_queue_limits")
@pytest.mark.feature("queue-shard-ceiling-budget")
def test_queue_sizing_adds_a_shard_when_twenty_four_exceed_the_safe_budget(tmp_path: Path) -> None:
    from tests.queue_shards import STEP_SECONDS, matrix

    path = tmp_path / "tests/test_recorded.py"
    path.parent.mkdir()
    path.write_text("")
    measured = {f"tests/test_recorded.py::test_{index}": 26000 / 4000 for index in range(4000)}

    with pytest.raises(SystemExit, match="600s safe budget"):
        matrix(tmp_path, {"3.12": measured}, {"3.12": 24}, cpu_request=1.85)

    planned = matrix(tmp_path, {"3.12": measured}, cpu_request=1.85)

    assert len(planned) == 28
    assert {entry["total"] for entry in planned} == {28}
    assert 0 < planned[0]["predicted_seconds"] < STEP_SECONDS * 5 / 6 * 0.9


@pytest.mark.feature("queue-shards-balance-wall-seconds")
@pytest.mark.parametrize(
    ("queue_shards", "shards"),
    [
        (
            "2",
            {
                "tests/test_group.py::t": 0,
                "tests/test_b.py::t": 0,
                "tests/test_a.py::t": 1,
                "tests/test_c.py::t": 1,
                "tests/test_d.py::t": 1,
            },
        ),
        (
            None,
            {
                "tests/test_group.py::t": 0,
                "tests/test_d.py::t": 0,
                "tests/test_a.py::t": 1,
                "tests/test_b.py::t": 1,
                "tests/test_c.py::t": 1,
            },
        ),
    ],
)
def test_a_queue_shard_partitions_with_the_workers_its_cpu_request_gives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, queue_shards: str | None, shards: dict[str, int]
) -> None:
    import os

    from tests import conftest

    _grouped_queue_repo(tmp_path)
    monkeypatch.setenv("CI_CPU_REQUEST_MILLICORES", "1850")
    if queue_shards is None:
        monkeypatch.delenv("QUEUE_SHARDS", raising=False)
    else:
        monkeypatch.setenv("QUEUE_SHARDS", queue_shards)
    config = _queue_shard_config(tmp_path, "1/2")

    conftest._shard_files(config)

    assert config.stash[conftest.NODE_SHARDS] == shards
    assert "QUEUE_SHARDS" not in os.environ


@pytest.mark.feature("queue-shards-balance-wall-seconds")
def test_the_queue_planner_prices_the_partition_each_queue_shard_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests import conftest
    from tests.queue_shards import matrix

    durations = _grouped_queue_repo(tmp_path)
    priced = _priced_partitions(monkeypatch)
    monkeypatch.setenv("CI_CPU_REQUEST_MILLICORES", "1850")
    monkeypatch.setenv("QUEUE_SHARDS", "2")
    config = _queue_shard_config(tmp_path, "2/2")

    matrix(tmp_path, {"3.12": durations}, {"3.12": 2}, cpu_request=1.85)
    conftest._shard_files(config)

    assert len(priced) == 1
    assert config.stash[conftest.NODE_SHARDS] == {
        node: shard for shard, part in enumerate(priced[0][1]) for node in part
    }


@pytest.mark.feature("queue-shards-balance-wall-seconds")
def test_the_queue_planner_balances_the_stored_wall_seconds_when_cpu_seconds_were_restored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.queue_shards import main, matrix

    wall = {"tests/test_dense.py::t": 10.0, **{f"tests/test_light_{n}.py::t": 10.0 for n in (1, 2, 3)}}
    for node in wall:
        path = tmp_path / node.split("::", 1)[0]
        path.parent.mkdir(exist_ok=True)
        path.write_text("")
    snapshot = tmp_path / ".test_durations"
    snapshot.write_text(json.dumps(wall))
    (tmp_path / CPU_DURATIONS).write_text(json.dumps({**wall, "tests/test_dense.py::t": 30.0}))
    collection = tmp_path / "collected.json"
    collection.write_text(json.dumps(list(wall)))
    output = tmp_path / "plan"
    monkeypatch.setenv("CI_CPU_REQUEST_MILLICORES", "1850")

    main(["--root", str(tmp_path), "--collection", str(collection), "--version", "3.12", "--output", str(output)])

    assert json.loads(snapshot.read_text()) == wall
    assert "Balancing on stored wall seconds for 4 tests with 2 workers per queue shard" in capsys.readouterr().out
    assert json.loads("[" + output.read_text().strip().split("=", 1)[1] + "]") == matrix(
        tmp_path, {"3.12": wall}, cpu_request=1.85
    )
