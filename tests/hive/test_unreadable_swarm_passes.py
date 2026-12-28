"""The lease renewal and the refused login warning of a hive serve the other swarms beside one with no readable settings."""

from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import master_claude_login as login
from scripts import openbao_kv
from scripts.hive import front_beat, scope
from scripts.hive import master_login_recovery as recovery
from scripts.inbox import store as inbox_store
from scripts.routing import login_schedule
from scripts.storage.errors import StoreGone, StoreSilent
from scripts.swarm import readable_swarms
from scripts.swarm.store import MASTER, PREFIX, AgentRecord, RedisStore, SwarmConfig, Unreachable
from scripts.swarm_v2 import lease_file, stand_in
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

RENEW = front_beat.renew
HIVE, GHOST, SERVED = "root", "a-ghost", "served"
SILENCES = [StoreGone, StoreSilent, Unreachable]


@pytest.fixture
def swarms(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> RedisStore:
    """Two swarms whose front doors run on this hive; the one that is read first has lost its settings."""
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setattr(readable_swarms, "_LEFT_OUT", set())
    store = RedisStore(StoreDouble())
    for slug in (GHOST, SERVED):
        store.create(SwarmConfig(slug, "/repo", 1, 0, "running"))
        name, seat = store.next_name(slug, MASTER), f"{MASTER}@{slug}"
        store.start_execution(
            slug, AgentRecord(name, MASTER, MASTER, seat=seat, hive=HIVE, runtime_target={"host_id": HIVE})
        )
        store.seats.occupy(seat, name, 1)
    store.redis.delete(store.key(GHOST, "config"))
    return store


@pytest.fixture
def sent(swarms: RedisStore, monkeypatch: pytest.MonkeyPatch) -> Mock:
    """The items the keeper pass sends about one stored login whose renewal key the service refused."""
    inbox = Mock()
    monkeypatch.setattr(inbox_store, "connect", Mock(return_value=inbox))
    monkeypatch.setattr(login_schedule.store, "connect", lambda: swarms)
    monkeypatch.setattr(scope, "member", lambda environ=None: "")
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: object())
    monkeypatch.setattr(login, "numbers", lambda: [1])
    monkeypatch.setattr(login, "stored", lambda bao, number: {"grant": "held", login.REFUSED: "0123456789ab"})
    monkeypatch.setattr(login, "login_account", lambda number, copy: "masteratexample_com")
    monkeypatch.setattr(login, "marked", lambda copy: True)
    monkeypatch.setattr(login, "tend_all", lambda environ: {})
    monkeypatch.setattr(login, "share_history", lambda bao: None)
    monkeypatch.setattr(recovery, "_snapshot", (0.0, {}))
    monkeypatch.setattr(recovery, "_told", set[str]())
    return inbox.send


@pytest.mark.feature("passes-beside-unreadable-swarm")
def test_the_lease_of_the_other_front_door_is_renewed_and_the_unreadable_swarm_is_named_once(
    swarms: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    for _ in range(2):
        RENEW(swarms.redis, HIVE)
    assert stand_in.leased_by(swarms.redis, SERVED) == HIVE
    assert lease_file.read(SERVED)
    assert stand_in.leased_by(swarms.redis, GHOST) == ""
    assert lease_file.read(GHOST) is None
    assert capsys.readouterr().err.count(f"swarm {GHOST} left out") == 1
    assert swarms.redis.smembers(f"{PREFIX}:index") == {GHOST, SERVED}


@pytest.mark.feature("passes-beside-unreadable-swarm")
def test_the_other_front_door_is_told_of_a_refused_login_and_the_unreadable_swarm_is_named_once(
    sent: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for _ in range(2):
        monkeypatch.setattr(recovery, "_told", set[str]())
        recovery.refresh({})
    assert [call.args[1] for call in sent.call_args_list] == [f"{MASTER}@{SERVED}"] * 2
    assert "slot 1 (masteratexample_com)" in sent.call_args.args[2]
    assert capsys.readouterr().err.count(f"swarm {GHOST} left out") == 1


@pytest.mark.feature("passes-beside-unreadable-swarm")
@pytest.mark.parametrize("error", SILENCES)
def test_a_store_that_does_not_answer_still_fails_both_passes(
    swarms: RedisStore,
    sent: Mock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: type[Exception],
) -> None:
    def silent(*args: Any) -> SwarmConfig:
        raise error("no answer")

    monkeypatch.setattr(RedisStore, "config", silent)
    with pytest.raises(error, match="no answer"):
        RENEW(swarms.redis, HIVE)
    with pytest.raises(error, match="no answer"):
        recovery.refresh({})
    assert sent.call_count == 0
    assert lease_file.read(SERVED) is None
    assert "left out" not in capsys.readouterr().err
