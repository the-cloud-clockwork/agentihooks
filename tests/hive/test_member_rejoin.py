"""A member daemon whose hive left the index asks the hub to index it again and keeps the settings its record had."""

from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager, nullcontext
from typing import Any

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.hive import auth, cli, daemon, hive_state, purge, registry

pytestmark = pytest.mark.unit

SETTINGS = [
    "name=hive-ab23",
    "made-as=swarm-hive-003",
    "ephemeral=yes",
    "capabilities=anton",
    "master-swarms=rig",
    "max-agents=48",
]
CHART = {
    "name": "hive-ab23",
    "made_as": "swarm-hive-003",
    "ephemeral": "yes",
    "capabilities": ["anton"],
    "master_swarms": ["rig"],
}
REPORT = {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> Any:
    from tests.store_double import StoreDouble

    client = StoreDouble()
    monkeypatch.setattr(daemon, "observe", lambda **kwargs: REPORT)
    monkeypatch.setattr(cli, "refresh_lock", lambda environ: nullcontext())
    registry.update(client, "machine", SETTINGS)
    hive_state.indexed(client, "machine", True)
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "machine")
    return client


@pytest.mark.feature("hive-member-rejoins-the-index")
def test_a_beating_member_missing_from_the_index_is_indexed_again_with_its_settings(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The member's next beat after a purge refreshes through the hub, rewrites the settings it held rather than
    defaults, and reconnects so the daemon talks Redis on the refreshed credential."""
    from redis.exceptions import ConnectionError

    refreshed: list[str] = []

    def refresh(environ: MutableMapping[str, str]) -> str:
        member = environ["AGENTIHOOKS_HIVE_ID"]
        refreshed.append(member)
        hive_state.indexed(redis, member, True)
        return member

    monkeypatch.setattr(cli, "refresh_env", refresh)
    daemon.beat(redis, "machine")
    assert refreshed == []
    purge.forget(redis, "machine")
    assert "machine" not in hive_state.index(redis)
    with pytest.raises(ConnectionError, match="rejoined the hive index"):
        daemon.beat(redis, "machine")
    assert refreshed == ["machine"]
    assert "machine" in hive_state.index(redis)
    record = registry.show(redis, "machine")
    assert record is not None
    assert {field: record[field] for field in CHART} == CHART
    assert record["max_agents"] == 48
    assert record["heartbeat_at"] > 0


@pytest.mark.feature("hive-member-rejoins-the-index")
@pytest.mark.parametrize(
    "failure", [auth.HiveError("the hive is unreachable"), OSError("disk full"), KeyError("redis_url")]
)
def test_a_failed_rejoin_says_why_and_the_beat_goes_on(
    redis: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: Exception
) -> None:
    """A refresh the hub refuses or the host cannot save leaves the beat running and names the failure."""

    def refuse(environ: MutableMapping[str, str]) -> str:
        raise failure

    monkeypatch.setattr(cli, "refresh_env", refuse)
    hive_state.indexed(redis, "machine", False)
    daemon.beat(redis, "machine")
    assert f"hive machine is missing from the hive index and its refresh failed ({failure})" in capsys.readouterr().err
    record = registry.show(redis, "machine")
    assert record is not None and record["heartbeat_at"] > 0


@pytest.mark.feature("hive-member-rejoins-the-index")
def test_a_bad_index_record_fails_the_rejoin_read_and_the_beat_goes_on(
    redis: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A real, malformed index record raises a JSON error out of the rejoin's own read; the beat is not lost."""
    import base64
    import json

    store = hive_state.records(redis, hive_state.INDEX)
    assert isinstance(store, RedisStateStore)
    row = json.dumps({"revision": 1, "value": base64.b64encode(b"not json").decode()})
    redis.hset(store.watch_key, hive_state.INDEX, row)
    daemon._rejoin(redis, "machine")
    assert "hive machine is missing from the hive index and its refresh failed" in capsys.readouterr().err


@pytest.mark.feature("hive-member-rejoins-the-index")
def test_a_member_indexed_by_another_refresh_while_it_waited_for_the_lock_refreshes_nothing(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The index is read again under the refresh lock, so a second refresh never retires the first one's password."""

    @contextmanager
    def other_refresh(environ: MutableMapping[str, str]) -> Iterator[None]:
        hive_state.indexed(redis, "machine", True)
        yield

    def refresh(environ: MutableMapping[str, str]) -> str:
        pytest.fail("refreshed twice")

    monkeypatch.setattr(cli, "refresh_lock", other_refresh)
    monkeypatch.setattr(cli, "refresh_env", refresh)
    hive_state.indexed(redis, "machine", False)
    daemon.beat(redis, "machine")
    assert "machine" in hive_state.index(redis)
