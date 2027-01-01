import json
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.feature_checks import stacked_start_repository
from scripts.hive import registry
from scripts.swarm import dependency_branches, engine_migration, github_reads, readiness, stack, store
from scripts.swarm_ledger import ledger_tasks, task_dependencies
from scripts.swarm_ledger.ledger_core import Context

pytestmark = pytest.mark.unit


@dataclass
class Branches:
    repository: str
    origin: str
    ahead: dict[str, object]
    requests: list[str]
    reads: list[tuple[str, list[str], dict[str, Any]]]


@pytest.fixture
def branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Branches:
    dependency_branches.ahead.cache_clear()
    dependency_branches.default_origin.cache_clear()
    origin = f"github.com/fleet/{tmp_path.name}"
    found = Branches(str(tmp_path), origin, {f"repos/fleet/{tmp_path.name}/compare/dev...feature": 1}, [], [])

    def origin_key(repository: str) -> str:
        return found.origin if repository == found.repository else "github.com/foreign/work"

    def read(caller: str, args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        endpoint = next(word for word in args if word.startswith("repos/"))
        found.requests.append(endpoint)
        found.reads.append((caller, args, options))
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


def claimable(seam: str, work: dict[str, Any], dependency: dict[str, Any], slug: str = "sw") -> bool:
    rows = {"work": work, "dep": dependency}
    if seam == "shared":
        return task_dependencies.ready(work, rows, slug)
    doc = {"tasks": [work, dependency], "phases": []}
    if seam == "focus":
        from scripts.swarm.health import focus_check

        return focus_check.verdict(work, focus_check.view(doc, "", slug)) == focus_check.CLAIMABLE
    if seam == "stages":
        from scripts.swarm import stages

        return stages.claimable(doc, "", slug=slug)(work)
    if seam == "tick":
        view = readiness.Snapshot(slug, rows, doc, {}, "", lambda _: False, lambda _: True)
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
    context = Context({"rev": 0, "stamps": {}}, 1, slug)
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


@pytest.mark.feature("swarm-stacked-claim-real-branch")
@pytest.mark.parametrize("seam", ["shared", "tick", "ledger", "focus", "stages"])
def test_an_undeclared_repository_uses_the_swarm_origin(
    branches: Branches, monkeypatch: pytest.MonkeyPatch, seam: str
) -> None:
    work, dependency = tasks(branches)
    work.pop("repositories")
    slug = Path(branches.repository).name
    seen: list[str] = []

    def origin(redis_store: Any, requested: str) -> str:
        seen.append(requested)
        return branches.origin if requested == slug else ""

    monkeypatch.setattr(store, "connect", lambda: None)
    monkeypatch.setattr(engine_migration, "repo_origin", origin)
    assert claimable(seam, work, dependency, slug)
    assert seen == [slug]
    assert branches.requests == list(branches.ahead)


@pytest.mark.feature("swarm-stacked-claim-real-branch")
def test_published_commits_unblock_after_the_short_comparison_cache_expires(
    branches: Branches, monkeypatch: pytest.MonkeyPatch
) -> None:
    work, dependency = tasks(branches)
    clock = [0.0]
    monkeypatch.setattr(dependency_branches, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    endpoint = next(iter(branches.ahead))
    branches.ahead[endpoint] = 0
    assert not claimable("shared", work, dependency)
    branches.ahead[endpoint] = 1
    assert not claimable("shared", work, dependency)
    clock[0] = 31.0
    assert claimable("shared", work, dependency)
    assert branches.requests == [endpoint, endpoint]


@pytest.mark.feature("swarm-stacked-claim-real-branch")
@pytest.mark.parametrize("count", [None, True, "1", -1])
def test_remote_comparison_requires_a_positive_integer_commit_count(branches: Branches, count: object) -> None:
    work, dependency = tasks(branches)
    branches.ahead[next(iter(branches.ahead))] = count
    assert not claimable("shared", work, dependency)


@pytest.mark.feature("swarm-stacked-claim-real-branch")
@pytest.mark.parametrize("answer", ["[]", "null", '"text"'])
def test_a_comparison_that_is_no_object_keeps_the_dependent_waiting(
    branches: Branches, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    def read(caller: str, args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 0, answer, "")

    monkeypatch.setattr(github_reads, "rest", read)
    work, dependency = tasks(branches)
    assert not claimable("shared", work, dependency)


@pytest.mark.feature("swarm-stacked-claim-real-branch")
def test_branch_names_are_encoded_in_the_dependent_repository_comparison(branches: Branches) -> None:
    work, dependency = tasks(branches)
    dependency["branch"] = "feature/topic"
    endpoint = next(iter(branches.ahead)).replace("feature", "feature%2Ftopic")
    branches.ahead = {endpoint: 1}
    assert claimable("shared", work, dependency)
    assert branches.requests == [endpoint]


@pytest.mark.feature("swarm-stacked-claim-real-branch")
def test_one_unpublished_dependency_keeps_the_task_waiting(branches: Branches) -> None:
    work, dependency = tasks(branches)
    work["depends_on"].append("other")
    other = {**dependency, "id": "other", "branch": "unpublished"}
    assert not task_dependencies.ready(work, {"work": work, "dep": dependency, "other": other})


@pytest.mark.feature("swarm-stacked-claim-real-branch")
def test_the_remote_comparison_is_one_bounded_checked_text_read(branches: Branches) -> None:
    work, dependency = tasks(branches)
    assert claimable("shared", work, dependency)
    options = {"capture_output": True, "text": True, "check": True, "timeout": dependency_branches.READ_SECONDS}
    host = ["api", "--hostname", "github.com"]
    assert branches.reads == [("stacked-dependency-branch", [*host, *branches.ahead], options)]


@pytest.mark.feature("swarm-stacked-claim-real-branch")
def test_a_repository_branch_map_alone_publishes_the_dependency_branch(branches: Branches) -> None:
    work, dependency = tasks(branches)
    dependency["branch"] = ""
    dependency["repository_branches"] = {f"git@github.com:{branches.origin.split('/', 1)[1]}.git": "feature"}
    assert claimable("shared", work, dependency)
    assert branches.requests == list(branches.ahead)


@pytest.mark.feature("swarm-stacked-claim-real-branch")
def test_a_branch_recorded_for_another_repository_is_never_compared(branches: Branches) -> None:
    work, dependency = tasks(branches)
    dependency["branch_repo"] = "github.com/foreign/work"
    assert not claimable("shared", work, dependency)
    assert branches.requests == []


@pytest.mark.feature("swarm-stacked-claim-real-branch")
def test_a_branch_map_for_another_repository_alone_publishes_nothing(branches: Branches) -> None:
    work, dependency = tasks(branches)
    dependency.pop("branch_repo")
    dependency["branch"] = ""
    dependency["repository_branches"] = {"github.com/foreign/work": "feature"}
    assert not claimable("shared", work, dependency)
    assert branches.requests == []


@dataclass
class Fleet:
    """A swarm of one repository beside a second one, on a host that holds no checkout of either."""

    branches: Branches
    slug: str
    bundle: str
    reads: list[str]


@pytest.fixture
def fleet(branches: Branches, monkeypatch: pytest.MonkeyPatch) -> Fleet:
    dependency_branches.registered_origins.cache_clear()
    found = Fleet(branches, Path(branches.repository).name, "github.com/fleet/bundle", [])

    def no_checkout(repository: str) -> str:
        return ""

    def connect() -> SimpleNamespace:
        return SimpleNamespace(redis="redis")

    def swarm_origin(redis_store: Any, slug: str) -> str:
        return branches.origin

    def hives(client: str) -> list[dict[str, Any]]:
        found.reads.append(client)
        return [
            {"repos": ["/checkouts/bundle", "github.com/Fleet/Bundle", "github.com/fleet/.github"]},
            {"repos": None},
        ]

    monkeypatch.setattr(stack, "origin_key", no_checkout)
    monkeypatch.setattr(store, "connect", connect)
    monkeypatch.setattr(engine_migration, "repo_origin", swarm_origin)
    monkeypatch.setattr(registry, "hives", hives)
    return found


def undeclared(fleet: Fleet, own: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    work, dependency = tasks(fleet.branches)
    work.pop("repositories")
    return {**work, **own}, dependency


IN_BUNDLE: list[dict[str, Any]] = [
    {"branch": "mine", "branch_repo": "https://github.com/fleet/bundle.git"},
    {"repository_branches": {"/checkouts/bundle": "mine"}},
    {"territory": ["bundle doctrine.yaml"]},
    {"territory": ["templates/", "Bundle/tests"]},
    {"issue_url": "https://github.com/fleet/bundle/issues/8"},
]


@pytest.mark.feature("swarm-stacked-start-same-repository")
@pytest.mark.parametrize("seam", ["shared", "tick", "ledger"])
@pytest.mark.parametrize("own", IN_BUNDLE)
def test_a_task_of_another_repository_waits_for_a_dependency_open_in_the_swarms(
    fleet: Fleet, seam: str, own: dict[str, Any]
) -> None:
    work, dependency = undeclared(fleet, own)
    assert not claimable(seam, work, dependency, fleet.slug)
    assert fleet.branches.requests == []


@pytest.mark.feature("swarm-stacked-start-same-repository")
@pytest.mark.parametrize("own", IN_BUNDLE)
def test_a_task_of_another_repository_starts_once_the_dependency_finished(fleet: Fleet, own: dict[str, Any]) -> None:
    work, dependency = undeclared(fleet, own)
    assert claimable("shared", work, {**dependency, "state": "done"}, fleet.slug)


@pytest.mark.feature("swarm-stacked-start-same-repository")
@pytest.mark.parametrize("own", IN_BUNDLE)
def test_two_tasks_of_one_other_repository_stack(fleet: Fleet, own: dict[str, Any]) -> None:
    work, dependency = undeclared(fleet, own)
    dependency["branch_repo"] = "git@github.com:fleet/bundle.git"
    fleet.branches.ahead = {"repos/fleet/bundle/compare/dev...feature": 1}
    assert claimable("shared", work, dependency, fleet.slug)


@pytest.mark.feature("swarm-stacked-start-same-repository")
@pytest.mark.parametrize("seam", ["shared", "tick", "ledger"])
def test_a_task_of_several_repositories_stacks_when_it_shares_one(fleet: Fleet, seam: str) -> None:
    own = {"repository_branches": {"/checkouts/bundle": "mine", fleet.branches.repository: "mine"}}
    work, dependency = undeclared(fleet, own)
    assert claimable(seam, work, dependency, fleet.slug)


@pytest.mark.feature("swarm-stacked-start-same-repository")
def test_a_dependency_of_several_repositories_is_compared_in_the_shared_one(fleet: Fleet) -> None:
    work, dependency = undeclared(fleet, {"branch_repo": fleet.branches.origin})
    dependency |= {"branch": "later", "branch_repo": fleet.bundle}
    dependency["repository_branches"] = {"/checkouts/bundle": "later", fleet.branches.repository: "feature"}
    assert claimable("shared", work, dependency, fleet.slug)
    assert fleet.branches.requests == list(fleet.branches.ahead)


@pytest.mark.feature("swarm-stacked-start-same-repository")
@pytest.mark.parametrize("territory", [[".github/workflows/test.yml"], ["scripts/swarm"], ["swarm merge queue"], [""]])
def test_a_territory_that_names_no_other_repository_keeps_the_swarms(fleet: Fleet, territory: list[str]) -> None:
    work, dependency = undeclared(fleet, {"territory": territory})
    assert claimable("shared", work, dependency, fleet.slug)


@pytest.mark.feature("swarm-stacked-start-same-repository")
def test_the_registered_repositories_are_read_once_in_a_window(fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dependency_branches, "time", SimpleNamespace(monotonic=lambda: 0.0))
    work, dependency = undeclared(fleet, {"territory": ["bundle doctrine.yaml"]})
    assert not claimable("shared", work, dependency, fleet.slug)
    assert not claimable("shared", work, dependency, fleet.slug)
    assert fleet.reads == ["redis"]


@pytest.mark.feature("swarm-stacked-start-same-repository")
def test_a_territory_nobody_can_place_keeps_the_dependent_waiting(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(client: str) -> list[dict[str, Any]]:
        raise OSError("down")

    monkeypatch.setattr(registry, "hives", unreadable)
    work, dependency = undeclared(fleet, {"territory": ["bundle doctrine.yaml"]})
    assert not claimable("shared", work, dependency, fleet.slug)


@pytest.mark.feature("swarm-stacked-start-same-repository")
def test_a_branch_mapped_to_another_repository_alone_is_no_branch_of_the_swarms(fleet: Fleet) -> None:
    work, dependency = undeclared(fleet, {})
    dependency.pop("branch_repo")
    dependency["repository_branches"] = {"/checkouts/bundle": "feature"}
    assert not claimable("shared", work, dependency, fleet.slug)
    assert fleet.branches.requests == []


@pytest.mark.feature("swarm-stacked-start-same-repository")
def test_the_fresh_check_fails_when_every_task_is_judged_by_the_swarms_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def swarms_own(task: dict[str, Any], home: str) -> tuple[str, ...]:
        return (home,)

    assert stacked_start_repository.same_repository_only() is True
    monkeypatch.setattr(dependency_branches, "own_origins", swarms_own)
    assert stacked_start_repository.same_repository_only() is False


@pytest.mark.feature("swarm-stacked-claim-real-branch")
def test_the_swarm_origin_is_read_again_once_the_comparison_window_passes(
    branches: Branches, monkeypatch: pytest.MonkeyPatch
) -> None:
    work, dependency = tasks(branches)
    work.pop("repositories")
    slug = Path(branches.repository).name
    seen: list[str] = []
    clock = [0.0]

    def origin(redis_store: Any, requested: str) -> str:
        seen.append(requested)
        return branches.origin

    monkeypatch.setattr(store, "connect", lambda: None)
    monkeypatch.setattr(engine_migration, "repo_origin", origin)
    monkeypatch.setattr(dependency_branches, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    assert claimable("shared", work, dependency, slug)
    assert claimable("shared", work, dependency, slug)
    clock[0] = 31.0
    assert claimable("shared", work, dependency, slug)
    assert seen == [slug, slug]


@pytest.mark.feature("swarm-stacked-claim-real-branch")
def test_an_empty_swarm_name_resolves_no_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    dependency_branches.default_origin.cache_clear()
    monkeypatch.setattr(store, "connect", lambda: pytest.fail("an empty swarm name reads no swarm store"))
    assert dependency_branches.default_origin("", 0) == ""


@pytest.mark.feature("swarm-stacked-claim-real-branch")
@pytest.mark.parametrize("error", [OSError("down"), ValueError("bad origin"), store.SwarmError("missing")])
def test_an_unreadable_swarm_origin_resolves_no_origin(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    dependency_branches.default_origin.cache_clear()

    def unreadable() -> None:
        raise error

    monkeypatch.setattr(store, "connect", unreadable)
    assert dependency_branches.default_origin("sw", 0) == ""


def test_commits_ahead_reads_author_times_in_exact_milliseconds(monkeypatch: pytest.MonkeyPatch) -> None:
    dependency_branches.commits_ahead.cache_clear()

    def read(caller: str, args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        body = {"commits": [{"commit": {"author": {"date": "2026-01-01T00:00:00+00:00"}}}]}
        return subprocess.CompletedProcess(args, 0, json.dumps(body), "")

    monkeypatch.setattr(github_reads, "rest", read)
    expected = int(datetime.fromisoformat("2026-01-01T00:00:00+00:00").timestamp() * 1000)
    assert dependency_branches.commits_ahead("github.com/fleet/ms-test", "branch", 0) == (expected,)


def test_delivery_falls_back_to_the_swarms_origin_with_no_recorded_repository() -> None:
    task = {"branch": "work"}
    assert dependency_branches.delivery(task, "origin-key", "own-branch") == ("origin-key", "work")
