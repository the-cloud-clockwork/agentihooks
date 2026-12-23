from collections import Counter

import pytest

from scripts.review import record
from tests.review.fakes import store
from tests.tick.steps.test_review_group_batch import measure_groups
from tests.tick.steps.test_review_queue import REPO, SLUG

pytestmark = pytest.mark.unit


@pytest.mark.feature("review-group-supersede")
def test_group_batch_preserves_records_missing_heads_and_input_order(monkeypatch: pytest.MonkeyPatch) -> None:
    found = store()
    first = record.Group(REPO, "first", "base-one", 7)
    second = record.Group(REPO, "second", "base-two", 0)
    for group in (first, second):
        record.remember_group(found, SLUG, group)
    counts = measure_groups(found.redis, monkeypatch)
    groups = getattr(record, "groups_of")(found, SLUG, ["second", "missing", "first", "second", "missing"])
    assert list(groups) == ["second", "missing", "first"]
    assert groups == {"second": second, "missing": None, "first": first}
    assert counts.direct == []
    assert counts.batches == [["second", "missing", "first"]]
    assert Counter(counts.heads()) == {"second": 1, "missing": 1, "first": 1}
    assert getattr(record, "groups_of")(found, "other", ["first"]) == {"first": None}
    assert record.group_of(found, SLUG, "first") == first


@pytest.mark.feature("review-group-supersede")
def test_group_batch_reads_nothing_for_empty_input(monkeypatch: pytest.MonkeyPatch) -> None:
    found = store()
    counts = measure_groups(found.redis, monkeypatch)
    assert getattr(record, "groups_of")(found, SLUG, []) == {}
    assert counts.direct == counts.batches == []
