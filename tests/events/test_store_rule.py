"""Where the swarm keeps its keys when a process sets everything, one address or nothing."""

import pytest

from scripts.events import config
from scripts.scheduler import service
from scripts.storage.errors import StoreGone

NATS = {"AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": "nats://nats:4222"}
ADDRESSES = ("REDIS_URL", "AGENTIHOOKS_SWARM_REDIS_URL", "AGENTIHOOKS_HIVE_REDIS_URL")


@pytest.mark.feature("stack-starts-on-records")
def test_nothing_set_means_nats_records() -> None:
    assert config.on_records({})
    assert config.on_records({"AGENTIHOOKS_SWARM_STORE": "", "REDIS_URL": ""})


@pytest.mark.feature("stack-starts-on-records")
@pytest.mark.parametrize("name", ADDRESSES)
def test_a_named_redis_with_no_store_is_refused_with_the_release_that_moves_its_keys(name: str) -> None:
    named = {name: "redis://keys.example:6379/0"}
    assert not config.on_records(named)
    for refuses in (config.refuse_redis, config.store_environ):
        with pytest.raises(StoreGone, match="release 2.17.1581, the last one that carries the move command") as refused:
            refuses(named)
        assert "keys.example" not in str(refused.value)


@pytest.mark.feature("stack-starts-on-records")
@pytest.mark.parametrize("name", ADDRESSES)
def test_an_explicit_store_wins_over_a_named_address(name: str) -> None:
    chosen = {name: "redis://keys.example:6379/0", "AGENTIHOOKS_SWARM_STORE": "records"}
    assert config.on_records(chosen)
    config.refuse_redis(chosen)
    assert config.store_environ({**chosen, **NATS}) == {**chosen, **NATS}


@pytest.mark.feature("stack-starts-on-records")
def test_a_store_other_than_records_is_refused() -> None:
    with pytest.raises(StoreGone, match="release 2.17.1581"):
        config.refuse_redis({"AGENTIHOOKS_SWARM_STORE": "redis"})


@pytest.mark.feature("stack-starts-on-records")
def test_only_the_create_setting_lets_a_process_open_a_fresh_store() -> None:
    assert not config.creates_store(NATS)
    assert config.creates_store({**NATS, "AGENTIHOOKS_SWARM_STORE_CREATE": "1"})


@pytest.mark.feature("stack-starts-on-records")
@pytest.mark.parametrize("name", ADDRESSES)
def test_a_process_that_names_a_redis_address_never_opens_a_fresh_store(name: str) -> None:
    named = {**NATS, "AGENTIHOOKS_SWARM_STORE_CREATE": "1", name: "redis://keys.example:6379/0"}
    assert not config.creates_store(named)
    assert not config.creates_store({**named, "AGENTIHOOKS_SWARM_STORE": "records"})


@pytest.mark.feature("stack-starts-on-records")
def test_a_host_with_no_store_settings_starts_no_scheduler(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "machine_lock", lambda *_args, **_more: pytest.fail("the scheduler was started"))
    assert service.ensure_running({}) is False


@pytest.mark.feature("stack-starts-on-records")
@pytest.mark.parametrize("name", ADDRESSES)
def test_a_process_that_names_a_redis_and_no_store_starts_no_scheduler(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "machine_lock", lambda *_args, **_more: pytest.fail("the scheduler was started"))
    assert service.ensure_running({name: "redis://keys.example:6379/0"}) is False
