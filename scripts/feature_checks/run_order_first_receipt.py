"""Live check that a second send of one run id to a hive returns the first receipt and adds no second order, asked of the
installed run order store over keys held in memory, which also take the calls the code before the repair makes."""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import replace
from typing import Any

HIVE = "probe"
EXPIRES_AT = 1_800_000_000_000


class _Keys:
    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.entries: list[str] = []

    def hexists(self, name: str, field: str) -> bool:
        return field in self.hashes.get(name, {})

    def hget(self, name: str, field: str) -> str | None:
        return self.hashes.get(name, {}).get(field)

    def hset(self, name: str, mapping: dict[str, str]) -> None:
        self.hashes.setdefault(name, {}).update(mapping)

    def expire(self, _name: str, _seconds: int) -> bool:
        return True

    def xadd(self, _name: str, _fields: dict[str, str]) -> str:
        self.entries.append(f"{len(self.entries) + 1}-0")
        return self.entries[-1]

    def run_step(self, body: Callable[[Any], Any], _keys: Any) -> Any:
        return body(self)

    @contextmanager
    def pipeline(self) -> Generator["_Keys"]:
        yield self

    def watch(self, *_names: str) -> bool:
        return True

    def multi(self) -> None:
        return None

    def execute(self) -> list[str]:
        return self.entries[-1:]


def returned() -> bool:
    """Whether the repeat, sent with a later expiry as a resend is, gets the first entry id and the stream holds one."""
    from scripts.hive.run_orders import RunOrder, RunOrders

    keys = _Keys()
    orders = RunOrders(keys)
    order = RunOrder("probe-run", "probe", "case", "github.com/o/r", "probe", (), HIVE, EXPIRES_AT)
    first = orders.send(HIVE, order)
    again = orders.send(HIVE, replace(order, expires_at=EXPIRES_AT + 1))
    return first is not None and again == first and keys.entries == [first]
