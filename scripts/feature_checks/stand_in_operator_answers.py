"""Live check of the installed stand in answers: of the masters of a made up swarm only the one that acts as front door
reaches the operator, over a store in memory. It reads and writes nothing of a real swarm and sends nothing."""

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

SLUG, CODE = "probe", "abcdef"
NOW_MS = 1_800_000_000_000
FRONT, SECOND, OPERATOR = f"master@{SLUG}", f"master-2@{SLUG}", "operator"
MASTERS = {FRONT: "master@abcdef-0001", SECOND: "master@abcdef-0002"}
FRONT_ANSWERS = ([FRONT], [OPERATOR, FRONT])
WANTED = [FRONT_ANSWERS, ([SECOND], [SECOND, OPERATOR]), FRONT_ANSWERS]


def answers() -> list[tuple[list[str], list[str]]]:
    """Before a stand in, while the second master acts and after the close: the seats whose page chat line passes, and
    whom the answer of each seat to an item of the operator reaches."""
    from scripts.events import state
    from scripts.gates import log
    from scripts.hive import scope
    from scripts.inbox import bus, record_bell
    from scripts.inbox.store import InboxError, InboxStore
    from scripts.swarm import fresh_proof
    from scripts.swarm.store import MASTER, AgentRecord, RedisStore
    from scripts.swarm_v2 import front_door, stand_in

    lab = cast(Any, fresh_proof)
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
    door = front_door.Door(SLUG, connect=lambda: store.redis)

    def written(*_: object) -> bool:
        return True

    def chats(name: str) -> bool:
        op = {"op": "add", "thread": "chat", "by": name, "text": "an answer"}
        return door.apply({}, op, SimpleNamespace(author=str, refused=[]), written)

    def replied(inbox: InboxStore, name: str) -> str:
        asked = inbox.send(OPERATOR, name, "a question")
        try:
            return inbox.reply(asked.id, name, "an answer").address
        except InboxError as error:
            return str(error)

    def turn() -> tuple[list[str], list[str]]:
        inbox = InboxStore(store.redis)
        passed = [seat for seat, name in MASTERS.items() if chats(name)]
        return passed, [replied(inbox, name) for name in MASTERS.values()]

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
        seen = [turn()]
        stand_in.open_record(store.redis, SLUG, 0, stand_in.Candidate(SECOND, "spare"), "home", "a play", NOW_MS)
        seen.append(turn())
        stand_in.close_record(store.redis, SLUG, 1, NOW_MS)
        return [*seen, turn()]


def only_the_acting_seat() -> bool:
    """Whether the acting seat alone reaches the operator at every step, and every other answer goes to it."""
    return answers() == WANTED


def main() -> int:
    if only_the_acting_seat():
        print("only the master that acts as front door answers the operator")
        return 0
    print(f"FAIL: the chat lines that passed and the readers of the answers were {answers()}, not {WANTED}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
