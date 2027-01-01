"""Live check that the close of a fix which changed a support file many tests read finds the newest full test round that
says who reads it, asked of the installed close with GitHub answered from memory, its date filter as GitHub answers it:
an open start is written as a star, and a start left empty finds no run."""

import io
import json
import zipfile
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from scripts import ci_test_plan
from scripts.feature_checks import tests_only_close

SUPPORT = "tests/conftest.py"
BEFORE, LATE = "2026-12-27T12:00:00Z", "2026-12-28T00:00:01Z"
ROUNDS = "actions/workflows/test.yml/runs?"
FIRST = 100


def ended(conclusion: str = "success", at: str = BEFORE, record: str = tests_only_close.LATER) -> dict[str, Any]:
    """One full test round created before the proof began: how and when it ended and the commit its record names, empty
    when it holds no record."""
    return {"conclusion": conclusion, "updated_at": at, "record": record}


@dataclass
class GitHub:
    """GitHub with these full test rounds, newest first, and what the close read of them."""

    rounds: list[dict[str, Any]]
    listings: int = 0
    opened: list[int] = field(default_factory=list[int])
    downloaded: list[int] = field(default_factory=list[int])
    runs: list[dict[str, Any]] = field(init=False)

    def __post_init__(self) -> None:
        self.runs = [
            {
                **tests_only_close.RUN,
                **row,
                "id": FIRST + number,
                "created_at": "2026-12-27T10:00:00Z",
                "path": ".github/workflows/test.yml",
                "repository": {"full_name": "o/r"},
            }
            for number, row in enumerate(self.rounds)
        ]

    def read(self, path: str) -> Any:
        asked = path.removeprefix("repos/o/r/")
        if asked.startswith(ROUNDS):
            self.listings += 1
            return {"workflow_runs": self._listed(asked)}
        for run in self.runs:
            if urlsplit(asked).path == f"actions/runs/{run['id']}/artifacts":
                self.opened.append(run["id"])
                names = ["dep-manifest", *ci_test_plan.COVERAGE] if run["record"] else []
                return {"artifacts": [{"id": run["id"], "name": name, "expired": False} for name in names]}
            if asked.startswith(f"actions/runs/{run['id']}/attempts/"):
                return {"jobs": [{"name": ci_test_plan.COPY_JOB, "conclusion": "success"}]}
        return tests_only_close.github(path, SUPPORT, tests_only_close.SUMMED)

    def _listed(self, asked: str) -> list[dict[str, Any]]:
        query = parse_qs(urlsplit(asked).query)
        start, _, end = query["created"][0].partition("..")
        found = [run for run in self.runs if start == "*" and run["created_at"] <= end]
        return found[: int(query["per_page"][0])]

    def download(self, path: str) -> bytes:
        if "/tarball/" in path:
            return tests_only_close.archive(tests_only_close.sources(tests_only_close.SUMMED))
        for run in self.runs:
            if path.endswith(f"/artifacts/{run['id']}/zip"):
                self.downloaded.append(run["id"])
                return _record(run["record"])
        return tests_only_close.report()


def _record(commit: str) -> bytes:
    tests = {f"{tests_only_close.TEST}::test_probe": {"units": [], "files": [SUPPORT], "escapes": False}}
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"commit": commit, "units": [], "tests": tests}))
    return packed.getvalue()


def refusal(github: GitHub) -> str | None:
    """Why the close of a fix that landed the support file is refused on these rounds, empty when it closes."""
    from scripts.swarm import github_reads, merge_queue, store, tests_only_proof

    def download(_: Any, path: str, **__: Any) -> bytes:
        return github.download(path)

    task = {
        "id": tests_only_close.TASK,
        "change": "fix",
        "issue_url": "https://github.com/o/r/issues/42",
        "pr_url": f"https://github.com/o/r/commit/{tests_only_close.LANDED}",
    }
    with (
        patch.object(store, "shared_client", return_value=None),
        patch.object(github_reads, "job_log", return_value=tests_only_close.RAN),
        patch.object(merge_queue.GitHubSourceControl, "download", download),
    ):
        answer = tests_only_proof.require(task, github.read)
    assert answer is None or isinstance(answer, str)
    return answer


def found() -> bool:
    """Whether the close passes on a record behind three cancelled rounds, and not on one that ended after the proof
    began."""
    behind = [*[ended("cancelled", record="")] * 3, ended()]
    return refusal(GitHub(behind)) == "" and bool(refusal(GitHub([ended(at=LATE)])))
