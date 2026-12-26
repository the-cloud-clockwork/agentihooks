"""The Semgrep jobs download the history of the head and the base, and stop on a base they cannot read."""

import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
FETCH = "Fetch the base where the history of the head does not hold it"


def _steps(job: str) -> list[dict[str, Any]]:
    return yaml.safe_load((ROOT / ".github/workflows/semgrep.yml").read_text())["jobs"][job]["steps"]


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True, timeout=60)
    return done.stdout.strip()


def _commit(repo: Path, message: str) -> str:
    author = ("-c", "user.name=t", "-c", "user.email=t@t")
    _git(repo, *author, "commit", "-q", "--allow-empty", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def graded(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """A checkout that holds only the history of the head, whose origin has a newer dev."""
    origin, source, repo = tmp_path / "origin.git", tmp_path / "source", tmp_path / "repo"
    _git(tmp_path, "init", "-q", "--bare", "-b", "dev", str(origin))
    _git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
    _git(origin, "config", "uploadpack.allowFilter", "true")
    _git(tmp_path, "init", "-q", "-b", "dev", str(source))
    fork = _commit(source, "fork")
    _git(source, "checkout", "-q", "-b", "head")
    head = _commit(source, "head")
    _git(source, "checkout", "-q", "dev")
    tip = _commit(source, "tip")
    _git(source, "push", "-q", str(origin), "dev", "head")
    _git(tmp_path, "init", "-q", str(repo))
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "fetch", "-q", "--no-tags", "--filter=blob:none", "origin", head)
    _git(repo, "checkout", "-q", "--detach", head)
    return repo, {"fork": fork, "head": head, "tip": tip}


def _fetch(repo: Path, base: str, pause: str = ":") -> subprocess.CompletedProcess[str]:
    step = next(step for step in _steps("scan") if step.get("name") == FETCH)
    script = f"sleep() {{ {pause}; }}\n{step['run']}"
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        cwd=repo,
        env={**os.environ, **step["env"], "BASE": base},
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.feature("semgrep-jobs-fetch-head-and-base")
@pytest.mark.parametrize("job", ["scan", "gates", "charts"])
def test_each_job_that_reads_the_base_fetches_the_head_history_then_the_base(job: str) -> None:
    checkout, fetch = _steps(job)[:2]
    assert checkout["with"]["fetch-depth"] == 2147483647
    assert fetch["name"] == FETCH
    assert fetch["env"]["BASE"] == "${{ inputs.base }}"
    assert fetch == _steps("scan")[1]


@pytest.mark.feature("semgrep-jobs-fetch-head-and-base")
def test_a_base_in_the_history_of_the_head_needs_no_download(graded: tuple[Path, dict[str, str]]) -> None:
    repo, commits = graded
    _git(repo, "remote", "set-url", "origin", str(repo / "missing"))
    done = _fetch(repo, commits["fork"])
    assert done.returncode == 0, done.stderr
    assert _git(repo, "merge-base", commits["fork"], "HEAD") == commits["fork"]


@pytest.mark.feature("semgrep-jobs-fetch-head-and-base")
@pytest.mark.parametrize("named", [True, False])
def test_a_base_outside_the_history_of_the_head_is_fetched_with_its_merge_base(
    graded: tuple[Path, dict[str, str]], named: bool
) -> None:
    repo, commits = graded
    base = "origin/dev" if named else commits["tip"]
    done = _fetch(repo, base)
    assert done.returncode == 0, done.stderr
    assert "From " in done.stderr, "the check for the base downloaded it, without the history the checkout holds"
    assert _git(repo, "rev-parse", base) == commits["tip"]
    assert _git(repo, "merge-base", base, "HEAD") == commits["fork"]


@pytest.mark.feature("semgrep-jobs-fetch-head-and-base")
def test_a_failed_download_of_the_base_is_tried_again(graded: tuple[Path, dict[str, str]]) -> None:
    repo, commits = graded
    origin = _git(repo, "remote", "get-url", "origin")
    _git(repo, "remote", "set-url", "origin", str(repo / "missing"))
    done = _fetch(repo, "origin/dev", pause=f"git remote set-url origin {shlex.quote(origin)}")
    assert done.returncode == 0, done.stderr
    assert _git(repo, "rev-parse", "origin/dev") == commits["tip"]


@pytest.mark.feature("semgrep-jobs-fetch-head-and-base")
@pytest.mark.parametrize("base", ["origin/gone", "0" * 39 + "1", ""])
def test_a_base_nobody_can_read_fails_the_job(graded: tuple[Path, dict[str, str]], base: str) -> None:
    repo, _ = graded
    done = _fetch(repo, base)
    assert done.returncode == 1
    assert f"cannot read base {base}" in done.stdout
