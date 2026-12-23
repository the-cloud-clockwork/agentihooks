"""A plant head waits for the dependency manifest only when a unit of its grade is keyed on it."""

from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import expand_mutation, plant_proofs, scheduler
from scripts.ci_lab.manifests import FetchPending, FetchUnanswered
from scripts.ci_lab.units import Priority
from tests.ci_lab import test_scheduler as fixtures
from tests.ci_lab.test_plant_proofs import git
from tests.ci_lab.test_plant_proofs import repository as repository
from tests.ci_lab.test_scheduler import staticless as staticless
from tests.ci_lab.test_scheduler_pull_mutation import Waiting

pytestmark = pytest.mark.unit
MODULE_LINE = {"scripts/alpha.py": f"{fixtures.ALPHA}\n\nLIMIT = 1\n"}


@pytest.mark.feature("lab-plant-manifest-wait")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("edits", [{"docs/c.md": "e\n"}, MODULE_LINE], ids=["no code", "module level line"])
@pytest.mark.parametrize(
    "error", [None, FetchPending("still fetching"), FetchUnanswered("no answer")], ids=["none", "pending", "unanswered"]
)
def test_a_plant_that_keys_no_unit_on_the_manifest_expands_without_waiting_for_one(
    tmp_path: Path, edits: dict[str, str], error: Exception | None
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    fixtures._git(suite.repo, "switch", "-q", "-c", "plant", suite.base)
    commit = fixtures._commit(suite.repo, edits)
    request = replace(suite.request(Priority.PULL_REQUEST, commit), plant=True)
    found = Waiting(error=error).expander(tmp_path).expand(request)
    assert found == scheduler.frame(Priority.PULL_REQUEST, fixtures._tree(suite, commit), suite.base, {}, plant=True)


@pytest.mark.feature("lab-plant-manifest-wait")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize(
    "edits",
    [
        {"tests/test_alpha.py": "def test_first():\n    assert True\n"},
        {fixtures.GAMMA: "def test_third():\n    pass\n"},
        {"scripts/alpha.py": fixtures.ALPHA.replace("return 2", "return 7")},
        {"scripts/alpha.py": "def first(:\n"},
    ],
    ids=["changed test", "added test", "changed function", "unparsable file"],
)
def test_a_plant_that_changes_a_test_module_or_a_mutated_function_still_waits(
    tmp_path: Path, edits: dict[str, str]
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    fixtures._git(suite.repo, "switch", "-q", "-c", "plant", suite.base)
    commit = fixtures._commit(suite.repo, edits)
    request = replace(suite.request(Priority.PULL_REQUEST, commit), plant=True)
    with pytest.raises(FetchPending, match="still fetching"):
        Waiting(error=FetchPending("still fetching")).expander(tmp_path).expand(request)


@pytest.mark.feature("lab-plant-manifest-wait")
@pytest.mark.parametrize("name", ["lint", "gate-script"])
def test_a_static_plant_and_its_twin_need_no_manifest(repository: Path, name: str) -> None:
    pair = plant_proofs.prepare(repository, name, "HEAD")
    for head in (pair.green, pair.red):
        git(repository, "checkout", "-q", "--detach", head)
        assert not expand_mutation.needs_manifest(nullcontext(repository), pair.base, head)


@pytest.mark.feature("lab-plant-manifest-wait")
@pytest.mark.usefixtures("staticless")
def test_the_manifest_question_reads_each_changed_source_under_its_own_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    fixtures._git(suite.repo, "switch", "-q", "-c", "plant", suite.base)
    commit = fixtures._commit(suite.repo, MODULE_LINE)
    read: list[tuple[str, str]] = []
    changed_functions = expand_mutation.changed_functions

    def record(path: str, source: str, changed: set[int]) -> Any:
        read.append((path, source))
        return changed_functions(path, source, changed)

    monkeypatch.setattr(expand_mutation, "changed_functions", record)
    assert not expand_mutation.needs_manifest(nullcontext(suite.repo), suite.base, commit)
    assert read == list(MODULE_LINE.items())
