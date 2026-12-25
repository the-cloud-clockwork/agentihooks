"""Which store a process keeps the swarm's keys in when its settings name one, name a Redis address or name nothing."""

import pytest

from scripts.events import config
from scripts.swarm import store

pytestmark = [pytest.mark.unit, pytest.mark.feature("stack-starts-on-records")]

ADDRESSES = ("REDIS_URL", "AGENTIHOOKS_SWARM_REDIS_URL", "AGENTIHOOKS_HIVE_REDIS_URL")


def test_a_process_with_nothing_set_keeps_its_keys_in_records() -> None:
    assert config.on_records({}) is True


@pytest.mark.parametrize("name", ADDRESSES)
def test_a_process_that_names_a_redis_address_keeps_redis(name: str) -> None:
    assert config.on_records({name: "redis://swarm:6379/0"}) is False
    assert config.on_records({name: ""}) is True


@pytest.mark.parametrize(("setting", "records"), [("records", True), ("redis", False)])
def test_the_store_setting_wins_over_an_address(setting: str, records: bool) -> None:
    named = {config.STORE_ENV: setting, "AGENTIHOOKS_SWARM_REDIS_URL": "redis://swarm:6379/0"}
    assert config.on_records(named) is records
    assert config.on_records({config.STORE_ENV: setting}) is records


def test_a_child_process_gets_no_redis_address_its_parent_does_not_name() -> None:
    assert store.child_environ({"MARK": "kept"}) == {"MARK": "kept"}
    named = {"AGENTIHOOKS_DEPLOYMENT": "local", "REDIS_URL": "redis://hooks:6379/0"}
    assert store.child_environ(named) == {**named, "AGENTIHOOKS_SWARM_REDIS_URL": store.DEFAULT_URL}
