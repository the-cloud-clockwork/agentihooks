"""Run orders: a workflow run with no swarm task, sent to one hive on its own stream."""

import json
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from scripts.hive import registry
from scripts.hive.orders import FAILED, RECEIPT_SECONDS, SENT, Ack
from scripts.inbox.record_step import step

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands

__all__ = ["RunOrder", "RunOrders"]


@dataclass(frozen=True)
class RunOrder:
    run_id: str
    workflow: str
    case: str
    repository: str
    owner: str
    needs: tuple[str, ...]
    hive: str
    expires_at: int

    def encode(self) -> str:
        """The order as the JSON a stream entry carries."""
        return json.dumps(asdict(self))

    @classmethod
    def decode(cls, raw: str) -> "RunOrder":
        """The order a stream entry carries, with its needs back as a tuple."""
        fields: dict[str, Any] = json.loads(raw)
        needs = tuple(fields.pop("needs"))
        return cls(**fields, needs=needs)


class RunOrders:
    def __init__(self, redis: Any) -> None:
        self.redis = redis

    def stream(self, hive: str) -> str:
        """The hive's run order stream."""
        return f"{registry.key(hive)}:run-orders"

    def receipt(self, order: RunOrder) -> str:
        """The receipt that records one run order's send and its ack."""
        return f"{registry.key(order.hive)}:run-order:{order.run_id}"

    def send(self, hive: str, order: RunOrder) -> str | None:
        """Adds the order to the hive's stream once and returns its entry id, the receipt every repeat gets back; an
        order for another hive adds nothing."""
        if order.hive != hive:
            return None
        receipt, stream = self.receipt(order), self.stream(hive)

        def body(commands: "Commands") -> str | None:
            if commands.hexists(receipt, "sent"):
                return commands.hget(receipt, "item")
            item: str = commands.xadd(stream, {"order": order.encode()})
            commands.hset(receipt, mapping={**SENT, "item": item})
            commands.expire(receipt, RECEIPT_SECONDS)
            return item

        return step(self.redis, body, (receipt, stream))

    def ack(self, order: RunOrder) -> Ack | None:
        """The ack the hive recorded for the order, if any."""
        raw = self.redis.hget(self.receipt(order), "ack")
        return Ack(**json.loads(raw)) if raw else None

    def refuse(self, hive: str, item: str, failure: str) -> None:
        self.redis.set(
            f"{self.stream(hive)}:refusal:{item}", Ack(FAILED, {}, failure).encode(), nx=True, ex=RECEIPT_SECONDS
        )

    def refusal(self, hive: str, item: str) -> Ack | None:
        raw = self.redis.get(f"{self.stream(hive)}:refusal:{item}")
        return Ack(**json.loads(raw)) if raw else None

    def finish(self, hive: str, item: str, order: RunOrder, ack: Ack) -> None:
        """Records the first ack on the receipt and removes the stream entry."""
        self.redis.hsetnx(self.receipt(order), "ack", ack.encode())
        self.redis.xdel(self.stream(hive), item)
