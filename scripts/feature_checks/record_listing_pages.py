"""Live check that a read of everything below a name reads its records in pages, each a call of its own."""

import asyncio
import sys
from types import SimpleNamespace
from typing import Any

from scripts.feature_checks.record_read_names import Noted

PAGE = 400
OVER = 3
HELD = "PASS: a read of everything below a name reads its records in pages, each a call of its own"
LACKS = "FAIL: a read of everything below a name read {most} names in one call"


def read(kind: str) -> list[int]:
    """How many names beside the gate each call of one listing of two pages and OVER names asks for."""
    from scripts.inbox.records import Records

    connection = Noted([f"$KV.check.list.r{number}" for number in range(2 * PAGE + OVER)])
    loop, found = asyncio.new_event_loop(), list[int]()

    def run(call: Any) -> Any:
        before = len(connection.named)
        try:
            return loop.run_until_complete(call)
        finally:
            found.append(sum(len(names) - 1 for names in connection.named[before:]))

    bus: Any = SimpleNamespace(_config=SimpleNamespace(credentials=None), _nc=connection, _js=connection)
    try:
        getattr(Records(bus, "check", run), kind)("list")
    finally:
        loop.close()
    return [count for count in found if count]


def line() -> str:
    most = max(*read("below"), *read("notes"))
    return HELD if most <= PAGE else LACKS.format(most=most)


def main() -> int:
    found = line()
    print(found)
    return int(found.startswith("FAIL: "))


if __name__ == "__main__":
    sys.exit(main())
