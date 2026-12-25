"""A lab test batch passes only when its run shows that every collected test ended or that its files hold none."""

from pathlib import Path

import pytest

from scripts.ci_lab import run_tests
from tests.ci_lab.test_run_tests import VENV, _lab, _manifest, _tree, bubblewrap

__all__ = ["bubblewrap"]

MODULE = "tests/test_plant.py"
TEST = f"{MODULE}::test_one"
PASSES = "def test_one():\n    pass\n"
KILLS_ITS_WORKER = f"import os\n\nos._exit(1)\n\n\n{PASSES}"
KILLS_ITS_WORKER_ONCE = f"""import os
from pathlib import Path

mark = Path(os.environ["BREAK_MARK"])
if len(mark.read_text()) < 5:
    with mark.open("a") as seen:
        seen.write("x")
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
    lab = _lab(tmp_path, _manifest({}), {"BREAK_MARK": str(mark)})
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


@pytest.mark.feature("lab-broken-batch-is-red")
def test_a_batch_that_breaks_once_and_then_passes_is_a_flake(tmp_path: Path) -> None:
    verdict = _run(tmp_path, {MODULE: KILLS_ITS_WORKER_ONCE}, (MODULE,))

    assert (verdict.outcome, verdict.flaky, verdict.attempts) == ("passed", True, 2), verdict.log.read_text()
    assert set(verdict.durations) == {TEST}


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
