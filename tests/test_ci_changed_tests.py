import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytestmark = [pytest.mark.unit, pytest.mark.feature("changed-tests-run-without-reruns")]
ROOT = Path(__file__).resolve().parents[1]


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


def _commit(root: Path, source: str) -> str:
    (root / "tests").mkdir(exist_ok=True)
    (root / "tests/test_sample.py").write_text(source)
    _git(root, "add", "tests")
    _git(root, "-c", "user.name=Proof", "-c", "user.email=proof@example.invalid", "commit", "-m", "Change tests")
    return _git(root, "rev-parse", "HEAD")


def _list(root: Path, base: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    output = root / "changed.json"
    result = subprocess.run(
        [sys.executable, "-m", "scripts.ci_changed_tests", "--base", base, "--out", str(output)],
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result, json.loads(output.read_text())


@pytest.mark.parametrize("shallow", [False, True])
@pytest.mark.feature("changed-tests-run-without-reruns")
def test_listing_names_added_and_edited_functions(tmp_path: Path, shallow: bool) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-b", "dev")
    before = "def test_edited():\n    assert True\n\ndef test_untouched():\n    assert True\n"
    base = _commit(root, before)
    _git(root, "checkout", "-b", "change")
    _commit(
        root,
        before.replace("def test_edited():\n    assert True", "def test_edited():\n    assert 1")
        + "\nclass TestAdded:\n    def test_new(self):\n        assert True\n",
    )
    _git(root, "checkout", "dev")
    _git(
        root,
        "-c",
        "user.name=Proof",
        "-c",
        "user.email=proof@example.invalid",
        "merge",
        "--no-ff",
        "change",
        "-m",
        "Merge change",
    )
    if shallow:
        clone = tmp_path / "clone"
        _git(tmp_path, "clone", "--depth", "2", root.as_uri(), str(clone))
        root, base = clone, "HEAD^1"
    result, names = _list(root, base)
    assert names == ["tests/test_sample.py::TestAdded::test_new", "tests/test_sample.py::test_edited"]
    assert all(name in result.stdout for name in names)


@pytest.mark.parametrize("broken", ["base", "syntax"])
@pytest.mark.feature("changed-tests-run-without-reruns")
def test_listing_unreadable_input_keeps_all_retries(tmp_path: Path, broken: str) -> None:
    _git(tmp_path, "init", "-b", "dev")
    base = _commit(tmp_path, "def test_before():\n    assert True\n")
    _commit(tmp_path, "def test_broken(:\n" if broken == "syntax" else "def test_after():\n    assert True\n")
    result, names = _list(tmp_path, "unreadable-revision" if broken == "base" else base)
    assert names == []
    assert "::warning::" in result.stdout


@pytest.mark.feature("changed-tests-run-without-reruns")
def test_both_legs_list_changed_tests_before_running_them() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    for job, test_name in (("unit", "Run tests"), ("unit-selected", "Run the selected tests")):
        steps = jobs[job]["steps"]
        listing = next(step for step in steps if step.get("name") == "List the tests this change adds or edits")
        tests = next(step for step in steps if step.get("name") == test_name)
        assert steps.index(listing) < steps.index(tests)
        assert listing.get("if") == tests.get("if")
        assert listing["run"] == 'python -m scripts.ci_changed_tests --base "$BASE" --out "$CI_CHANGED_TESTS"'
        assert listing["env"]["CI_CHANGED_TESTS"] == tests["env"]["CI_CHANGED_TESTS"]
        if job == "unit":
            assert (
                listing["env"]["BASE"]
                == "${{ github.event_name == 'pull_request' && 'HEAD^1' || github.event.merge_group.base_sha || github.event.before || inputs.base }}"
            )
        else:
            assert listing["env"]["BASE"] == "HEAD^1"
            checkout = next(step for step in steps if step.get("uses") == "actions/checkout@v4")
            assert checkout["with"]["fetch-depth"] == 2
