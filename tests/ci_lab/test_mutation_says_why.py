"""Tests for the reason the lab logs when it grades an agent branch without mutation units, and for a late manifest."""

import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.ci_lab import manifests, mutation_build, scheduler
from scripts.ci_lab.manifests import Fetcher, FetchPending, FetchRefused, FetchUnanswered
from scripts.ci_lab.objects import LocalObjects, manifest_folder
from scripts.ci_lab.units import Priority
from tests.ci_lab import test_scheduler as fixtures
from tests.ci_lab.test_manifest_cache import _expander, _stored
from tests.ci_lab.test_manifests import COMMIT, GATE_RUNS_PATH, OTHER, FakeGitHub, archive, packed, zipped
from tests.ci_lab.test_mutation_build import _settled
from tests.ci_lab.test_mutation_build import untimed as untimed
from tests.ci_lab.test_scheduler import staticless as staticless
from tests.ci_lab.test_scheduler_pull_mutation import COVERED, TRACED

KEPT_PATH = "actions/artifacts?name=dep-manifest-packed&per_page=100"
RUN = 7
ARTIFACT = 9
REPOSITORY = 1
STALL_S = 20.0


def kept(number: int, run: int, commit: str, **changed: Any) -> dict[str, Any]:
    """Return a listing entry of a packed manifest a dev run started on the commit kept."""
    source = {"id": run, "head_sha": commit, "head_branch": "dev"}
    source |= {"repository_id": REPOSITORY, "head_repository_id": REPOSITORY}
    expired = changed.pop("expired", False)
    return {"id": number, "expired": expired, "workflow_run": {**source, **changed}}


@dataclass
class Actions:
    """A repository's Actions API that keeps the packed manifest of the named commits, answering once released."""

    commits: tuple[str, ...] = ()
    error: Exception | None = None
    released: threading.Event = field(default_factory=threading.Event)

    def json(self, path: str) -> dict[str, Any]:
        """Return the listing of a path, waiting for the release first."""
        self.released.wait(STALL_S)
        if self.error is not None:
            raise self.error
        if path == KEPT_PATH:
            return {"artifacts": [kept(ARTIFACT, RUN, commit) for commit in self.commits]}
        return {"workflow_runs": []}

    def archive(self, _path: str) -> bytes | None:
        """Return the archive of the first named commit's manifest."""
        return archive({"packed.json": fixtures.packed_file(fixtures.SUITE_MANIFEST, self.commits[0])})


@pytest.fixture
def beside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, untimed: None
) -> Callable[[Actions], scheduler.MirrorExpander]:
    """Return a maker of the service's expander over an empty store and a given Actions API."""

    def made(actions: Actions) -> scheduler.MirrorExpander:
        monkeypatch.setattr(manifests, "GitHubAppAuth", Mock())
        monkeypatch.setattr(manifests.Actions, "json", lambda _self, path: actions.json(path))
        monkeypatch.setattr(manifests.Actions, "archive", lambda _self, path: actions.archive(path))
        expander = _expander(tmp_path, scheduler.StoredManifests(LocalObjects(tmp_path / "empty")))
        expander.builds = mutation_build.Builds(beside=True)
        return expander

    return made


def _prepared(expander: scheduler.MirrorExpander, request: Any) -> scheduler.Plan:
    with pytest.raises(mutation_build.Preparing):
        expander.expand(request)
    _settled(expander.builds)
    return expander.expand(request)


@pytest.mark.feature("lab-mutation-names-cause")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize(
    ("error", "limit_s", "cause"),
    [
        (None, STALL_S, "ValueError: no dependency manifest at or before {base}"),
        (FetchRefused("GET runs answered 403"), STALL_S, "FetchRefused: GET runs answered 403"),
        (FetchUnanswered("GET runs answered 502"), STALL_S, "FetchUnanswered: GET runs answered 502"),
        (FetchPending("held"), 0.0, "FetchPending: {slug} manifest search still runs after 0 s"),
    ],
    ids=["absent", "refused", "unanswered", "running"],
)
def test_a_head_graded_without_mutation_units_for_want_of_a_manifest_is_logged_with_its_base_and_the_cause(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    beside: Callable[[Actions], scheduler.MirrorExpander],
    error: Exception | None,
    limit_s: float,
    cause: str,
) -> None:
    monkeypatch.setattr(manifests, "SEARCH_WAIT_S", limit_s, raising=False)
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    actions = Actions(error=error)
    if limit_s:
        actions.released.set()
    try:
        found = _prepared(beside(actions), suite.request(Priority.PULL_REQUEST))
    finally:
        actions.released.set()
    assert found == scheduler.frame(Priority.PULL_REQUEST, fixtures._tree(suite, suite.head), suite.base, {})
    named = cause.format(base=suite.base, slug=str(suite.repo).removeprefix("/"))
    assert capsys.readouterr().out == f"no mutation units for {suite.head} against {suite.base}: {named}\n"


@pytest.mark.feature("lab-mutation-names-cause")
@pytest.mark.usefixtures("staticless")
def test_a_head_whose_manifest_is_still_fetched_gets_its_mutation_units_once_the_fetch_ends(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], beside: Callable[[Actions], scheduler.MirrorExpander]
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    request = suite.request(Priority.PULL_REQUEST)
    actions = Actions((suite.base,))
    expander = beside(actions)
    with pytest.raises(mutation_build.Preparing):
        expander.expand(request)
    with pytest.raises(mutation_build.Preparing):
        expander.builds.wait(request)
    actions.released.set()
    _settled(expander.builds)
    found = expander.expand(request)
    mutation = fixtures._mutation_gates(suite, suite.head, {"scripts/alpha.py": [6]}, TRACED, COVERED)
    assert {job: found.gates.get(job) for job in mutation} == mutation
    assert capsys.readouterr().out == ""


@pytest.mark.feature("lab-mutation-names-cause")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("plant", [False, True])
def test_a_head_whose_mutation_units_fail_to_build_in_the_pass_is_logged_with_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], plant: bool
) -> None:
    monkeypatch.setattr(scheduler.MirrorExpander, "_mutation", Mock(side_effect=KeyError("units")))
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    request = replace(suite.request(Priority.PULL_REQUEST), plant=plant)
    found = fixtures.Port(fixtures.SUITE_MANIFEST).expander(tmp_path).expand(request)
    assert not found.gates.get("mutation")
    assert capsys.readouterr().out == f"no mutation units for {suite.head} against {suite.base}: KeyError: 'units'\n"


@pytest.mark.feature("lab-mutation-names-cause")
@pytest.mark.usefixtures("staticless", "untimed")
def test_a_head_whose_mutation_units_fail_to_build_beside_the_pass_is_logged_with_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    failed = subprocess.CalledProcessError(1, ["python"])
    monkeypatch.setattr(mutation_build, "units_apart", Mock(side_effect=failed))
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    expander = _expander(tmp_path, scheduler.StoredManifests(_stored(tmp_path, suite)))
    expander.builds = mutation_build.Builds(beside=True)
    assert not _prepared(expander, suite.request(Priority.PULL_REQUEST)).gates.get("mutation")
    line = f"no mutation units for {suite.head} against {suite.base}: CalledProcessError: {failed}\n"
    assert capsys.readouterr().out == line


@pytest.mark.feature("lab-mutation-names-cause")
@pytest.mark.parametrize("error", [None, FetchRefused("refused"), FetchPending("running")])
def test_a_stored_manifest_answers_when_the_search_finds_no_nearer_one(tmp_path: Path, error: Exception | None) -> None:
    objects = LocalObjects(tmp_path / "objects")
    folder = manifest_folder(fixtures.SLUG)
    objects.write_once(f"{folder}older.json", b"older")
    search = Mock(return_value=None, side_effect=error)
    stored = scheduler.StoredManifests(objects, fixtures.unfetched, search=search)
    assert stored.packed(fixtures.REPO, ["head", "newer", "older", "oldest"]) == (b"older", [])
    search.assert_called_once_with(fixtures.SLUG, ["head", "newer"])
    assert stored.packed(fixtures.REPO, ["older", "oldest"]) == (b"older", [])
    search.assert_called_once()


@pytest.mark.feature("lab-mutation-names-cause")
def test_a_nearer_manifest_the_search_finds_is_used_and_stored(tmp_path: Path) -> None:
    objects = LocalObjects(tmp_path / "objects")
    folder = manifest_folder(fixtures.SLUG)
    objects.write_once(f"{folder}older.json", b"older")
    search = Mock(return_value=("newer", b"newer"))
    stored = scheduler.StoredManifests(objects, fixtures.unfetched, search=search)
    assert stored.packed(fixtures.REPO, ["head", "newer", "older"]) == (b"newer", [])
    assert objects.read(f"{folder}newer.json") == b"newer"


def _github(entries: list[dict[str, Any]], runs: list[dict[str, Any]], archives: dict[int, bytes | None]) -> FakeGitHub:
    listings = {KEPT_PATH: {"artifacts": entries}, GATE_RUNS_PATH: {"workflow_runs": runs}}
    return FakeGitHub(listings, {zipped(number): data for number, data in archives.items()})


@pytest.mark.feature("lab-mutation-names-cause")
def test_the_search_reaches_the_nearest_manifest_hundreds_of_commits_back_with_two_listings_and_one_archive() -> None:
    chain = [*(f"{index:040x}" for index in range(300)), COMMIT, OTHER]
    entries = [kept(8, 6, OTHER), kept(9, 7, "e" * 40)]
    runs = [{"id": 7, "head_sha": "e" * 40, "display_title": f"Tests of {COMMIT} since {'f' * 40}"}]
    fake = _github(entries, runs, {9: archive({"packed.json": packed(COMMIT)})})
    assert Fetcher(lambda _: fake).nearest("example/repo", chain) == (COMMIT, packed(COMMIT))
    assert sorted(fake.asked) == sorted([KEPT_PATH, GATE_RUNS_PATH, zipped(9)])


@pytest.mark.feature("lab-mutation-names-cause")
@pytest.mark.parametrize(
    "entry",
    [
        kept(9, 7, COMMIT, expired=True),
        kept(9, 7, COMMIT, head_branch="feature"),
        kept(9, 7, COMMIT, head_repository_id=2),
        kept(9, 7, "e" * 40),
    ],
    ids=["expired", "branch", "fork", "off-the-chain"],
)
def test_the_search_never_downloads_an_artifact_no_dev_commit_of_the_chain_kept(entry: dict[str, Any]) -> None:
    fake = _github([entry], [], {})
    assert Fetcher(lambda _: fake).nearest("example/repo", [COMMIT, OTHER]) is None
    assert zipped(9) not in fake.asked


@pytest.mark.feature("lab-mutation-names-cause")
def test_the_search_passes_a_gone_archive_and_one_recorded_for_another_commit_to_the_next() -> None:
    entries = [kept(9, 7, COMMIT), kept(10, 8, COMMIT), kept(11, 6, OTHER)]
    archives = {9: None, 10: archive({"packed.json": packed("e" * 40)}), 11: archive({"packed.json": packed(OTHER)})}
    fake = _github(entries, [], archives)
    assert Fetcher(lambda _: fake).nearest("example/repo", [COMMIT, OTHER]) == (OTHER, packed(OTHER))


@pytest.mark.feature("lab-mutation-names-cause")
@pytest.mark.parametrize("fault", ["", "silent", "late manifest dropped"])
def test_the_registered_check_fails_once_a_cause_is_not_logged_or_a_late_manifest_gives_no_units(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import lab_mutation_cause
    from scripts.swarm import fresh_proof

    if fault == "silent":
        monkeypatch.setattr(scheduler, "_unmutated", lambda _request, _error: {})
    if fault == "late manifest dropped":
        monkeypatch.setattr(scheduler, "packed", lambda *_: None)
    assert fresh_proof.CHECKS["lab-mutation-names-cause"] is lab_mutation_cause.named
    assert lab_mutation_cause.named() is not bool(fault)
