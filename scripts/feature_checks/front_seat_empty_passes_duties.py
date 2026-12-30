import os
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch


def checked() -> bool:
    from scripts.events import state
    from scripts.hive import registry, scope
    from scripts.inbox import bus, record_bell
    from scripts.inbox.seats import seat_address
    from scripts.inbox.store import InboxStore
    from scripts.swarm import fresh_proof, idle, master_move
    from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
    from scripts.swarm_v2 import masters, stand_in

    lab, slug, now = cast(Any, fresh_proof), "probe", [1_800_000_000_000]
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
    front, second = seat_address(slug, MASTER), seat_address(slug, masters.seat(2))

    def beating(_client: object, hive: str) -> dict[str, Any]:
        return {"id": hive, "heartbeat_at": now[0]}

    with (
        TemporaryDirectory() as folder,
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": folder}),
        patch.object(state, "backend", return_value="redis"),
        patch.object(scope, "member", return_value=""),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
        patch.object(registry, "show", beating),
    ):
        store.create(SwarmConfig(slug, "/repo", 1, 0, master_hives=["home", "spare"]))
        name: str = store.next_name(slug, MASTER)
        agent = AgentRecord(name, MASTER, masters.seat(2), seat=second, hive="spare", state="working", started_at=1)
        store.start_execution(slug, agent)
        store.seats.occupy(second, name, 1)
        live, config = {name}, store.config(slug)
        runtime = SimpleNamespace(live_names=lambda: live)
        inbox, actors = InboxStore(store.redis), list[str]()
        item = inbox.send("operator", front, "a question")
        for at in (now[0], now[0] + config.master_move_grace * 1000):
            now[0] = at
            master_move.fail_over(slug, config, store, runtime, at)
            actors.append(stand_in.acting_seat(store.redis, slug))
        if actors != [front, second] or inbox.get(item.id).address != second:
            return False
        notes = [note.text for note in inbox.open_items(second) if note.sender == stand_in.TAKER]
        if len(notes) != 1 or "repair" not in notes[0]:
            return False
        returning: str = store.next_name(slug, MASTER)
        at = now[0] + 1
        home = AgentRecord(returning, MASTER, MASTER, seat=front, hive="home", state="working", started_at=at)
        store.start_execution(slug, home)
        store.seats.occupy(front, returning, 1)
        live.add(returning)
        cast(Any, idle).beat(store.redis, slug, returning, idle.WORKING, at)
        stand_in.give_back(slug, config, store, runtime, at)
        return (
            stand_in.acting_seat(store.redis, slug) == front
            and inbox.get(item.id).address == front
            and not inbox.open_items("operator")
            and not store.redis.hlen(master_move.fenced("home"))
        )


def main() -> int:
    passed = checked()
    print("empty front seat passes duties and its first hook takes them back" if passed else "FAIL: empty front seat")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
