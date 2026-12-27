"""Live check of the installed takeover: master two of a made up swarm takes the duties once the home hive is silent past
the grace, over a store in memory. It reads and writes nothing of a real swarm or hive and sends nothing."""

import os
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, NamedTuple, cast
from unittest.mock import patch

SLUG, HOME, AWAY = "probe", "home", "spare"
NOW_MS = 1_800_000_000_000
FRONT, SECOND, OPERATOR = f"master@{SLUG}", f"master-2@{SLUG}", "operator"


class Played(NamedTuple):
    """Who acts before the grace, past it and on the next pass, who holds the operator's item, how often the acting
    master was told, how many masters were fenced and the state of the front door."""

    acting: list[str]
    item_at: str
    told: int
    fenced: int
    front: str


WANTED = Played([FRONT, SECOND, SECOND], SECOND, 1, 0, "working")


def played() -> Played:
    from scripts.events import state
    from scripts.hive import registry, scope
    from scripts.inbox import bus, record_bell
    from scripts.inbox.store import InboxStore
    from scripts.swarm import fresh_proof, master_move
    from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
    from scripts.swarm_v2 import stand_in

    lab, now, acting = cast(Any, fresh_proof), [NOW_MS], list[str]()
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))

    def beating(_client: object, hive: str) -> dict[str, Any]:
        return {"id": hive, "heartbeat_at": NOW_MS if hive == HOME else now[0]}

    with (
        TemporaryDirectory() as folder,
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": folder}),
        patch.object(state, "backend", return_value="redis"),
        patch.object(scope, "member", return_value=""),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
        patch.object(registry, "show", beating),
    ):
        store.create(SwarmConfig(SLUG, "/repo", 1, 0, master_hives=[HOME, AWAY]))
        names: list[str] = []
        for seat, hive in ((FRONT, HOME), (SECOND, AWAY)):
            name: str = store.next_name(SLUG, MASTER)
            place: dict[str, Any] = {"hive": hive, "runtime_target": {"host_id": hive}, "started_at": 1}
            bare = seat.partition("@")[0]
            store.start_execution(SLUG, AgentRecord(name, MASTER, bare, seat=seat, state="working", **place))
            store.seats.occupy(seat, name, 1)
            names.append(name)
        inbox = InboxStore(store.redis)
        item = inbox.send(OPERATOR, FRONT, "a question")
        runtime, grace_ms = SimpleNamespace(live_names=lambda: {names[1]}), store.config(SLUG).master_move_grace * 1000
        for silent_ms in (grace_ms, grace_ms + 1, grace_ms + 60_000):
            now[0] = NOW_MS + silent_ms
            master_move.fail_over(SLUG, store.config(SLUG), store, runtime, now[0])
            acting.append(stand_in.acting_seat(store.redis, SLUG))
        told = sum(note.sender == stand_in.TAKER for note in inbox.open_items(SECOND))
        fenced: int = store.redis.hlen(master_move.fenced(HOME))
        front = next((agent.state for agent in store.agents(SLUG) if agent.name == names[0]), "gone")
        return Played(acting, inbox.get(item.id).address, told, fenced, front)


def taken_over() -> bool:
    return played() == WANTED


def main() -> int:
    if taken_over():
        print("master two takes the front door's duties once its home hive is silent past the grace, with no launch")
        return 0
    print(f"FAIL: the takeover left {played()}, not {WANTED}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
