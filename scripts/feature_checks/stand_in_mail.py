"""Live check of the installed stand in mail: the mail of the front door pair of a made up swarm goes to the master that
stands in and back once it ends, over a store in memory. It reads and writes nothing of a real swarm and sends nothing."""

from typing import Any, cast
from unittest.mock import patch

SLUG = "probe"
NOW_MS = 1_800_000_000_000
PAIRS = {f"master@{SLUG}": f"master-2@{SLUG}", f"slave@{SLUG}": f"slave-2@{SLUG}"}
WANTED = [*PAIRS, *PAIRS.values(), *PAIRS.values(), *PAIRS, *PAIRS]


def reached() -> list[str]:
    """The seats that hold an item to each seat of the front door pair before a stand in, the same items after two
    moves, two items sent while the stand in acts, and all four after its end and two returns."""
    from scripts.events import state
    from scripts.hive import scope
    from scripts.inbox import bus, record_bell
    from scripts.inbox.store import InboxStore
    from scripts.swarm import fresh_proof
    from scripts.swarm.store import AgentRecord, RedisStore
    from scripts.swarm_v2 import stand_in

    lab = cast(Any, fresh_proof)
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
    name = "slave@abcdef-0002"
    with (
        patch.object(state, "backend", return_value="redis"),
        patch.object(scope, "member", return_value=""),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
    ):
        store.put_agent(SLUG, AgentRecord(name, "slave", "slave", seat=f"slave-2@{SLUG}", state="working"))
        store.seats.occupy(f"slave-2@{SLUG}", name, at=1)
        inbox = InboxStore(store.redis)

        def sent() -> list[str]:
            return [inbox.send("operator", seat, "a question").id for seat in PAIRS]

        early = sent()
        seen = [inbox.get(item).address for item in early]
        stand_in.open_record(store.redis, SLUG, 0, stand_in.Candidate(f"master-2@{SLUG}", "spare"), "home", "", NOW_MS)
        moves = [stand_in.take_mail(store, SLUG) for _ in range(2)]
        if moves != [early, []]:
            return seen
        items = [*early, *sent()]
        seen += [inbox.get(item).address for item in items]
        stand_in.close_record(store.redis, SLUG, 1, NOW_MS)
        first, second = (stand_in.return_mail(store, SLUG) for _ in range(2))
        if sorted(first or []) != sorted(items) or second != []:
            return seen
        return seen + [inbox.get(item).address for item in items]


def moved() -> bool:
    """Whether open mail moves to the acting pair once, new mail reaches it at once, and both go back once after it."""
    return reached() == WANTED


def main() -> int:
    if moved():
        print("the mail of the front door pair reaches the master that stands in and comes back once it ends")
        return 0
    print(f"FAIL: the seats that held the mail were {reached()}, not {WANTED}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
