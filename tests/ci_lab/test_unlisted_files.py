"""A push to dev, a promotion and a backfill head run each test file their dependency manifest does not name."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from scripts.ci_lab import scheduler
from scripts.ci_lab.units import Priority
from tests.ci_lab import test_scheduler as fixtures
from tests.ci_lab.test_scheduler import (
    DELIVERY,
    FIRST_TEST,
    GAMMA,
    HEAD_A,
    OTHER_TEST,
    SECOND_TEST,
    SUITE_MANIFEST,
    Port,
    Run,
    _commit,
    _drop,
    _suite,
    unit,
)

BETA = "tests/test_beta.py"
lab = fixtures.lab
staticless = fixtures.staticless


@pytest.mark.feature("lab-unlisted-files-get-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("tier", [Priority.PROMOTION, Priority.BACKFILL])
def test_a_list_that_lacks_a_third_of_the_files_costs_units_and_no_file(tmp_path: Path, tier: Priority) -> None:
    suite = _suite(tmp_path, DELIVERY["lab"])
    head = _commit(suite.repo, {GAMMA: "def test_third():\n    pass\n"})
    found = Port(SUITE_MANIFEST).expander(tmp_path).expand(suite.request(tier, head))
    members = [batch.members for batch in found.gates["unit"]]
    assert {test.partition("::")[0] for batch in members for test in batch} == {"tests/test_alpha.py", BETA, GAMMA}
    assert (members.count((GAMMA,)), found.unlisted) == (1, 1)


@pytest.mark.feature("lab-unlisted-files-get-units")
@pytest.mark.usefixtures("staticless")
def test_a_complete_list_and_a_deleted_file_add_no_unit(tmp_path: Path) -> None:
    suite = _suite(tmp_path, DELIVERY["lab"])
    expander = Port(SUITE_MANIFEST).expander(tmp_path)
    whole = expander.expand(suite.request(Priority.PROMOTION))
    assert {test for batch in whole.gates["unit"] for test in batch.members} == {FIRST_TEST, OTHER_TEST, SECOND_TEST}
    fewer = expander.expand(suite.request(Priority.PROMOTION, _drop(suite.repo, BETA)))
    assert {test for batch in fewer.gates["unit"] for test in batch.members} == {FIRST_TEST, OTHER_TEST}
    assert (whole.unlisted, fewer.unlisted) == (0, 0)


@pytest.mark.feature("lab-unlisted-files-get-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("marker", ["docker", "network"])
def test_a_changed_file_whose_listed_tests_all_left_the_lab_gets_one_unit(tmp_path: Path, marker: str) -> None:
    suite = _suite(tmp_path, DELIVERY["lab"])
    text = f"import pytest\n\n\n@pytest.mark.{marker}\ndef test_second():\n    pass\n\n\ndef test_plain():\n    pass\n"
    head = _commit(suite.repo, {BETA: text})
    found = Port(SUITE_MANIFEST).expander(tmp_path).expand(suite.request(Priority.PROMOTION, head))
    assert [batch.members for batch in found.gates["unit"]].count((BETA,)) == 1
    assert found.unlisted == 0


@pytest.mark.feature("lab-unlisted-files-get-units")
@pytest.mark.parametrize(
    ("count", "said"),
    [(0, ""), (1, "1 test file is in the tree and not in the test list"), (3, "3 test files are in the tree and not")],
)
def test_the_unit_check_and_the_whole_grade_say_how_many_files_were_added(
    lab: Callable[..., Run], count: int, said: str
) -> None:
    planned = replace(fixtures.plan({"lint": (unit(1),), "unit": (unit(2),)}), unlisted=count, manifest="c" * 40)
    run = lab({HEAD_A: planned})
    run.push(HEAD_A)
    run.tick(1000)
    named = {
        gate: "not in the test list" in output.summary and said in output.summary
        for _, gate, _, _, output, _ in run.lab.poster.posts
        if gate in ("lint", "unit", scheduler.REQUIRED)
    }
    assert named == {"lint": False, "unit": count > 0, scheduler.REQUIRED: count > 0}
    assert run.grade(HEAD_A).unlisted == count
