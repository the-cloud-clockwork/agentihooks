"""The lease renewal and the refused login warning of a hive serve the other swarms beside one with no readable settings."""

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts import master_claude_login as login
from scripts import openbao_kv
from scripts.hive import create, front_beat, lanes, scope, workstation
from scripts.hive import master_login_recovery as recovery
from scripts.hive.spoke import Spoke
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


@pytest.fixture
def tools(swarms: RedisStore) -> Any:
    settings = {"hive_placement": "True", "repo": "x/served"}
    swarms.redis.hset(swarms.key(SERVED, "config"), mapping=settings)
    return SimpleNamespace(redis=swarms.redis, environ={})


def _bus() -> Mock:
    bus = Mock()
    bus.for_swarm.return_value = bus
    return bus


def _slugs(spokes: list[Spoke]) -> list[str]:
    return [cast(SwarmConfig, spoke.config.swarm).slug for spoke in spokes]


@pytest.mark.feature("passes-beside-unreadable-swarm")
def test_a_hive_is_created_for_a_placing_swarm_beside_an_unreadable_one(
    tools: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    create._placing(tools)
    assert capsys.readouterr().err.count(f"swarm {GHOST} left out") == 1


@pytest.mark.feature("passes-beside-unreadable-swarm")
def test_a_new_hive_lists_the_repositories_of_the_readable_swarms(
    tools: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    assert create._swarm_repos(tools) == ["x/served"]
    assert capsys.readouterr().err.count(f"swarm {GHOST} left out") == 1


@pytest.mark.feature("passes-beside-unreadable-swarm")
def test_the_master_spokes_serve_the_other_swarm_and_name_the_unreadable_one_once(
    swarms: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    held: dict[str, Spoke] = {}
    passes = [workstation.spokes(swarms, _bus(), Mock(), HIVE, held) for _ in range(2)]
    assert [_slugs(spokes) for spokes in passes] == [[SERVED]] * 2
    assert passes[0][0] is passes[1][0]
    assert capsys.readouterr().err.count(f"swarm {GHOST} left out") == 1


@pytest.mark.feature("passes-beside-unreadable-swarm")
def test_the_lane_spokes_serve_the_other_swarm_once_settings_go_after_their_first_read(
    swarms: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    read, asked = RedisStore.config, list[str]()

    def config(store: RedisStore, slug: str) -> SwarmConfig:
        asked.append(slug)
        return SwarmConfig(GHOST, "/repo", 1, 0) if asked == [GHOST] else read(store, slug)

    monkeypatch.setattr(RedisStore, "config", config)
    held: dict[Any, Any] = {}
    passes = [lanes.spokes(swarms, _bus(), Mock(), HIVE, ("eng",), held) for _ in range(3)]
    assert [_slugs(spokes) for spokes in passes] == [[GHOST, SERVED], [SERVED], [SERVED]]
    assert capsys.readouterr().err.count(f"swarm {GHOST} left out") == 1


@pytest.mark.feature("passes-beside-unreadable-swarm")
@pytest.mark.parametrize("reader", ["placing", "repositories", "master spokes", "lane spokes"])
def test_a_store_that_does_not_answer_still_fails_the_creation_and_the_spokes(
    swarms: RedisStore, tools: Any, monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    readers: dict[str, Callable[[], object]] = {
        "placing": lambda: create._placing(tools),
        "repositories": lambda: create._swarm_repos(tools),
        "master spokes": lambda: workstation.spokes(swarms, _bus(), Mock(), HIVE, {}),
        "lane spokes": lambda: lanes.spokes(swarms, _bus(), Mock(), HIVE, ("eng",), {}),
    }
    monkeypatch.setattr(RedisStore, "config", Mock(side_effect=StoreSilent("no answer")))
    with pytest.raises(StoreSilent, match="no answer"):
        readers[reader]()
