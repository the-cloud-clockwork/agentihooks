import io
import json
import threading
import zipfile
from collections.abc import Callable, Sequence
from concurrent.futures import wait
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
import requests

from scripts import github_app
from scripts.ci_lab import manifests, scheduler
from scripts.ci_lab.digests import Toolchain
from scripts.ci_lab.manifests import Actions, Fetcher
from scripts.ci_lab.objects import LocalObjects, manifest_folder
from scripts.ci_lab.units import Priority
from scripts.ci_lab.webhooks import HeadEvent
from scripts.dep_manifest import _git
from tests.ci_lab.test_manifests import GATE_RUNS_PATH, WAIT_S, Clock, finished
from tests.ci_lab.test_scheduler import (
    ACTOR,
    DELIVERY,
    FIRST_TEST,
    HEAD_A,
    HEAD_B,
    REPO,
    SLUG,
    STORED_MANIFEST,
    Fetches,
    Port,
    Run,
    _suite,
    packed_file,
    plan,
    unit,
)
from tests.ci_lab.test_scheduler import lab as _lab
from tests.ci_lab.test_scheduler import staticless as _staticless

lab = _lab
staticless = _staticless


def _listed(commit: str) -> dict[str, Any]:
    source = {"id": 1, "head_sha": commit, "head_branch": "dev", "repository_id": 1, "head_repository_id": 1}
    return {"artifacts": [{"id": 2, "expired": False, "workflow_run": source}]}


@pytest.mark.feature("lab-dev-manifest-fetch")
def test_stored_manifests_fetch_a_newest_commit_stored_nowhere_and_keep_it_by_repository_and_commit(
    tmp_path: Path,
) -> None:
    objects = LocalObjects(tmp_path / "objects")
    objects.write_once(f"{manifest_folder(SLUG)}older.json", packed_file(STORED_MANIFEST, "older"))
    fetches = Fetches({"newer": packed_file(STORED_MANIFEST, "newer")})
    stored = scheduler.StoredManifests(objects, fetches)
    assert stored(REPO, ["head", "newer", "older"]) == {**STORED_MANIFEST, "commit": "newer"}
    assert fetches.asked == [(SLUG, ["head", "newer"])]
    folder = "lab/manifests/the-cloud-clockwork--agentihooks/"
    assert objects.keys("lab/") == [f"{folder}newer.json", f"{folder}older.json"]
    assert objects.read(f"{folder}newer.json") == packed_file(STORED_MANIFEST, "newer")
    assert stored(REPO, ["newer", "older"]) == {**STORED_MANIFEST, "commit": "newer"}
    assert stored(REPO, ["older"]) == {**STORED_MANIFEST, "commit": "older"}
    assert fetches.asked == [(SLUG, ["head", "newer"])]


@pytest.mark.feature("lab-manifest-one-search")
@pytest.mark.parametrize(("pass_s", "kept"), [(60.0, True), (304.0, False)], ids=["kept", "stored"])
def test_a_base_whose_nearest_manifest_lies_hundreds_of_commits_behind_is_held_for_one_search(
    tmp_path: Path, pass_s: float, kept: bool
) -> None:
    objects = LocalObjects(tmp_path / "objects")
    commits = [f"commit-{index}" for index in range(300)]
    file = packed_file(STORED_MANIFEST, commits[-1])
    if not kept:
        objects.write_once(f"{manifest_folder(SLUG)}{commits[-1]}.json", file)
    release = threading.Event()
    asked: list[tuple[str, list[str]]] = []

    def search(slug: str, ahead: Sequence[str]) -> tuple[str, bytes] | None:
        asked.append((slug, list(ahead)))
        release.wait(WAIT_S)
        return (commits[-1], file) if kept else None

    clock = Clock()
    background = manifests.Background(search, clock=clock)
    stored = scheduler.StoredManifests(objects, background)
    for _ in range(2):
        with pytest.raises(manifests.FetchPending, match=f"^{SLUG} manifest of commit-0 is still fetching$"):
            stored(REPO, commits)
    release.set()
    finished(background.fetches)
    clock.now += pass_s
    for _ in range(2):
        assert stored(REPO, commits) == {**STORED_MANIFEST, "commit": commits[-1]}
    assert asked == [(SLUG, commits if kept else commits[:-1])]
    assert objects.keys("lab/") == [f"{manifest_folder(SLUG)}{commits[-1]}.json"]


@pytest.mark.feature("lab-manifest-one-search")
@pytest.mark.parametrize("kept", [True, False], ids=["found", "none nearer"])
def test_a_newer_base_joins_the_search_of_the_base_before_it_until_that_search_is_old(
    tmp_path: Path, kept: bool
) -> None:
    objects = LocalObjects(tmp_path / "objects")
    objects.write_once(f"{manifest_folder(SLUG)}older.json", packed_file(STORED_MANIFEST, "older"))
    release = threading.Event()
    asked: list[list[str]] = []

    def search(slug: str, ahead: Sequence[str]) -> tuple[str, bytes] | None:
        asked.append(list(ahead))
        release.wait(WAIT_S)
        return ("first", packed_file(STORED_MANIFEST, "first")) if kept else None

    clock = Clock()
    background = manifests.Background(search, clock=clock)
    stored = scheduler.StoredManifests(objects, background)
    for commits in (["first", "older"], ["second", "first", "older"], ["third", "second", "first", "older"]):
        with pytest.raises(manifests.FetchPending, match=f"^{SLUG} manifest of first is still fetching$"):
            stored(REPO, commits)
        clock.now += 40.0
    release.set()
    finished(background.fetches)
    found = {**STORED_MANIFEST, "commit": "first" if kept else "older"}
    assert stored(REPO, ["fourth", "third", "second", "first", "older"]) == found
    assert asked == [["first"]]
    clock.now = manifests.JOIN_S
    release.clear()
    with pytest.raises(manifests.FetchPending, match=f"^{SLUG} manifest of fifth is still fetching$"):
        stored(REPO, ["fifth", "fourth", "third", "second", "first", "older"])
    clock.now += manifests.JOIN_S
    with pytest.raises(manifests.FetchPending, match=f"^{SLUG} manifest of sixth is still fetching$"):
        stored(REPO, ["sixth", "fifth", "fourth", "third", "second", "first", "older"])
    release.set()


@pytest.mark.feature("lab-manifest-one-search")
@pytest.mark.parametrize("error", [manifests.FetchRefused("refused"), manifests.FetchUnanswered("unanswered")])
def test_a_search_github_does_not_answer_leaves_the_nearest_stored_manifest(
    tmp_path: Path, error: manifests.FetchRefused
) -> None:
    objects = LocalObjects(tmp_path / "objects")
    objects.write_once(f"{manifest_folder(SLUG)}older.json", packed_file(STORED_MANIFEST, "older"))
    stored = scheduler.StoredManifests(objects, Mock(side_effect=error))
    assert stored(REPO, ["head", "older"]) == {**STORED_MANIFEST, "commit": "older"}
    with pytest.raises(type(error), match=f"^{error}$"):
        stored(REPO, ["head"])


@pytest.mark.feature("lab-manifest-one-search")
def test_a_found_manifest_gives_way_to_a_nearer_one_stored_since(tmp_path: Path) -> None:
    objects = LocalObjects(tmp_path / "objects")
    search = Mock(return_value=("older", packed_file(STORED_MANIFEST, "older")))
    stored = scheduler.StoredManifests(objects, search)
    assert stored(REPO, ["head", "newer", "older"]) == {**STORED_MANIFEST, "commit": "older"}
    objects.write_once(f"{manifest_folder(SLUG)}newer.json", packed_file(STORED_MANIFEST, "newer"))
    assert stored(REPO, ["head", "newer", "older"]) == {**STORED_MANIFEST, "commit": "newer"}


@pytest.mark.feature("lab-manifest-one-search")
@pytest.mark.parametrize("walks", [False, True])
def test_the_registered_check_fails_once_the_lab_asks_one_commit_per_pass(
    monkeypatch: pytest.MonkeyPatch, walks: bool
) -> None:
    from scripts.feature_checks import lab_manifest_search
    from scripts.swarm import fresh_proof

    searched = manifests.Background.__call__

    def walk(background: manifests.Background, slug: str, commits: Sequence[str]) -> tuple[str, bytes] | None:
        found = (searched(background, slug, [commit]) for commit in commits)
        return next((answer for answer in found if answer is not None), None)

    if walks:
        monkeypatch.setattr(manifests.Background, "__call__", walk)
    assert fresh_proof.CHECKS["lab-manifest-one-search"] is lab_manifest_search.held_once
    assert lab_manifest_search.held_once() is not walks


@pytest.mark.feature("lab-dev-manifest-fetch")
@pytest.mark.usefixtures("staticless")
def test_a_head_that_needs_test_units_expands_on_the_manifest_stored_from_its_base_dev_push_run(
    tmp_path: Path,
) -> None:
    suite = _suite(tmp_path, DELIVERY["lab"])
    objects = LocalObjects(tmp_path / "objects")
    fetches = Fetches({suite.base: packed_file(STORED_MANIFEST, suite.base)})
    node = tmp_path / "node"
    _git(tmp_path, "init", "-q", "--bare", str(node))
    toolchain = Toolchain("3.12", {}, "", "", "image", {})
    port = Port()
    stored = scheduler.StoredManifests(objects, fetches)
    expander = scheduler.MirrorExpander(node, tmp_path / "stores", toolchain, stored, port.verdicts)
    found = expander.expand(suite.request(Priority.PROMOTION))
    assert [batch.members for batch in found.gates["unit"]] == [(FIRST_TEST,), ("tests/test_beta.py",)]
    assert found.manifest == suite.base
    slug = str(suite.repo).removeprefix("/")
    chain = _git(suite.repo, "rev-list", "--first-parent", suite.base).split()
    assert fetches.asked == [(slug, chain)]
    assert objects.read(f"{manifest_folder(slug)}{suite.base}.json") == packed_file(STORED_MANIFEST, suite.base)


@pytest.mark.feature("lab-manifest-fetch-holds-head")
@pytest.mark.usefixtures("staticless")
def test_a_head_whose_manifest_fetch_times_out_waits_out_its_window_again_and_a_later_pass_grades_it(
    lab: Callable[..., Run], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    suite = _suite(tmp_path, DELIVERY["lab"])
    packed = packed_file(STORED_MANIFEST, suite.base)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as written:
        written.writestr("packed.json", packed)
    get = Mock(
        side_effect=[
            requests.ReadTimeout("read timed out"),
            Mock(status_code=200, json=Mock(return_value={"workflow_runs": []})),
            Mock(status_code=200, json=Mock(return_value=_listed(suite.base))),
            Mock(status_code=200, content=archive.getvalue()),
        ]
    )
    monkeypatch.setattr(requests, "get", get)
    run = lab({}, quiet_ms=30_000)
    token = Mock(get_token=Mock(return_value="fixture"))
    stored = scheduler.StoredManifests(run.lab.objects, Fetcher(lambda repo: Actions(repo, token)).nearest)
    node = tmp_path / "node"
    _git(tmp_path, "init", "-q", "--bare", str(node))
    toolchain = Toolchain("3.12", {}, "", "", "image", {})
    expander = scheduler.MirrorExpander(node, tmp_path / "stores", toolchain, stored, Port().verdicts)
    monkeypatch.setattr(run.lab.expander, "expand", expander.expand)
    event = HeadEvent("push", suite.remote, suite.head, suite.base, ACTOR, "pushed")
    run.lab.inbox.pending.append(scheduler.Head(event, "dev"))
    assert run.tick(1000) == [f"received {suite.head} on dev"]
    runs = GATE_RUNS_PATH
    assert run.tick(31_000) == [f"holding {suite.head}: GET {runs} failed: read timed out"]
    assert run.tick(60_999) == []
    assert get.call_count == 1
    assert run.tick(61_000)[0].startswith("grading ")
    assert run.grade(suite.head).base == suite.base
    slug = str(suite.repo).removeprefix("/")
    assert run.lab.objects.read(f"{manifest_folder(slug)}{suite.base}.json") == packed
    assert get.call_count == 4


@pytest.mark.feature("lab-token-mint-status")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize(("status", "held"), [(None, True), (403, False), (499, False), (500, True), (599, True)])
def test_manifest_token_mint_failures_hold_only_transient_heads_and_grade_after_recovery(
    lab: Callable[..., Run], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int | None, held: bool
) -> None:
    suite = _suite(tmp_path, DELIVERY["lab"])
    packed = packed_file(STORED_MANIFEST, suite.base)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as written:
        written.writestr("packed.json", packed)
    get = Mock(
        side_effect=[
            Mock(status_code=200, json=Mock(return_value={"workflow_runs": []})),
            Mock(status_code=200, json=Mock(return_value=_listed(suite.base))),
            Mock(status_code=200, content=archive.getvalue()),
        ]
    )
    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setenv("GITHUB_APP_ID", "123")
    monkeypatch.setenv("GITHUB_APP_INSTALLATION_ID", "456")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", "fixture")
    monkeypatch.setattr(github_app.jwt, "encode", Mock(return_value="signed"))
    refused = Mock(status_code=status, headers={}, text="")
    failed = requests.ReadTimeout("mint timed out") if status is None else refused
    granted = Mock(
        status_code=201,
        json=Mock(
            return_value={
                "token": "fixture",
                "expires_at": "2099-01-01T00:00:00Z",
                "repositories": [{"full_name": "example/repo"}],
                "permissions": {"actions": "read"},
            }
        ),
    )
    mint = Mock(side_effect=[failed, failed, granted])
    monkeypatch.setattr(requests, "post", mint)
    run = lab({}, quiet_ms=30_000)
    token = github_app.GitHubAppAuth("github.com/example/repo", permissions={"actions": "read"})
    stored = scheduler.StoredManifests(run.lab.objects, Fetcher(lambda repo: Actions(repo, token)).nearest)
    node = tmp_path / "node"
    _git(tmp_path, "init", "-q", "--bare", str(node))
    toolchain = Toolchain("3.12", {}, "", "", "image", {})
    expander = scheduler.MirrorExpander(node, tmp_path / "stores", toolchain, stored, Port().verdicts)
    monkeypatch.setattr(run.lab.expander, "expand", expander.expand)
    event = HeadEvent("push", suite.remote, suite.head, suite.base, ACTOR, "pushed")
    run.lab.inbox.pending.append(scheduler.Head(event, "dev"))
    assert run.tick(1000) == [f"received {suite.head} on dev"]
    original = {name: json.loads(raw) for name, raw in run.lab.client.hgetall(scheduler.WAITING).items()}
    runs = GATE_RUNS_PATH
    refusal = f"GitHub App cannot supply scoped actions read credentials: GitHub answered {status}"
    failure = "failed: mint timed out" if status is None else f"token mint failed: {refusal}"
    verb = "holding" if held else "cannot expand"
    assert run.tick(31_000) == [f"{verb} {suite.head}: GET {runs} {failure}"]
    get.assert_not_called()
    assert mint.call_count == 1
    assert run.grades() == []
    if not held:
        assert run.lab.client.hgetall(scheduler.WAITING) == {}
        assert run.tick(61_000) == []
        assert mint.call_count == 1
    else:
        for when, fetches in ((31_000, 1), (61_000, 2)):
            waiting = {name: json.loads(raw) for name, raw in run.lab.client.hgetall(scheduler.WAITING).items()}
            assert waiting == {
                name: {**value, "since": when, "unanswered": fetches} for name, value in original.items()
            }
            assert run.tick(when + 29_999) == []
            assert mint.call_count == (1 if when == 31_000 else 2)
            if when == 31_000:
                assert run.tick(61_000) == [f"holding {suite.head}: GET {runs} {failure}"]
        assert run.tick(91_000)[0].startswith("grading ")
        assert run.grade(suite.head).base == suite.base
        assert run.lab.client.hgetall(scheduler.WAITING) == {}
        slug = str(suite.repo).removeprefix("/")
        assert run.lab.objects.read(f"{manifest_folder(slug)}{suite.base}.json") == packed
        assert mint.call_count == 3
        assert get.call_count == 3


@pytest.mark.wall_clock
@pytest.mark.feature("lab-manifest-fetch-off-pass")
@pytest.mark.usefixtures("staticless")
def test_a_pass_reaps_leases_and_advances_grades_while_a_manifest_fetch_github_never_answers(
    lab: Callable[..., Run], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    suite = _suite(tmp_path, DELIVERY["lab"])
    answered = threading.Event()

    def never_answers(fetcher: Fetcher, slug: str, commits: Sequence[str]) -> tuple[str, bytes] | None:
        answered.wait(2 * manifests.TIMEOUT)
        return commits[0], packed_file(STORED_MANIFEST, commits[0])

    monkeypatch.setattr(Fetcher, "nearest", never_answers)
    lost, done = unit(1), unit(2)
    run = lab({HEAD_A: plan({"lint": (lost,)}), HEAD_B: plan({"lint": (done,)})})
    run.push(HEAD_A, lane="lost")
    run.push(HEAD_B, lane="done")
    run.tick(1000)
    grants = {grant.unit: grant for grant in run.lease(slots=2, ttl_ms=100)}
    run.finish(grants[done], "passed", {})
    node = tmp_path / "node"
    _git(tmp_path, "init", "-q", "--bare", str(node))
    toolchain = Toolchain("3.12", {}, "", "", "image", {})
    stored = scheduler.StoredManifests(run.lab.objects)
    expander = scheduler.MirrorExpander(node, tmp_path / "stores", toolchain, stored, Port().verdicts)
    monkeypatch.setattr(run.lab.expander, "expand", expander.expand)
    event = HeadEvent("push", suite.remote, suite.head, suite.base, ACTOR, "pushed")
    run.lab.inbox.pending.append(scheduler.Head(event, "dev"))
    passes: list[list[str]] = []
    ticking = threading.Thread(target=lambda: passes.append(run.tick(1100)), daemon=True)
    ticking.start()
    ticking.join(manifests.TIMEOUT)
    stalled = ticking.is_alive()
    answered.set()
    ticking.join()
    assert not stalled
    [actions] = passes
    slug = str(suite.repo).removeprefix("/")
    assert f"holding {suite.head}: {slug} manifest of {suite.base} is still fetching" in actions
    assert f"reaped {grants[lost].job} pending" in actions
    assert f"completed {run.grade(HEAD_B).run} success" in actions
    assert isinstance(stored.fetch, manifests.Background)
    wait([future for _, future in stored.fetch.fetches.values()])
    assert run.tick(1200)[0].startswith("grading ")
    assert run.grade(suite.head).base == suite.base
