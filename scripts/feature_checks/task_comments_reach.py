"""Live check of the comments of a task on the installed code: the ledger command prints the newest of them, newest last,
with writer and time, and a comment of a live master seat reaches the agent that holds the task as one message, while
another agent's comment does not. The ledger rows and the swarm are made up and held in memory."""

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from typing import Any, cast
from unittest.mock import patch

from scripts.feature_checks import stand_in_operator_answers as play

ITEM = "tasks/probe"
HOLDER, SEAT, OTHER = "engineer@abcdef-0003", f"eng-1@{play.SLUG}", "engineer@abcdef-0004"
MASTER = play.MASTERS[play.FRONT]
ROWS = [
    {"id": f"c{number}", "by": MASTER, "at": play.NOW_MS + number * 1000, "text": f"order {number}", "revision": "r"}
    for number in range(3)
]
PRINTED = [("order 1", MASTER, "2027-01-15T08:00:01+00:00"), ("order 2", MASTER, "2027-01-15T08:00:02+00:00")]


def printed() -> list[tuple[str, str, str]]:
    """Text, writer and time of each comment the command prints for a limit of two over three."""
    from scripts.swarm_ledger import ledger

    args = ledger.build_parser().parse_args(["--slug", play.SLUG, "get", f"{ITEM}/comments", "--limit", "2"])
    out = io.StringIO()
    with patch.object(ledger, "resource", return_value=ROWS), redirect_stdout(out), redirect_stderr(io.StringIO()):
        ledger.cmd_get(args)
    return [(row["text"], row["by"], row["at"]) for row in json.loads(out.getvalue())]


def received(writer: str) -> list[str]:
    """The senders of the messages the holder of a task has once ``writer`` commented on it."""
    from scripts.inbox.store import InboxStore
    from scripts.swarm import operator_mail
    from scripts.swarm.store import AgentRecord, SwarmConfig
    from scripts.swarm_ledger import watch_ledger

    mail, watch = cast(Any, operator_mail), cast(Any, watch_ledger)

    comment = {"id": "c1", "by": writer, "at": 1, "text": "order 1"}
    event: dict[str, Any] = {**comment, "rev": 1, "kind": "comment added", "target": ITEM}
    doc = {"tasks": [{"id": "probe", "state": "claimed", "claimed_by": HOLDER, "comments": [comment]}]}
    with play.played() as store:
        store.create(SwarmConfig(play.SLUG, "/probe", 1, 1))
        store.put_agent(play.SLUG, AgentRecord(HOLDER, "eng", "probe", seat=SEAT, state="working"))
        store.seats.occupy(SEAT, HOLDER, at=1)
        inbox: Any = InboxStore(store.redis)
        taken = [one for one in [event] if mail.relays(one)]
        mail.relay(inbox, store, play.SLUG, doc, taken, watch.line)
        return [item.sender for item in inbox.pending_items(SEAT) if "order 1" in item.text]


def reached() -> bool:
    """Whether the comments are read and a master's comment alone reaches the holder."""
    return printed() == PRINTED and received(MASTER) == [MASTER] and received(OTHER) == []


def main() -> int:
    if reached():
        print("the comments of a task are printed and a master's comment reaches its holder")
        return 0
    print(f"FAIL: printed {printed()}, the holder heard {received(MASTER)} and {received(OTHER)}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
