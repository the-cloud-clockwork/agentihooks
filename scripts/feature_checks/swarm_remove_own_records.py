import re
from typing import Any, cast
from unittest.mock import patch


def _play(interrupt: bool) -> bool:
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_layout import head_of
    from scripts.swarm import fresh_proof, naming, restore_parts
    from scripts.swarm.store import RedisStore, SwarmConfig
    from scripts.swarm_ledger import ledger_workspace

    records = cast(Any, fresh_proof)._LabRecords()
    records.put(GATE, ON_RECORDS.encode())
    client: Any = StoreClient(lambda: records)
    store = RedisStore(client)
    environ = {
        "AGENTIHOOKS_AGENT_NAME": naming.build("engineer", "abcdef", 1),
        "AGENTIHOOKS_SWARM_TASK": "remove",
    }
    target = cast(Any, naming).proof_slug(environ)
    other = cast(Any, naming).proof_slug(environ, [target])
    for slug in (target, other):
        store.create(SwarmConfig(slug, "/proof", 1, 0))
    own = {store.key(target, "proof", str(number)): "own" for number in range(5)}
    own |= {ledger_workspace.task_files_key(hive, target, "t1"): "own" for hive in ("h1", "h2")}
    foreign = {ledger_workspace.task_files_key(f"h{number}", other, "t1"): "foreign" for number in range(64)}
    for key, value in {**own, **foreign}.items():
        client.set(key, value)
    foreign_heads = {head_of(key) for key in foreign}
    foreign_reads: list[str] = []
    scanned, interrupted = False, False
    leases = cast(Any, restore_parts)._Lease
    many, drop = records.many, leases.drop

    def read(keys: list[str]) -> dict[str, Any]:
        foreign_reads.extend(foreign_heads.intersection(keys))
        return many(keys)

    def listed(wanted: str) -> list[str]:
        matches = re.compile(re.escape(wanted.removesuffix(">")).replace(r"\*", "[^.]+"))
        return [key for key in records._held if matches.match(key)]

    def notes(root: str) -> dict[str, dict[str, str]]:
        nonlocal scanned
        scanned = True
        return {}

    def dropped(lease: Any, *keys: str, unlist: str = "") -> None:
        nonlocal interrupted
        drop(lease, *keys, unlist=unlist)
        if interrupt and keys and not unlist and not interrupted:
            interrupted = True
            raise ConnectionError("removal interrupted after a deletion batch")

    with (
        patch.object(records, "matching", listed, create=True),
        patch.object(records, "notes", notes, create=True),
        patch.object(records, "many", read),
        patch.object(restore_parts, "KEYS_AT_ONCE", 2),
        patch.object(leases, "drop", dropped),
    ):
        if interrupt:
            stopped = False
            try:
                store.remove(target)
            except ConnectionError:
                stopped = True
            if not stopped or not interrupted or target not in store.slugs() or store.config(target).state != "stopped":
                return False
        store.remove(target)
    return (
        not scanned
        and not foreign_reads
        and store.slugs() == [other]
        and all(client.get(key) is None for key in own)
        and all(client.get(key) == value for key, value in foreign.items())
    )


def held() -> bool:
    return _play(False) and _play(True)
