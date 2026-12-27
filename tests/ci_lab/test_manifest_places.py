"""Tests for the place of the stored test record the lab keeps between the mutation preparations of one base."""

from collections.abc import Sequence
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.ci_lab import manifest_cache, mutation_build, scheduler
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.manifests import FRESH_S, FetchPending, FetchRefused, FetchUnanswered
from scripts.ci_lab.objects import LocalObjects, manifest_folder
from scripts.ci_lab.units import Priority
from tests.ci_lab import test_scheduler as fixtures
from tests.ci_lab.test_manifest_cache import _expander
from tests.ci_lab.test_manifests import Clock
from tests.ci_lab.test_mutation_build import _settled
from tests.ci_lab.test_scheduler import REPO, SLUG, SUITE_MANIFEST, packed_file, unfetched
from tests.ci_lab.test_scheduler import staticless as staticless

FOLDER = manifest_folder(SLUG)
CHAIN = ["base", "newer", "older", "oldest"]


def _objects(tmp_path: Path, *commits: str) -> LocalObjects:
    objects = LocalObjects(tmp_path / "objects", durable=False)
    for commit in commits:
        objects.write_once(f"{FOLDER}{commit}.json", commit.encode())
    return objects


@pytest.mark.feature("lab-manifest-place-kept")
@pytest.mark.usefixtures("staticless")
def test_two_preparations_of_one_base_search_the_record_once_and_prepare_the_units_of_a_fresh_search(
    tmp_path: Path,
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    objects = LocalObjects(tmp_path / "objects")
    record = packed_file(SUITE_MANIFEST, suite.seed)
    objects.write_once(f"{manifest_folder(str(suite.repo).removeprefix('/'))}{suite.seed}.json", record)
    fixtures._git(suite.repo, "switch", "-q", "-c", "agent", suite.base)
    second = fixtures._commit(suite.repo, {"scripts/alpha.py": fixtures.ALPHA.replace("return 2", "return 7")})
    requests = [suite.request(Priority.PULL_REQUEST), suite.request(Priority.PULL_REQUEST, second)]

    def prepared(name: str, search: Mock, asked: Sequence[GradeRequest]) -> list[scheduler.Plan]:
        (tmp_path / name).mkdir()
        expander = _expander(tmp_path / name, scheduler.StoredManifests(objects, unfetched, search=search))
        expander.builds = mutation_build.Builds(beside=True)
        plans: list[scheduler.Plan] = []
        for request in asked:
            with pytest.raises(mutation_build.Preparing):
                expander.expand(request)
            _settled(expander.builds)
            plans.append(expander.expand(request))
        return plans

    fresh = [prepared(f"fresh-{index}", Mock(return_value=None), [each])[0] for index, each in enumerate(requests)]
    search = Mock(return_value=None)
    assert prepared("shared", search, requests) == fresh
    assert all(plan.gates["mutation"] for plan in fresh)
    search.assert_called_once()


@pytest.mark.feature("lab-manifest-place-kept")
def test_a_later_base_shares_the_place_found_for_the_base_before_it_and_an_earlier_one_searches(
    tmp_path: Path,
) -> None:
    search = Mock(return_value=None)
    stored = scheduler.StoredManifests(_objects(tmp_path, "older"), unfetched, search=search)
    assert stored.packed(REPO, CHAIN) == (b"older", [])
    assert stored.packed(REPO, ["later", *CHAIN]) == (b"older", [])
    search.assert_called_once_with(SLUG, ["base", "newer"])
    assert stored.packed(REPO, CHAIN[1:]) == (b"older", [])
    assert search.call_args.args == (SLUG, ["newer"])
    assert search.call_count == 2


@pytest.mark.feature("lab-manifest-place-kept")
def test_the_place_of_one_repository_never_answers_another(tmp_path: Path) -> None:
    objects = _objects(tmp_path, "older")
    objects.write_once(f"{manifest_folder('other/repo')}oldest.json", b"other")
    stored = scheduler.StoredManifests(objects, unfetched, search=unfetched)
    assert stored.packed(REPO, CHAIN) == (b"older", [])
    assert stored.packed("other/repo", CHAIN) == (b"other", [])


@pytest.mark.feature("lab-manifest-place-kept")
def test_a_newer_record_only_github_holds_is_taken_once_the_window_ends(tmp_path: Path) -> None:
    clock = Clock()
    search = Mock(return_value=None)
    places = manifest_cache.RecordPlaces(clock=clock)
    stored = scheduler.StoredManifests(_objects(tmp_path, "older"), unfetched, search=search, places=places)
    assert stored.packed(REPO, CHAIN) == (b"older", [])
    search.return_value = ("newer", b"newer")
    clock.now += FRESH_S - 1
    assert stored.packed(REPO, CHAIN) == (b"older", [])
    clock.now += 1
    assert stored.packed(REPO, CHAIN) == (b"newer", [])
    assert search.call_count == 2


@pytest.mark.feature("lab-manifest-place-kept")
def test_a_newer_record_the_pass_stores_is_taken_at_once(tmp_path: Path) -> None:
    fetch = Mock(return_value=("newer", packed_file(SUITE_MANIFEST, "newer")))
    stored = scheduler.StoredManifests(_objects(tmp_path, "older"), fetch, search=unfetched)
    assert stored.packed(REPO, CHAIN) == (b"older", [])
    assert stored(REPO, CHAIN) == {**SUITE_MANIFEST, "commit": "newer"}
    assert stored.packed(REPO, CHAIN) == (packed_file(SUITE_MANIFEST, "newer"), [])


@pytest.mark.feature("lab-manifest-place-kept")
def test_a_newer_record_the_pass_stores_while_a_preparation_searches_is_taken_by_the_next_one(tmp_path: Path) -> None:
    newer = packed_file(SUITE_MANIFEST, "newer")

    def search(_slug: str, _commits: Sequence[str]) -> tuple[str, bytes] | None:
        assert stored(REPO, CHAIN) == {**SUITE_MANIFEST, "commit": "newer"}
        return None

    stored = scheduler.StoredManifests(_objects(tmp_path, "older"), Mock(return_value=("newer", newer)), search=search)
    assert stored.packed(REPO, CHAIN) == (b"older", [])
    assert stored.packed(REPO, CHAIN[1:]) == (newer, [])
    assert stored.packed(REPO, CHAIN) == (newer, [])


@pytest.mark.feature("lab-manifest-place-kept")
def test_a_record_a_preparation_finds_is_read_from_the_store_by_the_next_one(tmp_path: Path) -> None:
    search = Mock(return_value=("newer", b"newer"))
    stored = scheduler.StoredManifests(_objects(tmp_path, "older"), unfetched, search=search)
    assert [stored.packed(REPO, CHAIN) for _ in range(2)] == [(b"newer", [])] * 2
    search.assert_called_once()


@pytest.mark.feature("lab-manifest-place-kept")
@pytest.mark.parametrize("error", [FetchRefused("refused"), FetchUnanswered("silent"), FetchPending("running")])
def test_the_place_a_failed_search_falls_back_to_is_not_kept(tmp_path: Path, error: Exception) -> None:
    search = Mock(side_effect=error)
    stored = scheduler.StoredManifests(_objects(tmp_path, "older"), unfetched, search=search)
    assert stored.packed(REPO, CHAIN) == (b"older", [])
    search.side_effect, search.return_value = None, ("newer", b"newer")
    assert stored.packed(REPO, CHAIN) == (b"newer", [])


@pytest.mark.feature("lab-manifest-place-kept")
def test_a_note_written_after_the_search_reaches_the_next_preparation(tmp_path: Path) -> None:
    objects = _objects(tmp_path, "older")
    stored = scheduler.StoredManifests(objects, unfetched, search=unfetched)
    assert stored.packed(REPO, CHAIN) == (b"older", [])
    scheduler.note_outside(objects, REPO, "older", ["tests/test_a.py::test_a"], ["docs/p.md"])
    note = {"tests": ["tests/test_a.py::test_a"], "outside": ["docs/p.md"]}
    assert stored.packed(REPO, CHAIN) == (b"older", [note])
