from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import daemon


@pytest.mark.feature("hive-daemon-survives-refused-write")
@pytest.mark.parametrize(
    ("args", "keys"),
    [
        (("SET", "key-one", "private-value"), ("key-one",)),
        (("GET", "key-one"), ("key-one",)),
        (("DEL", "key-one", "key-two"), ("key-one", "key-two")),
        (("UNLINK", "key-one", "key-two"), ("key-one", "key-two")),
        (("MGET", "key-one", "key-two"), ("key-one", "key-two")),
        (("WATCH", "key-one", "key-two"), ("key-one", "key-two")),
        (("EVALSHA", "private-script", 2, "key-one", "key-two", "private-value"), ("key-one", "key-two")),
        (("XREAD", "STREAMS", "key-one", "key-two", "0", "0"), ("key-one", "key-two")),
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
    import fakeredis
    from redis import Redis

    from scripts.hive.daemon_failures import WriteFailures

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
    from redis.exceptions import NoPermissionError

    raise NoPermissionError("No permissions to access a key")


@pytest.mark.feature("hive-daemon-survives-refused-write")
def test_command_context_preserves_successful_redis_replies() -> None:
    import fakeredis

    client, waiter = daemon.clients(fakeredis.FakeRedis(decode_responses=True))
    assert client.set("key", "value")
    assert waiter.get("key") == "value"


@pytest.mark.feature("hive-daemon-survives-refused-write")
def test_command_context_preserves_client_options_and_identity() -> None:
    from scripts.hive import redis_context

    reply = object()
    execute = Mock(return_value=reply)
    client = Mock(execute_command=execute)
    assert redis_context.contextual(client) is client
    assert client.execute_command("GET", "key", decode=False) is reply
    execute.assert_called_once_with("GET", "key", decode=False)


@pytest.mark.feature("hive-daemon-survives-refused-write")
@pytest.mark.parametrize("command", ["EVAL", "EVALSHA"])
def test_a_malformed_script_key_count_keeps_its_programming_error(command: str) -> None:
    from scripts.hive.redis_context import command_keys

    with pytest.raises(ValueError):
        command_keys((command, "private-script", "invalid"))
