"""Master hive list: the swarm setting that orders the hives a master may run on."""

from typing import Any

import pytest


def store() -> Any:
    import fakeredis

    from scripts.swarm.store import RedisStore, SwarmConfig

    found = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    found.create(SwarmConfig("sw", "/repo", 1, 1))
    return found


@pytest.mark.feature("master-hive-list-config")
def test_the_list_is_empty_by_default_and_survives_a_round_trip() -> None:
    swarm = store()
    assert swarm.config("sw").master_hives == []
    swarm.update("sw", master_hives=["root", "swarm-hive-001"])
    assert swarm.config("sw").master_hives == ["root", "swarm-hive-001"]


@pytest.mark.feature("master-hive-list-config")
def test_an_old_config_without_the_field_reads_an_empty_list() -> None:
    swarm = store()
    swarm.redis.hdel(swarm.key("sw", "config"), "master_hives")
    assert swarm.config("sw").master_hives == []


@pytest.mark.feature("master-hive-list-config")
@pytest.mark.parametrize("listed", [["root", "root"], ["bad name"], [""]])
def test_a_duplicate_or_malformed_hive_is_refused(listed: list[str]) -> None:
    from scripts.swarm.store import SwarmConfig, SwarmError

    with pytest.raises(SwarmError, match="^master hives must be distinct hive names$"):
        SwarmConfig("sw", "/repo", 1, 1, master_hives=listed)


@pytest.mark.feature("master-hive-list-config")
@pytest.mark.parametrize(
    ("value", "listed"),
    [("root", ["root"]), ("root, swarm-hive-001", ["root", "swarm-hive-001"]), ("none", []), ("", [])],
)
def test_the_set_command_reads_a_comma_list(value: str, listed: list[str]) -> None:
    from scripts.swarm import cli

    assert cli.CONFIG_KEYS["master-hives"] == "master_hives"
    assert store().update("sw", master_hives=cli.config_value("master-hives", value)).master_hives == listed


@pytest.mark.feature("master-hive-list-config")
def test_the_set_command_reports_the_saved_list(capsys: pytest.CaptureFixture[str]) -> None:
    import argparse
    import json

    from scripts.swarm import cli

    swarm = store()
    cli.cmd_set(swarm, argparse.Namespace(slug="sw", pairs=["master-hives=root,swarm-hive-001"]))
    assert json.loads(capsys.readouterr().out)["master_hives"] == ["root", "swarm-hive-001"]
