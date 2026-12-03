import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import github_reads, readiness, stack
from scripts.swarm_ledger import ledger_tasks, task_dependencies
from scripts.swarm_ledger.ledger_core import Context

pytestmark = pytest.mark.unit


@dataclass
class Branches:
    repository: str
    origin: str
    ahead: dict[str, int]
    requests: list[str]


@pytest.fixture
def branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Branches:
    origin = f"github.com/fleet/{tmp_path.name}"
    found = Branches(str(tmp_path), origin, {f"repos/fleet/{tmp_path.name}/compare/dev...feature": 1}, [])

    def origin_key(repository: str) -> str:
        return origin if repository == found.repository else "github.com/foreign/work"

    def read(caller: str, args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        endpoint = next(word for word in args if word.startswith("repos/"))
        found.requests.append(endpoint)
        if endpoint not in found.ahead:
            raise subprocess.CalledProcessError(1, args, stderr="HTTP 404")
        return subprocess.CompletedProcess(args, 0, json.dumps({"ahead_by": found.ahead[endpoint]}), "")

    monkeypatch.setattr(stack, "origin_key", origin_key)
    monkeypatch.setattr(github_reads, "rest", read)
    return found


def tasks(branches: Branches, state: str = "claimed") -> tuple[dict[str, Any], dict[str, Any]]:
    work = {
        "id": "work",
        "title": "Dependent work",
        "description": "word " * 40 + "\nProof: the stored outcome passes.",
        "lane": "eng",
        "kind": "code",
        "state": "open",
        "claimed_by": "",
        "depends_on": ["dep"],
        "repositories": [branches.repository],
    }
    dependency = {"id": "dep", "state": state, "kind": "code", "branch": "feature", "branch_repo": branches.origin}
    return work, dependency


def claimable(seam: str, work: dict[str, Any], dependency: dict[str, Any]) -> bool:
    rows = {"work": work, "dep": dependency}
    if seam == "shared":
        return task_dependencies.ready(work, rows)
    doc = {"tasks": [work, dependency], "phases": []}
    if seam == "tick":
        view = readiness.Snapshot("sw", rows, doc, {}, "", lambda _: False, lambda _: True)
        return readiness.claimable(work, "eng", view)
    op = {
        "op": "task_update",
        "id": "claim",
        "by": "swarm",
        "item": "tasks/work",
        "fields": {"state": "claimed", "claimed_by": "engineer-next"},
        "if_state": ["open"],
    }
    ledger_tasks.check(op)
    context = Context({"rev": 0, "stamps": {}}, 1)
    assert ledger_tasks.apply(doc, op, context)
    assert context.refused == []
    return work["state"] == "claimed"


@pytest.mark.feature("swarm-stacked-claim-real-branch")
@pytest.mark.parametrize("seam", ["shared", "tick", "ledger"])
@pytest.mark.parametrize("state", ["claimed", "pr"])
@pytest.mark.parametrize("invalid", ["empty", "missing", "local", "at-dev", "foreign"])
def test_invalid_dependency_branch_leaves_the_dependent_waiting(
    branches: Branches, seam: str, state: str, invalid: str
) -> None:
    work, dependency = tasks(branches, state)
    endpoint = next(iter(branches.ahead))
    if invalid == "empty":
        dependency["branch"] = ""
    elif invalid in ("missing", "local"):
        branches.ahead.clear()
    elif invalid == "at-dev":
        branches.ahead[endpoint] = 0
    else:
        dependency["branch_repo"] = branches.origin.replace("/fleet/", "/another-owner/")
    assert not claimable(seam, work, dependency)


@pytest.mark.feature("swarm-stacked-claim-real-branch")
@pytest.mark.parametrize("seam", ["shared", "tick", "ledger"])
@pytest.mark.parametrize("state", ["claimed", "pr"])
def test_remote_dependency_commits_keep_the_dependent_claimable(branches: Branches, seam: str, state: str) -> None:
    work, dependency = tasks(branches, state)
    assert claimable(seam, work, dependency)


@pytest.mark.feature("swarm-stacked-claim-real-branch")
@pytest.mark.parametrize("seam", ["shared", "tick", "ledger"])
def test_completed_dependencies_need_no_remote_branch(branches: Branches, seam: str) -> None:
    work, dependency = tasks(branches, "done")
    dependency.pop("branch")
    dependency["branch_repo"] = "github.com/foreign/work"
    branches.ahead.clear()
    assert claimable(seam, work, dependency)
    assert branches.requests == []


@pytest.mark.feature("swarm-stacked-claim-real-branch")
@pytest.mark.parametrize("seam", ["shared", "tick", "ledger"])
def test_tasks_without_dependencies_need_no_remote_branch(branches: Branches, seam: str) -> None:
    work, dependency = tasks(branches)
    work["depends_on"] = []
    branches.ahead.clear()
    assert claimable(seam, work, dependency)
    assert branches.requests == []


@pytest.mark.feature("swarm-stacked-claim-real-branch")
@pytest.mark.parametrize("seam", ["shared", "tick", "ledger"])
def test_repository_aliases_use_the_matching_published_branch(branches: Branches, seam: str) -> None:
    work, dependency = tasks(branches)
    dependency["branch"] = "foreign"
    dependency["branch_repo"] = "github.com/foreign/work"
    dependency["repository_branches"] = {f"git@github.com:{branches.origin.split('/', 1)[1]}.git": "feature"}
    assert claimable(seam, work, dependency)


@pytest.mark.feature("swarm-stacked-claim-real-branch")
@pytest.mark.parametrize("seam", ["shared", "tick", "ledger"])
def test_an_unavailable_remote_comparison_keeps_the_dependent_waiting(
    branches: Branches, monkeypatch: pytest.MonkeyPatch, seam: str
) -> None:
    def unavailable(caller: str, args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(args, 2)

    monkeypatch.setattr(github_reads, "rest", unavailable)
    work, dependency = tasks(branches)
    assert not claimable(seam, work, dependency)
