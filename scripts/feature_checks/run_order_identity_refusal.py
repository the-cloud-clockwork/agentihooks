from typing import Any, cast
from unittest.mock import patch

from scripts.hive.orders import FAILED, RECEIPT_SECONDS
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


def refused() -> bool:
    keys = _Keys()
    orders = RunOrders(keys)
    consumer = RunConsumer(cast(Any, keys), "probe")
    order = RunOrder("probe-run", "probe", "case", "github.com/o/r", "probe", (), "another", 2_000_000)
    with patch.object(RunConsumer, "apply", return_value=None) as start:
        consumer.consume("1-0", {"order": order.encode()})
    ack = orders.refusal("probe", "1-0")
    return (
        ack is not None
        and (ack.status, ack.failure) == (FAILED, IDENTITY)
        and not start.called
        and keys.deleted == [(orders.stream("probe"), "1-0")]
        and keys.expiry == RECEIPT_SECONDS
    )
