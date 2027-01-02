from typing import Any

import pytest

from scripts.swarm_ledger.repository import rows

pytestmark = pytest.mark.unit


def assert_delta(old: object, new: object) -> None:
    before, after = rows.diff(old, new)
    stored = rows.flatten(old)
    for path in before:
        stored.pop(path, None)
    stored.update(after)
    assert stored == rows.flatten(new)


@pytest.mark.feature("ledger-writer-fragments-after-lock")
def test_appending_one_task_checks_each_existing_identity_at_most_once(monkeypatch: pytest.MonkeyPatch) -> None:
    tasks = [{"id": f"t{index}", "state": "open"} for index in range(1024)]
    old, new = {"tasks": tasks}, {"tasks": [*tasks, {"id": "new", "state": "open"}]}
    identity, checked = rows._identity, 0

    def counted(child: object, index: int) -> list[object]:
        nonlocal checked
        checked += 1
        return identity(child, index)

    with monkeypatch.context() as patch:
        patch.setattr(rows, "_identity", counted)
        before, after = rows.diff(old, new)
    stored = rows.flatten(old)
    for path in before:
        stored.pop(path, None)
    stored.update(after)
    assert stored == rows.flatten(new)
    assert checked <= len(new["tasks"]), checked


@pytest.mark.feature("ledger-writer-fragments-after-lock")
@pytest.mark.parametrize(
    ("prefix", "tail"),
    [
        ([], [None]),
        ([None], [None]),
        ([0, True], [0.0, False]),
        ([{"id": "same", "value": 1}, {"id": "same", "value": 2}], [{"id": "same", "value": 3}]),
        ([{"id": True}], [{"id": 1}, {"id": 1.0}, {"id": None}]),
        ([{"id": {"nested": 1}}], [{"id": {"nested": 1}}, {"id": "é"}]),
        ([{"value": []}], [{"value": [None]}]),
        ([{"id": "first"}], [{"id": f"tail-{index}"} for index in range(65)]),
    ],
)
def test_appended_rows_keep_exact_values_occurrences_and_positions(prefix: list[Any], tail: list[Any]) -> None:
    assert_delta({"tasks": prefix}, {"tasks": [*prefix, *tail]})


@pytest.mark.feature("ledger-writer-fragments-after-lock")
@pytest.mark.parametrize("reorder", [False, True])
def test_prefix_edits_and_reorders_with_an_append_match_full_rows(reorder: bool) -> None:
    first, second = {"id": "same", "value": 1}, {"id": "other", "value": 2}
    prefix = [second, first] if reorder else [{**first, "value": 3}, second]
    assert_delta({"tasks": [first, second]}, {"tasks": [*prefix, {"id": "same", "value": None}]})
