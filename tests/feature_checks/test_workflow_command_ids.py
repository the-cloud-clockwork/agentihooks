from collections.abc import Callable
from typing import Any

import pytest

from scripts.swarm import fresh_proof

NAME = "workflow-command-id-one-red-case"


@pytest.mark.feature("workflow-command-id-one-red-case")
def test_the_installed_refusal_names_one_case_and_leaves_the_others() -> None:
    assert fresh_proof.CHECKS[NAME]() is True


def _ends_the_run(items: list[Any]) -> list[Any]:
    raise ValueError(items)


def _misses(items: list[Any]) -> list[Any]:
    return []


def _keeps_the_command(items: list[Any]) -> list[Any]:
    return [item for item in items if "::error" in item.nodeid]


@pytest.mark.feature("workflow-command-id-one-red-case")
@pytest.mark.parametrize("lost", [_ends_the_run, _misses, _keeps_the_command], ids=["ends", "misses", "keeps"])
def test_the_check_refuses_a_refusal_that_ends_the_run_or_misses_a_case(
    monkeypatch: pytest.MonkeyPatch, lost: Callable[[list[Any]], list[Any]]
) -> None:
    from scripts import ci_test_ids

    monkeypatch.setattr(ci_test_ids, "refuse", lost)
    assert fresh_proof.CHECKS[NAME]() is False
