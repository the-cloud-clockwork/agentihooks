"""A hive starts and serves the other swarms while one name of the index has no readable settings."""

from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import config
from scripts.storage.errors import StoreGone, StoreSilent
from scripts.swarm import readable_swarms
from scripts.swarm.store import PREFIX, RedisStore, SwarmConfig, Unreachable
from tests.hive.test_daemon_catalog_read import CATALOG, _drive
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

INDEX = f"{PREFIX}:index"
SERVED = "github.com/owner/served"
GHOST = "github.com/owner/ghost"


@pytest.fixture(autouse=True)
def nothing_named_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readable_swarms, "_LEFT_OUT", set())


@pytest.fixture
def redis() -> Any:
    double = StoreDouble()
    RedisStore(double).create(SwarmConfig("served", SERVED, 1, 0, "running"))
    return double


@pytest.fixture
def listed(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The repositories each published snapshot was made with."""
    found: list[list[str]] = []

    def snapshot(
        environ: dict[str, str], home: Path, state: Path, repos: list[str], shared: frozenset[str]
    ) -> dict[str, list[str]]:
        found.append(repos)
        return {}

    monkeypatch.setattr(config, "snapshot", snapshot)
    return found


def _publish(redis: Any) -> None:
    redis.delete(config._key("pod"))
    config.publish(redis, "pod", [GHOST, SERVED])


@pytest.mark.feature("hive-starts-beside-unreadable-swarm")
def test_the_daemon_beats_on_beside_a_swarm_without_settings(
    redis: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    redis.sadd(INDEX, "ghost-of-the-loop")
    drive = _drive(monkeypatch, lambda bao, path: (CATALOG, 4), beats=3, redis=redis)
    assert len(drive["finished"]) == len(drive["heartbeats"]) == 3
    assert config.read(redis, "machine") is not None
    assert redis.smembers(INDEX) == {"ghost-of-the-loop", "served"}
    assert capsys.readouterr().err.count("swarm ghost-of-the-loop left out") == 1


@pytest.mark.feature("hive-starts-beside-unreadable-swarm")
@pytest.mark.parametrize(
    ("slug", "settings"), [("without-settings", {}), ("half-written", {"slug": "half-written"})], ids=["none", "half"]
)
def test_the_snapshot_names_an_unreadable_swarm_once_until_it_reads_again(
    redis: Any, listed: list[list[str]], capsys: pytest.CaptureFixture[str], slug: str, settings: dict[str, str]
) -> None:
    redis.sadd(INDEX, slug)
    key = RedisStore(redis).key(slug, "config")
    if settings:
        redis.hset(key, mapping=settings)
    _publish(redis)
    _publish(redis)
    assert listed == [[SERVED]] * 2
    assert capsys.readouterr().err.count(f"swarm {slug} left out") == 1
    whole = {"slug": slug, "repo": GHOST, "max_eng": "1", "max_ci": "0", "state": "running"}
    redis.hset(key, mapping=whole)
    _publish(redis)
    assert listed[-1] == [GHOST, SERVED]
    assert capsys.readouterr().err == ""
    redis.delete(key)
    _publish(redis)
    assert listed[-1] == [SERVED]
    assert capsys.readouterr().err.count(f"swarm {slug} left out") == 1


@pytest.mark.feature("hive-starts-beside-unreadable-swarm")
def test_an_unreadable_swarm_that_left_the_index_is_named_again_when_it_is_back(
    redis: Any, listed: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    redis.sadd(INDEX, "comes-back")
    _publish(redis)
    redis.srem(INDEX, "comes-back")
    _publish(redis)
    redis.sadd(INDEX, "comes-back")
    _publish(redis)
    assert listed == [[SERVED]] * 3
    assert capsys.readouterr().err.count("swarm comes-back left out") == 2


@pytest.mark.feature("hive-starts-beside-unreadable-swarm")
@pytest.mark.parametrize("error", [StoreGone, StoreSilent, Unreachable])
def test_a_store_that_does_not_answer_is_no_missing_swarm(
    redis: Any,
    listed: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: type[Exception],
) -> None:
    monkeypatch.setattr(RedisStore, "config", Mock(side_effect=error("no answer")))
    with pytest.raises(error, match="no answer"):
        _publish(redis)
    assert listed == []
    assert "left out" not in capsys.readouterr().err
