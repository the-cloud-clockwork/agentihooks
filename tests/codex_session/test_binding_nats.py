"""A count of the Codex slots in use reads the launches that hold one, however many ended before."""

import json
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from hooks.context import account_sessions
from scripts.codex_session.binding import CONNECTED, EXITED, RECORDS, BindingStore, TransportRecord
from scripts.swarm import store as swarm_store
from tests.events.nats_server import running
from tests.inbox.records_backend import opened

ENDED, MESSAGES = 1200, 40


def _record(number: int) -> TransportRecord:
    execution = f"exe-{number:020x}"
    return TransportRecord(execution, 1, "eng-1@sw", "engineer@1", "t1", f"unix:///run/{execution}", account="alpha")


@pytest.mark.feature("codex-slot-count-reads-held-launches")
def test_a_codex_slot_count_receives_no_message_per_ended_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = tmp_path / "proc"
    proc.mkdir()
    monkeypatch.setattr(account_sessions, "_LAST_HELD", set())
    with running(tmp_path / "nats") as url, opened(url, "slots") as client:
        monkeypatch.setattr(swarm_store, "shared_client", lambda: client)
        monkeypatch.setattr(swarm_store, "redis_client", lambda: client)
        store = swarm_store.RedisStore(client)
        client.sadd(f"{swarm_store.PREFIX}:index", "sw")
        ended = [replace(_record(number), state=EXITED) for number in range(ENDED)]
        client.hset(store.key("sw", RECORDS), mapping={row.execution_id: json.dumps(asdict(row)) for row in ended})
        bindings = BindingStore(store)
        for number in (ENDED, ENDED + 1):
            bindings.put("sw", replace(bindings.reserve("sw", _record(number)), state=CONNECTED))
        received = client.store.records.bus._nc.stats
        before = received["in_msgs"]
        assert account_sessions.codex_sessions_by_account(proc) == {"alpha": 2}
        assert received["in_msgs"] - before < MESSAGES
