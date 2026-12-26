import hashlib
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.contracts.ci_tiers.test_workflow import enabled
from tests.helpers.workflow_yaml import load_yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
CALLED = "./.github/workflows/release-equivalence.yml"


def _gate_jobs() -> dict[str, dict[str, Any]]:
    return load_yaml(WORKFLOWS / "test.yml")["jobs"]


def _steps() -> list[dict[str, Any]]:
    return load_yaml(WORKFLOWS / "release-equivalence.yml")["jobs"]["compare"]["steps"]


@pytest.mark.feature("ledger-equivalence-holds-the-release")
def test_only_the_gate_run_compares_the_released_ledger_with_the_graded_head() -> None:
    job = _gate_jobs()["ledger-equivalence"]
    assert job["uses"] == CALLED
    assert job["needs"] == "admission"
    assert job["with"] == {"base": "${{ inputs.base }}"}
    assert enabled(job["if"], "workflow_dispatch", {})
    for event in ("push", "pull_request", "merge_group"):
        assert not enabled(job["if"], event, {})
    assert set(load_yaml(WORKFLOWS / "release-equivalence.yml")[True]) == {"workflow_call"}
    for push in ("dev-push.yml", "dev-short.yml"):
        assert CALLED not in {called.get("uses") for called in load_yaml(WORKFLOWS / push)["jobs"].values()}


@pytest.mark.feature("ledger-equivalence-holds-the-release")
@pytest.mark.parametrize("consumer", ["promotion-ready", "promote"])
@pytest.mark.parametrize("result", ["success", "failure", "skipped", "cancelled"])
def test_only_a_successful_comparison_lets_the_release_out(consumer: str, result: str) -> None:
    job = _gate_jobs()[consumer]
    needs = {
        name: SimpleNamespace(result="success", outputs=SimpleNamespace(analysis="A1", sonar="run"))
        for name in job["needs"]
    }
    needs["ledger-equivalence"].result = result
    assert enabled(job["if"], "workflow_dispatch", needs) == (result == "success")


def _git(folder: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=folder,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.mark.feature("ledger-equivalence-holds-the-release")
@pytest.mark.parametrize(
    ("path", "changed"),
    [
        ("scripts/swarm_ledger/static/js/chat.js", "true"),
        ("tests/swarm_ledger/page_replay.json", "true"),
        (".github/workflows/release-equivalence.yml", "true"),
        ("scripts/swarm/tick.py", "false"),
    ],
)
def test_the_comparison_starts_when_a_ledger_file_changed_since_the_release(
    tmp_path: Path, path: str, changed: str
) -> None:
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "dev")
    (origin / path).parent.mkdir(parents=True)
    (origin / path).write_text("released")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "released")
    released = _git(origin, "rev-parse", "HEAD")
    (origin / path).write_text("changed")
    _git(origin, "commit", "-qam", "changed")
    _git(tmp_path, "clone", "-q", "--depth=1", origin.as_uri(), "head")
    output = tmp_path / "output"
    [select] = [step for step in _steps() if step.get("id") == "base"]
    subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", select["run"]],
        cwd=tmp_path,
        env={**os.environ, "BASE": released, "GITHUB_OUTPUT": str(output)},
        check=True,
    )
    assert output.read_text() == f"sha={released}\nchanged={changed}\n"


@pytest.mark.feature("ledger-equivalence-holds-the-release")
def test_the_released_copy_grades_storage_and_pages_and_each_step_waits_for_a_change() -> None:
    steps = _steps()
    [select] = [index for index, step in enumerate(steps) if step.get("id") == "base"]
    assert all("steps.base.outputs.changed == 'true'" in step["if"] for step in steps[select + 1 :])
    assert not any(step.get("continue-on-error") for step in steps)
    assert [step["run"] for step in steps if "equivalence.sh" in step.get("run", "")] == [
        f'bash "$GRADER/tests/swarm_ledger/equivalence.sh" {part}' for part in ("plant", "store", "page")
    ]
    assert [step["id"] for step in steps if "GITHUB_ENV" in step.get("run", "")] == ["grader"]
    assert {step["with"]["path"]: step["with"]["ref"] for step in steps if "checkout@" in step.get("uses", "")} == {
        "head": "${{ github.event.inputs.head || github.sha }}",
        "base": "${{ steps.base.outputs.sha }}",
    }


def _sums(tools: Path) -> str:
    names = ("equivalence.sh", "repository_replay.py")
    return "".join(f"{hashlib.sha256((tools / name).read_bytes()).hexdigest()}  {name}\n" for name in names)


EXCEPTED = "caaeb5395c5857398d296539f433f880eb8a8897"
EXCEPTION = {
    "BASE": "${{ steps.base.outputs.sha }}",
    "EXCEPTION_CONTROL": "the ledger comparison in the gate to main",
    "EXCEPTION_REASON": "the copy in release 2.17.1584 cannot start its two sides in separate environments",
    "EXCEPTION_OWNER": "master-2@rig-grade-swarm",
    "EXCEPTION_EXPIRES": "2026-12-28T23:59:00Z",
    "EXCEPTION_BASE": EXCEPTED,
    "EXCEPTION_FILES": "equivalence.sh repository_replay.py",
    "EXCEPTION_SUMS": _sums(ROOT / "tests/swarm_ledger"),
}
IN_TIME = "2026-12-28T23:58:59Z"
START = {"equivalence.sh", "repository_replay.py"}
RULES = {"expected_changes.py", "page_replay.py", "page_replay.json", "repository_requests.json"}


def _picked(folder: Path, base: str, now: str = IN_TIME, script: str = "base", changed: str = "") -> tuple[Path, str]:
    """Run the step that picks the grader over a released and a head tree; return the grader and what it printed."""
    for side in ("base", "head"):
        tools = folder / side / "tests/swarm_ledger"
        tools.mkdir(parents=True)
        for name in START | RULES:
            (tools / name).write_text(side)
    (folder / "base/tests/swarm_ledger/equivalence.sh").write_text(script)
    sums = _sums(folder / "head/tests/swarm_ledger")
    if changed:
        (folder / "head/tests/swarm_ledger" / changed).write_text("a later commit of dev")
    clock = folder / "bin/date"
    clock.parent.mkdir()
    clock.write_text(f'#!/usr/bin/env bash\n[[ "$*" == "-u +%Y-%m-%dT%H:%M:%SZ" ]] && echo {now}\n')
    clock.chmod(0o755)
    [pick] = [step for step in _steps() if step.get("id") == "grader"]
    assert pick["env"] == EXCEPTION
    env = {**os.environ, **EXCEPTION, "BASE": base, "EXCEPTION_SUMS": sums, "GITHUB_ENV": str(folder / "env")}
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", pick["run"]],
        cwd=folder,
        env={**env, "PATH": f"{clock.parent}:{os.environ['PATH']}"},
        check=True,
        capture_output=True,
        text=True,
    )
    name, _, grader = (folder / "env").read_text().strip().partition("=")
    assert name == "GRADER"
    return Path(grader), result.stdout


@pytest.mark.feature("ledger-equivalence-holds-the-release")
def test_only_the_one_environment_release_takes_the_start_of_the_sides_from_the_head(tmp_path: Path) -> None:
    grader, printed = _picked(tmp_path, EXCEPTED)
    tools = grader / "tests/swarm_ledger"
    assert {path.name for path in tools.iterdir() if path.read_text() == "head"} == START
    assert {path.name for path in tools.iterdir() if path.read_text() == "base"} == RULES
    assert printed.startswith("::warning::Exception for ")
    assert all(EXCEPTION[f"EXCEPTION_{part}"] in printed for part in ("CONTROL", "REASON", "OWNER", "EXPIRES", "BASE"))
    assert not enabled(_gate_jobs()["ledger-equivalence"]["if"], "workflow_dispatch", {}, ref="refs/heads/a-branch")


@pytest.mark.feature("ledger-equivalence-holds-the-release")
@pytest.mark.parametrize(
    ("base", "now"),
    [
        ("e62a593007" + "0" * 30, IN_TIME),
        ("f" * 40, IN_TIME),
        (EXCEPTED[:10], IN_TIME),
        ("", IN_TIME),
        (EXCEPTED, "2026-12-28T23:59:00Z"),
        (EXCEPTED, "2027-01-01T00:00:00Z"),
    ],
)
def test_another_base_or_a_passed_end_is_graded_by_the_released_copy(tmp_path: Path, base: str, now: str) -> None:
    grader, printed = _picked(tmp_path, base, now)
    assert grader == tmp_path / "base"
    assert printed == ""


@pytest.mark.feature("ledger-equivalence-holds-the-release")
@pytest.mark.parametrize("changed", sorted(START))
def test_any_other_content_of_the_two_files_is_graded_by_the_released_copy(tmp_path: Path, changed: str) -> None:
    grader, printed = _picked(tmp_path, EXCEPTED, changed=changed)
    assert grader == tmp_path / "base"
    assert printed == ""


@pytest.mark.feature("ledger-equivalence-holds-the-release")
@pytest.mark.parametrize("part", ["plant", "store", "page"])
@pytest.mark.parametrize(("base", "now"), [("f" * 40, IN_TIME), (EXCEPTED, "2026-12-29T00:00:00Z")])
def test_a_released_copy_that_cannot_run_is_red(tmp_path: Path, part: str, base: str, now: str) -> None:
    grader, _ = _picked(tmp_path, base, now, script="echo 'No module named redis' >&2; exit 1")
    [step] = [step for step in _steps() if step.get("run", "").endswith(f'equivalence.sh" {part}')]
    assert "continue-on-error" not in step and "||" not in step["run"]
    env = {**os.environ, "GRADER": str(grader)}
    done = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert done.returncode == 1
    assert done.stderr == "No module named redis\n"


@pytest.mark.feature("ledger-equivalence-holds-the-release")
def test_the_released_side_runs_in_an_environment_from_its_own_lock() -> None:
    job = load_yaml(WORKFLOWS / "release-equivalence.yml")["jobs"]["compare"]
    assert job["env"]["BASE_PYTHON"] == "${{ github.workspace }}/base-python/bin/python"
    head, base = [step["run"] for step in job["steps"] if "pip install" in step.get("run", "")]
    assert "--system" in head and "./head[" in head and "base" not in head
    assert "uv venv" in base and "./head" not in base and "--system" not in base
    installed = next(line for line in base.splitlines() if "./base[" in line)
    for word in ('--python "$BASE_PYTHON"', "base/.github/test-requirements.lock", "base/.github/test-excludes.txt"):
        assert word in installed


STUB = """#!/usr/bin/env bash
echo "SIDE $*" >> "$CALLS"
case "$*" in
  *expected_changes.py*fault.json) exit 3 ;;
  *fault-chat*) echo fault > "${!#}" ;;
  *_replay.py*) echo same > "${!#}" ;;
esac
"""


@pytest.mark.feature("ledger-equivalence-holds-the-release")
@pytest.mark.parametrize("own", [True, False], ids=["own-environment", "one-environment"])
def test_only_the_released_side_replays_in_the_released_environment(tmp_path: Path, own: bool) -> None:
    for side in ("head", "base"):
        python = tmp_path / side / "python"
        python.parent.mkdir()
        python.write_text(STUB.replace("SIDE", side))
        python.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path / 'head'}:{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path)}
    env |= {"CALLS": str(tmp_path / "calls")} | ({"BASE_PYTHON": str(tmp_path / "base/python")} if own else {})
    for part in ("store", "page"):
        script = str(ROOT / "tests/swarm_ledger/equivalence.sh")
        subprocess.run(["bash", script, part], cwd=tmp_path, env=env, check=True, capture_output=True, text=True)
    replays = [line for line in (tmp_path / "calls").read_text().splitlines() if "_replay.py" in line]
    ran = {
        (line.split()[0], next(Path(word).name for word in line.split()[2:] if word.startswith(str(tmp_path))))
        for line in replays
    }
    released = "base" if own else "head"
    assert ran == {(released, "base"), ("head", "head"), ("head", "fault-store"), ("head", "fault-chat")}
