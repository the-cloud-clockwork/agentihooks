"""Live check of the installed stand in answers: of the masters of a made up swarm only the one that acts as front door
reaches the operator, and his line goes to it when the page refuses another master's late answer, over a store in
memory. It reads and writes nothing of a real swarm and sends nothing."""

from collections.abc import Generator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

SLUG, CODE = "probe", "abcdef"
NOW_MS = 1_800_000_000_000
FRONT, SECOND, OPERATOR = f"master@{SLUG}", f"master-2@{SLUG}", "operator"
MASTERS = {FRONT: "master@abcdef-0001", SECOND: "master@abcdef-0002"}
FRONT_ANSWERS = ([FRONT], [OPERATOR, FRONT])
WANTED = [FRONT_ANSWERS, ([SECOND], [SECOND, OPERATOR]), FRONT_ANSWERS]
LINES_WANTED = [(SECOND, "pending"), (FRONT, "pending")]


@contextmanager
def played() -> Generator[Any]:
    """The store of the made up swarm with both masters seated."""
    from scripts.events import state
    from scripts.gates import log
    from scripts.hive import scope
    from scripts.inbox import bus, record_bell
    from scripts.swarm import fresh_proof
    from scripts.swarm.store import MASTER, AgentRecord, RedisStore

    lab = cast(Any, fresh_proof)
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
    with (
        patch.object(state, "backend", return_value="redis"),
        patch.object(scope, "member", return_value=""),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
        patch.object(log, "append"),
    ):
        store.names.adopt(SLUG, CODE, "", "")
        for seat, name in MASTERS.items():
            store.put_agent(SLUG, AgentRecord(name, MASTER, MASTER, seat=seat, state="working"))
            store.seats.occupy(seat, name, at=1)
        yield store


def starts(store: Any) -> None:
    from scripts.swarm_v2 import stand_in

    stand_in.open_record(store.redis, SLUG, 0, stand_in.Candidate(SECOND, "spare"), "home", "a play", NOW_MS)


def ends(store: Any) -> None:
    from scripts.swarm_v2 import stand_in

    stand_in.close_record(store.redis, SLUG, 1, NOW_MS)


def answers() -> list[tuple[list[str], list[str]]]:
    """Before a stand in, while the second master acts and after the close: the seats whose page chat line passes, and
    whom the answer of each seat to an item of the operator reaches."""
    from scripts.inbox.store import InboxError, InboxStore
    from scripts.swarm_v2 import front_door

    def written(*_: object) -> bool:
        return True

    def replied(inbox: InboxStore, name: str) -> str:
        asked = inbox.send(OPERATOR, name, "a question")
        try:
            return inbox.reply(asked.id, name, "an answer").address
        except InboxError as error:
            return str(error)

    with played() as store:
        door = front_door.Door(SLUG, connect=lambda: store.redis)

        def chats(name: str) -> bool:
            op = {"op": "add", "thread": "chat", "by": name, "text": "an answer"}
            return door.apply({}, op, SimpleNamespace(author=str, refused=[]), written)

        def turn() -> tuple[list[str], list[str]]:
            inbox = InboxStore(store.redis)
            passed = [seat for seat, name in MASTERS.items() if chats(name)]
            return passed, [replied(inbox, name) for name in MASTERS.values()]

        seen = [turn()]
        starts(store)
        seen.append(turn())
        ends(store)
        return [*seen, turn()]


def lines() -> list[tuple[str, str]]:
    """Where one line of the operator is, and its state, after the page refused the front door's answer because the
    stand in began, and after it refused the stand in's answer because the duties went back. A refused reply ends it."""
    from scripts.inbox.store import InboxError, InboxStore
    from scripts.swarm import delivery

    seen: list[tuple[str, str]] = []
    with played() as store:
        inbox = InboxStore(store.redis)
        asked = inbox.send(OPERATOR, FRONT, "a question").id
        for seat, turned in ((FRONT, starts), (SECOND, ends)):
            try:
                answer = inbox.reply(asked, MASTERS[seat], "an answer")
            except InboxError as error:
                return [*seen, (seat, str(error))]
            turned(store)
            delivery.post(inbox, answer, lambda: False)
            line = inbox.get(asked)
            seen.append((line.address, line.state))
    return seen


def only_the_acting_seat() -> bool:
    """Whether the acting seat alone reaches the operator at every step, every other answer goes to it, and it gets the
    line whose answer the page refused."""
    return answers() == WANTED and lines() == LINES_WANTED


def main() -> int:
    if only_the_acting_seat():
        print("only the master that acts as front door answers the operator")
        return 0
    print(f"FAIL: the chat lines that passed and the readers of the answers were {answers()}, not {WANTED}")
    print(f"FAIL: the line whose answer was refused was at {lines()}, not {LINES_WANTED}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
