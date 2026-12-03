from typing import Any

import fakeredis
import pytest
from redis import Redis
from redis.exceptions import NoPermissionError

from scripts.hive import daemon
from scripts.hive.daemon_failures import WriteFailures


@pytest.mark.feature("hive-daemon-survives-refused-write")
@pytest.mark.parametrize(
    ("args", "keys"),
    [
        (("SET", "key-one", "private-value"), ("key-one",)),
        (("DEL", "key-one", "key-two"), ("key-one", "key-two")),
        (("HINCRBY", "key-one", "private-field", 1), ("key-one",)),
        (("EVAL", "private-script", 2, "key-one", "key-two", "private-value"), ("key-one", "key-two")),
        (
            ("XREADGROUP", "GROUP", "private-group", "private-consumer", "STREAMS", "key-one", "key-two", ">", ">"),
            ("key-one", "key-two"),
        ),
        (("PING", "private-value"), ()),
        (("SET",), ()),
        (("set", "key-one", "private-value"), ("key-one",)),
        (("EVAL", "private-script"), ()),
        (("XREADGROUP", "GROUP"), ()),
    ],
)
def test_refused_commands_report_only_their_actual_keys(
    monkeypatch: pytest.MonkeyPatch, args: tuple[Any, ...], keys: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(Redis, "execute_command", lambda *args, **kwargs: _refused())
    client, _ = daemon.clients(fakeredis.FakeRedis(decode_responses=True))
    failures = WriteFailures()

    def write() -> None:
        client.execute_command(*args)

    assert not failures.step("beat", write)
    error = failures.active["beat"]["error"]
    for key in keys:
        assert key in error
    assert "private-" not in error
    assert error in capsys.readouterr().err
    if keys:
        assert error.endswith(f"Redis {args[0]} keys: {', '.join(keys)}")
    else:
        assert "Redis " not in error


def _refused() -> None:
    raise NoPermissionError("No permissions to access a key")


@pytest.mark.feature("hive-daemon-survives-refused-write")
def test_command_context_preserves_successful_redis_replies() -> None:
    client, waiter = daemon.clients(fakeredis.FakeRedis(decode_responses=True))
    assert client.set("key", "value")
    assert waiter.get("key") == "value"
