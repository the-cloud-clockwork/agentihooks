from collections.abc import Iterator
from typing import Any

import pytest

from scripts.inbox.record_client import StoreClient
from scripts.inbox.record_layout import INLINE_ITEMS, PIECE
from scripts.inbox.records import Record
from tests.inbox.test_record_client import Moving


class Paged(Moving):
    def __init__(self) -> None:
        super().__init__()
        self.pages: list[int] = []
        self.whole: list[str] = []

    def stored(self, begin: int, *, root: str = "", count: int = 7) -> tuple[dict[str, int], int]:
        self.pages.append(begin)
        rows = sorted(
            (row.revision, key)
            for key, row in self.records.items()
            if row.value is not None and (not root or key.startswith(f"{root}."))
        )
        wanted = [(sequence, key) for sequence, key in rows if sequence >= max(begin, 1)]
        return {key: sequence for sequence, key in wanted[:count]}, wanted[count][0] if len(wanted) > count else 0

    def below(self, root: str, beside: str = "", revision: int = 0) -> dict[str, Record]:
        self.whole.append(root)
        return super().below(root, beside, revision)


@pytest.mark.feature("swarm-launch-bounded-reads")
def test_hash_pages_bound_live_record_values_and_finish_after_empty_pages() -> None:
    held = Paged()
    client = StoreClient(lambda: held)
    expected = {f"task-{number}": f"report-{number}" for number in range(INLINE_ITEMS + 1)}
    client.hset("reports", mapping=expected)
    client.hset("other", mapping={f"extra-{number}": "x" for number in range(25)})
    held.whole.clear()
    cursor, found, sizes = 0, {}, []
    for _ in range(len(expected) + 100):
        cursor, page = client.hash_page("reports", cursor, count=3)
        sizes.append(len(page))
        found.update(page)
        if not cursor:
            break
    assert cursor == 0
    assert found == expected
    assert max(sizes) <= 3
    assert len(sizes) > 1
    assert held.whole == []
    assert held.pages


@pytest.mark.feature("swarm-launch-bounded-reads")
def test_hash_scan_iterator_follows_empty_pages_and_applies_match() -> None:
    class Pages(StoreClient):
        def __init__(self) -> None:
            self.cursors: list[int] = []

        def hscan(self, name: str, cursor: int = 0, match: str | None = None, count: int | None = None) -> Any:
            self.cursors.append(cursor)
            assert match == "task-*"
            assert count == 2
            return (4, {}) if cursor == 0 else (0, {"task-1": "failed"})

    client = Pages()
    rows: Iterator[tuple[str, str]] = client.hscan_iter("reports", match="task-*", count=2)
    assert dict(rows) == {"task-1": "failed"}
    assert client.cursors == [0, 4]


@pytest.mark.feature("swarm-launch-bounded-reads")
def test_hash_pages_preserve_long_fields_and_overflow_values() -> None:
    held = Paged()
    client = StoreClient(lambda: held)
    expected = {"task-" + "x" * 1000: "v" * (PIECE + 10), **{f"task-{number}": "ok" for number in range(30)}}
    client.hset("reports", mapping=expected)
    held.whole.clear()
    cursor, found = 0, {}
    for _ in range(100):
        cursor, page = client.hash_page("reports", cursor, match="task-*", count=2)
        found.update(page)
        if not cursor:
            break
    assert cursor == 0
    assert found == expected
    assert held.whole == []


@pytest.mark.feature("swarm-launch-bounded-reads")
def test_hash_pages_take_the_first_table_batch_beside_thousands_of_foreign_keys() -> None:
    held = Paged()
    client = StoreClient(lambda: held)
    with client.pipeline() as pipe:
        for number in range(2000):
            pipe.set(f"foreign-{number}", "x")
        pipe.execute()
    expected = {f"task-{number}": f"report-{number}" for number in range(INLINE_ITEMS + 1)}
    client.hset("reports", mapping=expected)
    held.whole.clear()
    cursor, page = client.hash_page("reports", count=3)
    assert cursor
    assert len(page) == 3
    assert page.items() <= expected.items()
    assert held.whole == []
