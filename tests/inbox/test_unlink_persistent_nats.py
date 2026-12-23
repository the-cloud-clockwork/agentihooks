from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.inbox.record_step import unlink_persistent
from tests.events.nats_server import running
from tests.inbox.records_backend import opened

pytestmark = pytest.mark.xdist_group("nats-inbox")


@pytest.fixture(params=["redis", "records"])
def client(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Any]:
    import fakeredis

    if request.param == "redis":
        yield fakeredis.FakeRedis(decode_responses=True)
        return
    with running(tmp_path / "nats") as url, opened(url, "unlinks") as records:
        yield records


@pytest.mark.feature("record-step-unlink")
def test_a_list_without_an_end_is_removed(client: Any) -> None:
    client.rpush("wake", "one")
    client.rpush("beside", "one")
    unlink_persistent(client, "wake")
    assert client.exists("wake") == 0
    assert client.lrange("beside", 0, -1) == ["one"]


@pytest.mark.feature("record-step-unlink")
def test_a_key_with_an_end_or_of_another_type_stays(client: Any) -> None:
    client.rpush("ending", "one")
    client.expire("ending", 3600)
    client.set("text", "one")
    client.hset("hash", "field", "one")
    for key in ("ending", "text", "hash"):
        unlink_persistent(client, key)
    assert client.lrange("ending", 0, -1) == ["one"]
    assert client.ttl("ending") > 0
    assert client.get("text") == "one"
    assert client.hgetall("hash") == {"field": "one"}
