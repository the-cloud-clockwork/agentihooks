"""A lab test batch passes only when its run shows that every collected test ended or that its files hold none."""

import json
from pathlib import Path

import pytest

from scripts.ci_lab import batch_record, checks, run_tests
from scripts.feature_checks import lab_broken_batch
from scripts.swarm import fresh_proof
from tests.ci_lab.test_run_tests import VENV, _lab, _manifest, _tree, bubblewrap

__all__ = ["bubblewrap"]

ROOT = Path(__file__).resolve().parents[2]
MODULE = "tests/test_plant.py"
TEST = f"{MODULE}::test_one"
PASSES = "def test_one():\n    pass\n"
KILLS_ITS_WORKER = f"import os\n\nos._exit(1)\n\n\n{PASSES}"
KILLS_ITS_WORKER_ONCE = f"""import os
from pathlib import Path

mark = Path(os.environ["BREAK_MARK"])
if not mark.read_text():
    mark.write_text("x")
    os._exit(1)


{PASSES}"""
BREAKS_AFTER_ITS_TEST = """class Broken:
    def pytest_runtest_logreport(self, report):
        raise RuntimeError("the worker broke")


def test_one(request):
    request.config.pluginmanager.register(Broken())
"""
GROUPED = """import pytest


@pytest.mark.xdist_group("shared")
@pytest.mark.parametrize("number", range(4))
def test_grouped(number):
    pass


def test_skipped():
    pytest.skip("not here")


def test_plain():
    pass
"""


def _run(tmp_path: Path, files: dict[str, str], batch: tuple[str, ...], slots: int = 1) -> run_tests.Verdict:
    mark = tmp_path / "mark"
    mark.write_text("")
    lab = _lab(tmp_path, _manifest({}), {"BREAK_MARK": str(mark), "PYTEST_ADDOPTS": "--max-worker-restart=0"})
    return run_tests.run(batch, _tree(tmp_path / "tree", files), VENV, slots, lab)


@pytest.mark.feature("lab-broken-batch-is-red")
@pytest.mark.parametrize("batch", [(MODULE,), (TEST,)], ids=["module", "named"])
@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({MODULE: KILLS_ITS_WORKER}, "no worker finished collecting"),
        ({MODULE: BREAKS_AFTER_ITS_TEST}, f"1 collected tests never ended, first {TEST}"),
        ({MODULE: PASSES, "tests/conftest.py": "import sys\n\nsys.exit(0)\n"}, "no worker finished collecting"),
    ],
    ids=["killed-at-import", "broken-after-its-test", "exits-with-zero"],
)
def test_a_batch_that_breaks_before_its_tests_end_is_red_and_says_why(
    tmp_path: Path, files: dict[str, str], reason: str, batch: tuple[str, ...]
) -> None:
    verdict = _run(tmp_path, files, batch)

    log = verdict.log.read_text()
    assert (verdict.outcome, verdict.flaky, verdict.attempts) == ("failed", False, 2), log
    assert f"CI lab: the test run broke: {reason}" in log, log
    assert "replacing crashed worker" not in log, log


@pytest.mark.feature("lab-broken-batch-is-red")
def test_a_batch_that_breaks_once_and_then_passes_is_a_flake(tmp_path: Path) -> None:
    verdict = _run(tmp_path, {MODULE: KILLS_ITS_WORKER_ONCE}, (MODULE,))

    assert (verdict.outcome, verdict.flaky, verdict.attempts) == ("passed", True, 2), verdict.log.read_text()
    assert set(verdict.durations) == {TEST}
    [row] = verdict.flakes
    assert row["errors"] == ["the test run broke: no worker finished collecting"]


@pytest.mark.feature("lab-broken-batch-is-red")
def test_a_file_that_kills_its_worker_is_red_beside_a_healthy_file_on_two_workers(tmp_path: Path) -> None:
    healthy = "tests/test_healthy.py"

    verdict = _run(tmp_path, {healthy: PASSES, MODULE: KILLS_ITS_WORKER}, (healthy, MODULE), 2)

    assert (verdict.outcome, verdict.attempts) == ("failed", 2), verdict.log.read_text()


@pytest.mark.feature("lab-scheduler-test-units")
def test_a_failure_in_a_unit_of_several_files_names_its_test_at_the_end_of_the_log(tmp_path: Path) -> None:
    healthy = [f"tests/test_healthy_{number}.py" for number in range(5)]
    files = {**dict.fromkeys(healthy, PASSES), MODULE: "def test_red():\n    assert False\n"}
    batch = (*(f"{path}::test_one" for path in healthy), f"{MODULE}::test_red")

    verdict = _run(tmp_path, files, batch)

    log = verdict.log.read_text()
    assert (verdict.outcome, verdict.attempts) == ("failed", 2), log
    assert set(verdict.durations) == set(batch)
    assert f"FAILED {MODULE}::test_red" in log[-checks.LOG_TAIL :], log


@pytest.mark.feature("lab-broken-batch-is-red")
@pytest.mark.parametrize("slots", [1, 2])
@pytest.mark.parametrize(
    "source",
    ["def helper():\n    return 1\n", "import pytest\n\npytest.skip('not here', allow_module_level=True)\n", GROUPED],
    ids=["no-test", "skipped-whole", "grouped"],
)
def test_a_file_whose_collected_tests_all_ended_is_green_at_the_first_attempt(
    tmp_path: Path, source: str, slots: int
) -> None:
    verdict = _run(tmp_path, {MODULE: source}, (MODULE,), slots)

    assert (verdict.outcome, verdict.flaky, verdict.attempts) == ("passed", False, 1), verdict.log.read_text()


@pytest.mark.feature("lab-broken-batch-is-red")
def test_the_plant_for_the_deployed_lab_is_red_for_the_reason_it_names(tmp_path: Path) -> None:
    plant = json.loads((ROOT / "tests/ci_lab/plants/unit.broken-batch.json").read_text())
    [edit] = plant["edits"]

    verdict = _run(tmp_path, {edit["path"]: edit["after"]}, (edit["path"],))

    assert verdict.outcome == "failed"
    assert plant["reason"].partition(":")[0] in verdict.log.read_text()


@pytest.mark.feature("lab-broken-batch-is-red")
def test_the_registered_check_fails_once_the_record_of_a_run_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["lab-broken-batch-is-red"]
    assert check is lab_broken_batch.told_apart
    assert check()

    monkeypatch.setattr(run_tests, "_broken", lambda folder: "")

    assert not check()


@pytest.mark.feature("lab-broken-batch-is-red")
def test_the_record_names_each_collected_test_that_never_ended_in_order(tmp_path: Path) -> None:
    path = tmp_path / "record.json"
    plugin = batch_record.Record(path).plugin()
    plugin.pytest_sessionfinish()
    assert json.loads(path.read_text()) == {"collected": False, "unfinished": []}

    for ids in (["t::a", "t::b", "t::c"], ["t::a", "t::b", "t::c"]):
        plugin.pytest_xdist_node_collection_finished(ids)
    plugin.pytest_runtest_logfinish("t::b")
    plugin.pytest_sessionfinish()

    assert json.loads(path.read_text()) == {"collected": True, "unfinished": ["t::a", "t::c"]}
