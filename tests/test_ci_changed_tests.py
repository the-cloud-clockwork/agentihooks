import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts import ci_changed_tests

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


@pytest.mark.feature("changed-tests-run-without-reruns")
def test_a_clone_without_old_contents_fetches_them_all_at_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source, clone, trace = tmp_path / "source", tmp_path / "clone", tmp_path / "trace.jsonl"
    (source / "tests").mkdir(parents=True)
    _git(source, "init", "-b", "dev")
    _git(source, "config", "uploadpack.allowFilter", "true")
    _git(source, "config", "uploadpack.allowAnySHA1InWant", "true")
    commits = []
    for value in (1, 2):
        for name in ("one", "two", "three"):
            (source / f"tests/test_{name}.py").write_text(f"def test_{name}():\n    assert {value}\n")
        commits.append(_commit(source, f"def test_sample():\n    assert {value}\n"))
    _git(tmp_path, "clone", "--filter=blob:none", source.as_uri(), str(clone))
    monkeypatch.setenv("GIT_TRACE2_EVENT", str(trace))

    _, names = _list(clone, commits[0])

    assert names == [f"tests/test_{name}.py::test_{name}" for name in ("one", "sample", "three", "two")]
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    fetches = [event for event in events if event["event"] == "child_start" and "fetch" in event["argv"]]
    assert len(fetches) == 1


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
def test_the_command_writes_and_prints_the_tests_changed_since_its_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[tuple[Path, str, str]] = []

    def branch_tests(root: Path, base: str, head: str) -> tuple[str, ...]:
        asked.append((root, base, head))
        return ("tests/test_a.py::test_one", "tests/test_b.py::test_two")

    out = tmp_path / "changed.json"
    monkeypatch.setattr(ci_changed_tests, "branch_tests", branch_tests)
    monkeypatch.setattr(sys, "argv", ["ci_changed_tests", "--base", "origin/dev", "--out", str(out)])

    ci_changed_tests.main()

    assert asked == [(Path.cwd(), "origin/dev", "HEAD")]
    assert out.read_text() == '["tests/test_a.py::test_one", "tests/test_b.py::test_two"]\n'
    assert capsys.readouterr().out == "tests/test_a.py::test_one\ntests/test_b.py::test_two\n"


@pytest.mark.feature("changed-tests-run-without-reruns")
def test_the_command_names_why_it_keeps_every_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def branch_tests(root: Path, base: str, head: str) -> tuple[str, ...]:
        raise OSError("no git here")

    out = tmp_path / "changed.json"
    monkeypatch.setattr(ci_changed_tests, "branch_tests", branch_tests)
    monkeypatch.setattr(sys, "argv", ["ci_changed_tests", "--base", "origin/dev", "--out", str(out)])

    ci_changed_tests.main()

    assert out.read_text() == "[]\n"
    assert capsys.readouterr().out == "::warning::Cannot list changed tests; keeping retries: no git here\n"


@pytest.mark.feature("changed-tests-run-without-reruns")
@pytest.mark.parametrize("missing", ["--base", "--out"])
def test_the_command_needs_its_base_and_its_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], missing: str
) -> None:
    given = {"--base": "origin/dev", "--out": str(tmp_path / "changed.json")}
    given.pop(missing)
    monkeypatch.setattr(sys, "argv", ["ci_changed_tests", *next(iter(given.items()))])

    with pytest.raises(SystemExit) as exited:
        ci_changed_tests.main()

    assert exited.value.code == 2
    assert f"the following arguments are required: {missing}\n" in capsys.readouterr().err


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
