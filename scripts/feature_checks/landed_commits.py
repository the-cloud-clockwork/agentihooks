"""Live check that the installed landed mode counts every commit of a stand in for GitHub once, run twice into a sink that
only keeps the rows."""

import json
import os
import subprocess
from collections import Counter
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from io import StringIO
from typing import Any
from unittest.mock import Mock, patch

PAGE = 100
END = datetime(2026, 12, 24, 23, tzinfo=UTC)
ARGS = ["landed", "--hours", "24", "--until", "2026-12-24T23:00:00Z"]
HELD = {
    ("probe/with-dev", "dev"): [*(["Pushed"] * PAGE), "Merged (#7)"],
    ("probe/without-dev", "trunk"): ["Pushed", "Merged (#8)", "Merged (#9)"],
}
COMMITS = {repo: len(subjects) for (repo, _), subjects in HELD.items()}
MERGES = {repo: sum("#" in subject for subject in subjects) for (repo, _), subjects in HELD.items()}


def _commit(repo: str, index: int, subject: str) -> dict[str, Any]:
    return {
        "oid": f"{repo}-{index}",
        "message": subject,
        "committedDate": (END - timedelta(minutes=index)).isoformat(),
        "author": {"name": "probe", "user": None},
    }


def _history(given: dict[str, str]) -> dict[str, Any]:
    """One page of the branch or commit asked for, or none where the stand in holds no such branch."""
    repo, start = f"{given['owner']}/{given['name']}", int(given.get("after", 0))
    for (held, branch), subjects in HELD.items():
        if held == repo and given["rev"] in (f"refs/heads/{branch}", f"{repo}-0"):
            nodes = [_commit(repo, index, subject) for index, subject in enumerate(subjects)][start : start + PAGE]
            more = {"hasNextPage": start + PAGE < len(subjects), "endCursor": str(start + PAGE)}
            page = {"totalCount": len(subjects), "pageInfo": more, "nodes": nodes}
            return {"object": {"oid": f"{repo}-0", "history": page}}
    return {"object": None}


def _github(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
    """The answer of gh: the repositories, a page of commits, or no pull request merged since."""
    if "graphql" not in command:
        listed = [{"full_name": repo, "default_branch": branch} for repo, branch in HELD]
        return subprocess.CompletedProcess(command, 0, "\n".join(map(json.dumps, listed)), "")
    given = dict(part.split("=", 1) for part in command if "=" in part)
    none: dict[str, Any] = {"pullRequests": {"pageInfo": {"hasNextPage": False}, "nodes": []}}
    found = _history(given) if "rev" in given else none
    return subprocess.CompletedProcess(command, 0, json.dumps({"data": {"repository": found}}), "")


def counted() -> bool:
    """Whether two runs leave one row per commit of each repository, and one pull request per squash merge."""
    from scripts import ci_storage
    from scripts.ci_metrics import __main__ as entry
    from scripts.ci_metrics import landed
    from scripts.swarm import metrics_outbox

    kept: dict[str, dict[str, Any]] = {}

    def post(_: metrics_outbox.Settings, query: str, body: bytes) -> bool:
        if query.startswith("INSERT"):
            kept.update({row["event_id"]: row for row in map(json.loads, body.splitlines())})
        return True

    github = Mock(
        run=_github,
        CalledProcessError=subprocess.CalledProcessError,
        TimeoutExpired=subprocess.TimeoutExpired,
    )
    sink = {metrics_outbox.URL_ENV: "https://probe.invalid", metrics_outbox.USER_ENV: "probe"}
    with (
        patch.dict(os.environ, sink),
        patch.object(ci_storage, "subprocess", github),
        patch.object(landed, "subprocess", github),
        patch.object(metrics_outbox, "post", post),
        redirect_stdout(StringIO()),
    ):
        try:
            ended = [entry.main(ARGS), entry.main(ARGS)]
        except SystemExit:
            return False
    rows = kept.values()
    merges = Counter(row["ledger"] for row in rows if row["pull_request"])
    return ended == [0, 0] and Counter(row["ledger"] for row in rows) == COMMITS and merges == MERGES
