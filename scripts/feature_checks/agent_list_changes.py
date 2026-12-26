"""Live check that a service holding the agent list is sent only what changed when it reads the whole list again."""

from typing import Any, cast


def followed() -> bool:
    """Whether a service that holds the agent list is sent a few records after two agents changed, and all of them once
    after a lost connection, with the right agents each time."""
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.swarm import fresh_proof

    records, key = cast(Any, fresh_proof)._LabRecords(), "agentihooks:swarm:probe:agents"
    records.put(GATE, ON_RECORDS.encode())
    client = StoreClient(None, lambda: records)
    agents = {f"eng-{number}": "working" for number in range(450)}
    client.hset(key, mapping=agents)

    def read() -> tuple[dict[str, str], int]:
        before = records.sent
        found: dict[str, str] = client.hgetall(key)
        return found, records.sent - before

    first, _ = read()
    client.hset(key, "eng-7", "finished")
    client.hdel(key, "eng-8")
    after, changed = read()
    records.bus._nc.stats["reconnects"] += 1
    again, whole = read()
    last, quiet = read()
    left = {name: state for name, state in agents.items() if name != "eng-8"} | {"eng-7": "finished"}
    return first == agents and after == again == last == left and max(changed, quiet) < 10 and whole >= len(left)
