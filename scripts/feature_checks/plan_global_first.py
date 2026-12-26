"""Live check that the installed test planner ends on a changed global file or conftest.py before it downloads the
record of the earlier run, and asks for that record on any other change. It runs git on a folder it makes itself and plays GitHub's
part, so it needs no network."""

import io
import json
import os
import subprocess
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

SECONDS = 30
REPOSITORY = "owner/repo"
RUN = 1
AUTHOR = ("-c", "user.name=probe", "-c", "user.email=probe@example.invalid", "-c", "commit.gpgsign=false")


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *AUTHOR, *args], check=True, capture_output=True, text=True, timeout=SECONDS
    )
    return done.stdout.strip()


def _commit(repo: Path, path: str, text: str) -> str:
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text)
    _git(repo, "add", "--all")
    _git(repo, "commit", "--quiet", "--message", text)
    return _git(repo, "rev-parse", "HEAD")


def _planned(folder: Path, path: str) -> tuple[str, int]:
    """What the planner reports for a head that changed the path since the recorded run, and the records it asked for."""
    from scripts import ci_test_plan

    repo, output = folder / "repo", folder / "output"
    repo.mkdir(parents=True)
    _git(repo, "init", "--quiet")
    base, head = _commit(repo, path, "a = 1\n"), _commit(repo, path, "a = 2\n")
    asked: list[str] = []
    run: dict[str, Any] = {
        "id": RUN,
        "run_attempt": 1,
        "event": "push",
        "head_branch": "dev",
        "head_sha": base,
        "status": "completed",
        "updated_at": "2026-01-01T00:00:00Z",
        "path": ".github/workflows/test.yml",
        "repository": {"full_name": REPOSITORY},
    }

    def api(endpoint: str) -> bytes:
        if endpoint.endswith("/zip"):
            asked.append(endpoint)
            raise subprocess.CalledProcessError(1, "gh")
        if "/artifacts?" in endpoint:
            names = [ci_test_plan.PACKED, *ci_test_plan.COVERAGE]
            return json.dumps({"artifacts": [{"id": 1, "name": name, "expired": False} for name in names]}).encode()
        return json.dumps({"workflow_runs": [run]}).encode()

    def jobs(*_: object) -> list[dict[str, Any]]:
        return [{"name": name, "conclusion": "success"} for name in ci_test_plan.UNIT_JOBS]

    flags = ["--repository", REPOSITORY, "--head", head, "--before", "2026-01-02T00:00:00Z", "--repo", str(repo)]
    with (
        patch.object(ci_test_plan, "_api", api),
        patch.object(ci_test_plan, "read_jobs", jobs),
        patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}),
        redirect_stdout(io.StringIO()),
        redirect_stderr(io.StringIO()),
    ):
        ci_test_plan.main([*flags, "--out", str(folder / "plan.json")])
    return output.read_text().replace(base, "base"), len(asked)


def kept() -> bool:
    """Whether a changed global file and a changed conftest.py end the plan with no record asked for, and a changed
    document asks for one."""
    environ = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    environ.pop("DEP_RECORDS", None)
    with TemporaryDirectory() as made, patch.dict(os.environ, environ, clear=True):
        ended = [_planned(Path(made) / path, path) for path in ("pyproject.toml", "tests/conftest.py")]
        read = _planned(Path(made) / "other", "docs/a.md")
    return ended == [(f"reused=0\nrun={RUN}\ncommit=base\n", 0)] * 2 and read == ("reused=0\nrun=\ncommit=\n", 1)
