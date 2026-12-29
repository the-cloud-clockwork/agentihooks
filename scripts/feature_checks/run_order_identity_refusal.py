from pathlib import Path
from typing import Any, cast

from scripts.hive.orders import DONE, FAILED, RECEIPT_SECONDS, Ack
from scripts.hive.run_consumer import IDENTITY, RunConsumer
from scripts.hive.run_orders import RunOrder, RunOrders


class _Keys:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.deleted: list[tuple[str, str]] = []
        self.expiry = 0

    def set(self, name: str, value: str, *, nx: bool, ex: int) -> bool:
        if nx and name in self.values:
            return False
        self.values[name] = value
        self.expiry = ex
        return True

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def hget(self, _name: str, _field: str) -> None:
        return None

    def xdel(self, name: str, item: str) -> None:
        self.deleted.append((name, item))


class _Consumer(RunConsumer):
    started = False

    def apply(self, order: RunOrder, case: Path) -> Ack | None:
        self.started = True
        return Ack(DONE, {})


def refused() -> bool:
    keys = _Keys()
    orders = RunOrders(keys)
    consumer = _Consumer(cast(Any, keys), "probe")
    order = RunOrder("probe-run", "probe", "case", "github.com/o/r", "probe", (), "another", 2_000_000)
    consumer.consume("1-0", {"order": order.encode()})
    ack = orders.refusal("probe", "1-0")
    return (
        ack is not None
        and (ack.status, ack.failure) == (FAILED, IDENTITY)
        and not consumer.started
        and keys.deleted == [(orders.stream("probe"), "1-0")]
        and keys.expiry == RECEIPT_SECONDS
    )
