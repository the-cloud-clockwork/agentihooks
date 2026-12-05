import os
import re
import tomllib
from pathlib import Path

import pytest
import redis
import redis.utils
from packaging.requirements import Requirement
from redis._parsers.hiredis import _HiredisParser

from scripts.swarm import store


@pytest.mark.feature("redis-hiredis-parser")
def test_redis_dependency_installs_hiredis() -> None:
    root = Path(__file__).resolve().parents[2]
    project = tomllib.loads((root / "pyproject.toml").read_text())
    requirements = [Requirement(value) for value in project["project"]["dependencies"]]
    dependency = next(value for value in requirements if value.name == "redis")

    assert "hiredis" in dependency.extras


@pytest.mark.feature("redis-hiredis-parser")
@pytest.mark.parametrize(
    "lock",
    ["docker/swarm/requirements.lock", "docker/swarm-node/requirements.lock", ".github/test-requirements.lock"],
)
def test_every_installation_lock_contains_hiredis(lock: str) -> None:
    root = Path(__file__).resolve().parents[2]

    assert re.search(r"^hiredis==", (root / lock).read_text(), re.MULTILINE)


@pytest.mark.feature("redis-hiredis-parser")
def test_pooled_client_uses_hiredis_parser() -> None:
    assert redis.utils.HIREDIS_AVAILABLE
    client = store._pooled_client(redis.Redis.from_url, "redis://localhost:1/15", os.getpid())
    connection = client.connection_pool.make_connection()

    assert isinstance(connection._parser, _HiredisParser)
    assert connection.encoder.decode_responses is True
    assert connection.socket_connect_timeout == 3
    assert connection.socket_timeout == 10
