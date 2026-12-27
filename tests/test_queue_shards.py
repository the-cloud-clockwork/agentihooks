import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from tests import refresh_durations

_ROOT = Path(__file__).resolve().parents[1]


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
        "${{ fromJSON(github.event_name == 'merge_group' && format('[{0}]', needs.split.outputs.queue_312) || '[]') }}"
    )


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
    assert floor == legs["exclude"]
    shard_check = workflow["jobs"]["shard-check"]["strategy"]["matrix"]["python-version"]
    assert shard_check == ["3.12"]


def test_queue_capacity_admission_precedes_the_unit_matrix() -> None:
    from pathlib import Path

    import yaml

    jobs = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github/workflows/test.yml").read_text())["jobs"]
    split = jobs["split"]
    assert split["strategy"]["matrix"]["python-version"] == ["3.12"]
    assert "queue-plan" not in jobs
    assert jobs["unit"]["needs"] == ["split", "select", "admission", "lab-authority", "queue-order"]
    assert "split" in jobs["gate-required"]["needs"]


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
    reused = tmp_path / "reused.json"
    reused.write_text(json.dumps({"tests": [reused_node], "files": ["tests/test_whole.py"]}))
    monkeypatch.setenv("CI_REUSED", str(reused))
    config = SimpleNamespace(getoption=lambda name: "1/12", stash=pytest.Stash(), rootpath=tmp_path)
    conftest._shard_files(config)
    assigned = config.stash[conftest.NODE_SHARDS]
    assert set(assigned) == set(remaining)


def test_the_collection_deselects_the_reused_tests_before_it_is_uploaded() -> None:
    jobs = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    count = [step.get("name") for step in jobs["collect"]["steps"]]
    assert count.index("Deselect the reused tests") < count.index("Upload the early collection")


@pytest.mark.feature("queue-shards-balance-wall-seconds")
@pytest.mark.parametrize("stale", ['{"tests/t.py::test_a": 9.0}', "{"], ids=["whole", "torn"])
def test_the_refresh_writes_only_wall_medians_when_old_samples_hold_cpu_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stale: str
) -> None:
    samples = tmp_path / "samples"
    for run, seconds in [("11", 1.0), ("12", 9.0), ("13", 2.0)]:
        folder = samples / run / "durations-3.12-1"
        folder.mkdir(parents=True)
        (folder / "durations.json").write_text(json.dumps({"tests/t.py::test_a@serial": seconds}))
        (folder / "cpu.json").write_text(stale)
    monkeypatch.setattr(refresh_durations, "_ROOT", tmp_path)
    monkeypatch.setattr(refresh_durations, "collected_tests", lambda root: ["tests/t.py::test_a"])

    refresh_durations.main(["--samples", str(samples), "--ci-run", "13", "--ci", "3"])

    written = {path.name: json.loads(path.read_text()) for path in tmp_path.glob(".test_durations*")}
    assert written == dict.fromkeys((".test_durations", ".test_durations-3.12"), {"tests/t.py::test_a": 2.0})


@pytest.mark.feature("queue-shards-balance-wall-seconds")
def test_every_module_the_queue_split_runs_imports_without_site_packages() -> None:
    root = _ROOT.parent if _ROOT.name == "mutants" else _ROOT
    steps = yaml.safe_load((root / ".github/workflows/test.yml").read_text())["jobs"]["split"]["steps"]
    modules = {module for step in steps for module in re.findall(r"\bpython3? -m ([\w.]+)", step.get("run", ""))}
    assert "tests.dev_durations" in modules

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


def _queue_shard_config(root: Path, shard: str) -> SimpleNamespace:
    def option(name: str) -> str:
        return shard

    return SimpleNamespace(getoption=option, stash=pytest.Stash(), rootpath=root)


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
