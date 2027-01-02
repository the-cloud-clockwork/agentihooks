"""Live check of the installed inbox: with a live slave beside the front door, a worker's answer to the master's own
question reaches the master, a new item reaches the slave, and the slave hands that item on to the master by name. It
runs over a store in memory; it reads and writes nothing of a real swarm and sends nothing."""

from typing import Any, cast
from unittest.mock import patch

SLUG = "probe"
MASTER = f"master@{SLUG}"
SLAVE = f"slave@{SLUG}"
NAMES = {MASTER: "master@abcdef-0001", SLAVE: "slave@abcdef-0002"}
WORKER = "engineer@abcdef-0003"
WANTED = [MASTER, SLAVE, MASTER]


def reached() -> list[str]:
    """The seats that hold the answer, a new item, and that item after the slave handed it on."""
    from scripts.events import state
    from scripts.hive import scope
    from scripts.inbox import bus, record_bell
    from scripts.inbox.store import InboxStore
    from scripts.swarm import fresh_proof
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

    lab = cast(Any, fresh_proof)
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
    with (
        patch.object(state, "backend", return_value="redis"),
        patch.object(scope, "member", return_value=""),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
    ):
        store.create(SwarmConfig(SLUG, "/probe", max_eng=1, max_ci=1))
        for seat, name in NAMES.items():
            lane = seat.partition("@")[0]
            store.put_agent(SLUG, AgentRecord(name, lane, lane, seat=seat, state="working"))
            store.seats.occupy(seat, name, at=1)
        inbox = InboxStore(store.redis)
        asked = inbox.send(NAMES[MASTER], WORKER, "a question")
        answer = inbox.reply(asked.id, WORKER, "an answer")
        item = inbox.send(WORKER, MASTER, "a new matter")
        inbox.close(item.id, NAMES[SLAVE], "handoff", NAMES[MASTER])
        return [answer.address, item.address, inbox.get(item.id).address]


def reaches() -> bool:
    """Whether the answer and the handed on item reach the master while the new item reaches its slave."""
    return reached() == WANTED


def main() -> int:
    if reaches():
        print("an answer to the master's own question reaches the master while its slave is live")
        return 0
    print(f"FAIL: the seats that held the mail were {reached()}, not {WANTED}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
