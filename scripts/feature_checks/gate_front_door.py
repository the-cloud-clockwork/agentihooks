from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import Mock, patch


def _document(names: tuple[str, ...]) -> dict[str, Any]:
    members = {name: {"role": "orchestrator", "handled_rev": 0} for name in names}
    for name in names[:2]:
        members[name]["left_at"] = 1
    members[names[3]]["role"] = "member"
    events = [
        {"rev": rev, "by": "operator", "kind": "chat", "target": "chat", "text": text}
        for rev, text in enumerate(("status?", "and now?", f"@{names[3]} your result?"), 1)
    ]
    return {"_meta": {"rev": 3, "members": members, "events": events}, "phases": [{"id": "p"}], "tasks": []}


def _matches(folder: Path, names: tuple[str, ...], occupant: str, client: Mock) -> bool:
    from scripts.inbox.seats import SeatRegistry
    from scripts.swarm_ledger import ledger_gate, storage
    from scripts.swarm_v2 import front_door

    client.hgetall.return_value = {"occupant": occupant, "generation": "3"}
    for name in names:
        expected = [3] if name == names[3] else [1, 2] if name == occupant and name in names[:3] else []
        for prompt in (False, True):
            client.hgetall.reset_mock()
            state = (
                storage.read_prompt(folder, "front-door-proof", name, ())[0]
                if prompt
                else storage.read_gate(folder, "front-door-proof", name)
            )
            if state is None:
                return False
            found = [event["rev"] for event in ledger_gate.unhandled_for(state["_meta"], name)]
            if found != expected or client.hgetall.call_args_list != [
                ((SeatRegistry(client).key(front_door.seat("front-door-proof")),), {})
            ]:
                return False
    return True


def holds() -> bool:
    from scripts.swarm import naming, store
    from scripts.swarm_ledger import composition, storage
    from scripts.swarm_ledger.repository import sqlite

    composition.wire()
    names = tuple(naming.build("master", "abcdef", number) for number in (1, 2, 3)) + (
        naming.build("engineer", "abcdef", 4),
        naming.build("slave", "abcdef", 5),
    )
    client = Mock()
    client.hget.return_value = None
    client.get.return_value = None
    with (
        TemporaryDirectory(prefix="agentihooks-front-door-proof-") as temporary,
        patch.object(storage, "shared", return_value=None),
        patch.object(storage, "store", side_effect=lambda directory: directory),
        patch.object(store, "shared_client", return_value=client),
    ):
        folder = Path(temporary)
        sqlite.SQLiteLedgerRepository(folder / sqlite.DATABASE).import_document("front-door-proof", _document(names))
        return all(_matches(folder, names, occupant, client) for occupant in (names[2], "", names[1], names[4]))
