"""Live check that the installed exits sweep lists the swarm's names a page a pass: one read of a listing asks for at
most PAGE seat pointers whatever the counters say."""

import sys
from typing import Any
from unittest.mock import patch

PAGE = 2000
HELD = "PASS: a pass of the exits sweep lists at most a page of the swarm's names whatever the counters say"
LACKS = "FAIL: a pass of the exits sweep read {most} seat pointers of the whole listing"


class Pointers:
    """A store with no marker, no cursor and no old style name, which notes how many keys each read of several asks."""

    def __init__(self) -> None:
        self.asked: list[int] = []

    def exists(self, key: str) -> int:
        return int(key.endswith(":listed"))

    def get(self, key: str) -> None:
        return None

    def smembers(self, key: str) -> set[str]:
        return set()

    def mget(self, keys: list[str]) -> list[None]:
        self.asked.append(len(keys))
        return [None] * len(keys)


def _unaliased(names: list[str]) -> dict[str, str]:
    return {name: name for name in names}


def read(minted: int) -> int:
    """How many seat pointers one page of the listing reads in a swarm that minted that many names."""
    from scripts.inbox import seats
    from scripts.swarm import naming

    store: Any = Pointers()
    names = [naming.build("engineer", "abcdef", number) for number in range(1, minted + 1)]
    with patch.object(naming, "NameRegistry") as registry:
        registry.return_value.minted.return_value = names
        registry.return_value.resolve_many.side_effect = _unaliased
        seats.SeatRegistry(store).exits_page("probe")
    return sum(store.asked)


def line() -> str:
    most = read(3 * PAGE)
    return HELD if most <= PAGE else LACKS.format(most=most)


def main() -> int:
    found = line()
    print(found)
    return int(found.startswith("FAIL: "))


if __name__ == "__main__":
    sys.exit(main())
