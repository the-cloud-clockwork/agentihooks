from pathlib import Path

import pytest

from scripts import collection_imports
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

NAME = "tool-library-group-each-test"


def test_the_registered_check_passes_on_the_planner_as_it_is() -> None:
    assert fresh_proof.CHECKS[NAME]() is True


def _by_file_text(root: Path, source: str) -> list[str]:
    return [] if "xdist_group" in source else ["every test"]


def _every_test(root: Path, source: str) -> list[str]:
    return ["test_marked", "test_beside"]


@pytest.mark.parametrize("rule", [_by_file_text, _every_test])
def test_the_check_fails_on_a_rule_that_reads_the_file_text_or_names_marked_tests(
    monkeypatch: pytest.MonkeyPatch, rule: object
) -> None:
    monkeypatch.setattr(collection_imports, "ungrouped_sdk_tests", rule)
    assert fresh_proof.CHECKS[NAME]() is False
