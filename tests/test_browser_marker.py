import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SKIPS = "def test_page():\n    pytest.skip('no chromium: Executable does not exist')\n"
ABSENT = "def test_page():\n    pytest.importorskip('playwright.missing')\n"
OTHER = "def test_page():\n    pytest.skip('needs docker')\n"
HOLDS = "def test_page(tab):\n    pass\n"
PLAIN = "def test_page():\n    pass\n"
MARK = "@pytest.mark.browser\n"
FIXTURES = """import pytest
from playwright.sync_api import Browser


@pytest.fixture(scope="module")
def browser():
    return Browser()


@pytest.fixture
def tab(browser):
    return "tab"


"""


def _run(folder: Path, body: str, **sandbox: str) -> str:
    (folder / "playwright").mkdir()
    (folder / "playwright" / "__init__.py").write_text("")
    (folder / "playwright" / "sync_api.py").write_text("class Browser:\n    pass\n")
    (folder / "pytest.ini").write_text("[pytest]\nmarkers =\n    browser: needs Chromium\n")
    (folder / "test_sample.py").write_text(FIXTURES + body)
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join((str(folder), str(ROOT)))}
    for name in ("PYTEST_ADDOPTS", "CI_LAB_PORT_FIRST", "MUTANT_UNDER_TEST"):
        environment.pop(name, None)
    environment.update(sandbox)
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "tests.browser_marker"]
    done = subprocess.run([*command, "test_sample.py"], cwd=folder, env=environment, capture_output=True, text=True)
    return done.stdout


@pytest.mark.feature("lab-runs-browser-tests")
@pytest.mark.parametrize(
    "body",
    [SKIPS, ABSENT, HOLDS, f"{MARK}class TestRows:\n    def test_page(self):\n        pass\n"],
    ids=["no-chromium", "no-playwright", "browser-fixture", "class-mark"],
)
def test_a_chromium_test_without_its_own_browser_mark_fails(tmp_path: Path, body: str) -> None:
    printed = _run(tmp_path, body)
    assert "put @pytest.mark.browser on the test itself" in printed
    assert "passed" not in printed.splitlines()[-1]
    assert "skipped" not in printed.splitlines()[-1]


@pytest.mark.feature("lab-runs-browser-tests")
@pytest.mark.parametrize(
    ("body", "outcome"),
    [(MARK + SKIPS, "1 skipped"), (MARK + HOLDS, "1 passed"), (OTHER, "1 skipped"), (PLAIN, "1 passed")],
    ids=["marked-skip", "marked-fixture", "other-skip", "plain"],
)
def test_a_marked_chromium_test_and_a_plain_test_keep_their_outcome(tmp_path: Path, body: str, outcome: str) -> None:
    assert _run(tmp_path, body).splitlines()[-1].startswith(outcome)


@pytest.mark.feature("lab-runs-browser-tests")
@pytest.mark.parametrize(
    ("body", "outcome"),
    [(MARK + SKIPS, "1 failed"), (MARK + ABSENT, "1 failed"), (MARK + HOLDS, "1 passed"), (OTHER, "1 skipped")],
    ids=["no-chromium", "no-playwright", "marked-fixture", "other-skip"],
)
def test_a_marked_test_without_chromium_fails_in_a_lab_unit(tmp_path: Path, body: str, outcome: str) -> None:
    printed = _run(tmp_path, body, CI_LAB_PORT_FIRST="20000")
    assert printed.splitlines()[-1].startswith(outcome)
    assert ("This lab unit found no Chromium" in printed) == (outcome == "1 failed")


@pytest.mark.feature("lab-runs-browser-tests")
@pytest.mark.parametrize(
    ("switch", "outcome"), [("stats", "1 failed"), ("scripts.a.x_b__mutmut_1", "1 skipped")], ids=["stats", "mutant"]
)
def test_a_missing_chromium_never_counts_as_a_kill(tmp_path: Path, switch: str, outcome: str) -> None:
    printed = _run(tmp_path, MARK + SKIPS, CI_LAB_PORT_FIRST="20000", MUTANT_UNDER_TEST=switch)
    assert printed.splitlines()[-1].startswith(outcome)
