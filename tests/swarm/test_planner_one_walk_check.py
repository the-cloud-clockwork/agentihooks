"""The live check of the test planner's single walk answers no once the tree of a file is walked again."""

import ast

import pytest

from scripts import dep_names
from scripts.feature_checks import planner_one_walk
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_the_registered_check_sees_each_statement_asked_once() -> None:
    assert fresh_proof.CHECKS["planner-walks-file-once"] is planner_one_walk.holds
    assert planner_one_walk.holds()


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_the_registered_check_fails_once_a_file_is_walked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    def again(_: dep_names.Parts, node: ast.AST) -> list[ast.AST]:
        return list(ast.walk(node))

    monkeypatch.setattr(dep_names.Parts, "walk", again)
    assert not planner_one_walk.holds()
