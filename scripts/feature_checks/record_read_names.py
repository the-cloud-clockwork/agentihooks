"""Live check that a read of the records client, one of one moment too, names at most eight records beside the gate
in one request."""

import asyncio
import json
import sys
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

KEYS = 30
NEWEST = 1
HELD = "PASS: a read names at most eight records beside the gate in one request, a read of one moment too"
LACKS = "FAIL: a plain read names {most} records beside the gate in one request and a read of one moment {one}"


class Noted:
    """A connection whose server holds every name it is asked for and notes the subjects of each request; its leader
    lists held as the subjects below any name."""

    max_payload = 1 << 20
    subject = "_INBOX.check"
    _prefix = "$JS.API"

    def __init__(self, held: Sequence[str] = ()) -> None:
        self._nc = self
        self.held = held
        self.named: list[list[str]] = []
        self._answers: list[SimpleNamespace] = []

    def new_inbox(self) -> str:
        return self.subject

    async def subscribe(self, subject: str) -> "Noted":
        return self

    async def unsubscribe(self) -> None:
        self._answers = []

    async def publish(self, subject: str, data: bytes, reply: str) -> None:
        self.named.append(json.loads(data)["multi_last"])
        rows = [
            {"Nats-Last-Sequence": str(before), "Nats-Sequence": str(before + 1), "Nats-Subject": name}
            for before, name in enumerate(self.named[-1])
        ]
        end = {"Status": "204", "Nats-Last-Sequence": str(len(rows)), "Nats-UpTo-Sequence": str(NEWEST)}
        self._answers = [
            SimpleNamespace(data=b"", headers=headers) for headers in (*rows, {**end, "Nats-Num-Pending": "0"})
        ]

    async def next_msg(self, timeout: float) -> SimpleNamespace:
        return self._answers.pop(0)

    async def request(self, subject: str, data: bytes, timeout: float) -> SimpleNamespace:
        state = {"last_seq": NEWEST, "subjects": dict.fromkeys(self.held, 1)}
        info = {"cluster": {"leader": "one"}, "state": state, "total": len(self.held)}
        return SimpleNamespace(data=json.dumps(info).encode())


def named(read: str) -> list[int]:
    """How many records beside the gate each request of one read of KEYS keys names."""
    from scripts.inbox.records import GATE, Records

    connection = Noted()
    bus: Any = SimpleNamespace(_config=SimpleNamespace(credentials=None), _nc=connection, _js=connection)
    getattr(Records(bus, "check", asyncio.run), read)([f"r{number}" for number in range(KEYS)])
    return [len([name for name in names if name != f"$KV.check.{GATE}"]) for names in connection.named]


def line() -> str:
    plain, one = named("many"), named("at_once")
    if max(plain) <= 8 and max(one) <= 8 and sum(plain) == sum(one) == KEYS:
        return HELD
    return LACKS.format(most=max(plain), one=max(one))


def main() -> int:
    found = line()
    print(found)
    return int(found.startswith("FAIL: "))


if __name__ == "__main__":
    sys.exit(main())
