import pytest

from scripts.events import redis_state

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("store_type", [redis_state.RedisStateStore, redis_state.AtomicStateStore])
def test_history_trim_is_bounded_and_preserves_current_documents(store_type: type[redis_state.RedisStateStore]) -> None:
    import fakeredis

    from scripts.events import state_history

    client = fakeredis.FakeRedis(decode_responses=True)
    states = store_type(client, "probe", prefix="fixture")
    revision = states.create("doc", b"current")
    history = "fixture:state:probe:history:doc"
    current = client.hget("fixture:state:probe:current", "doc")
    assert isinstance(current, str)
    client.delete(history)
    client.rpush(history, "oldest", "older", "old", "prior", current)
    client.rpush("outside:state:probe:history:doc", "untouched", "untouched", "untouched")
    cursor, removed = state_history.trim_page(client, "fixture", limit=2)
    assert (cursor, removed) == (0, 2)
    assert client.lrange(history, 0, -1) == ["old", "prior", current]
    assert client.hget("fixture:state:probe:current", "doc") == current
    entry = states.get("doc")
    assert entry is not None
    assert entry.revision == revision
    cursor, removed = state_history.trim_page(client, "fixture", cursor=cursor, limit=2)
    assert (cursor, removed) == (0, 1)
    assert client.lrange(history, 0, -1) == ["prior", current]
    assert client.llen("outside:state:probe:history:doc") == 3
    assert state_history.trim_page(client, "fixture") == (0, 0)


@pytest.mark.parametrize(("cursor", "limit"), [(0, 0), (0, 129), (-1, 16)])
def test_trim_refuses_invalid_bounds(cursor: int, limit: int) -> None:
    from scripts.events import state_history

    with pytest.raises(ValueError) as error:
        state_history.trim_page(None, "fixture", cursor=cursor, limit=limit)
    assert str(error.value) == "limit must be between 1 and 128 and cursor must be nonnegative"


@pytest.mark.parametrize("store_type", [redis_state.RedisStateStore, redis_state.AtomicStateStore])
def test_trim_preserves_a_concurrent_state_write(
    store_type: type[redis_state.RedisStateStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    import fakeredis

    from scripts.events import state_history

    client = fakeredis.FakeRedis()
    states = store_type(client, "probe", prefix="fixture")
    revision = states.create("doc", b"prior")
    history = "fixture:state:probe:history:doc"
    client.lpush(history, b"old", b"older")
    evaluate = client.eval

    def concurrent_write(script: str, numkeys: int, *args: bytes | int) -> int:
        if numkeys == 1:
            states.update("doc", b"new", revision)
        return evaluate(script, numkeys, *args)

    monkeypatch.setattr(client, "eval", concurrent_write)
    assert state_history.trim_page(client, "fixture") == (0, 0)
    assert [(row.revision, row.value) for row in states.watch("doc")] == [(1, b"prior"), (2, b"new")]


def test_trim_advances_the_scan_and_honors_the_removal_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    from scripts.events import state_history

    client = fakeredis.FakeRedis()
    first = "fixture:state:probe:history:first"
    second = "fixture:state:probe:history:second"
    client.rpush(first, b"old", b"prior", b"current")
    client.rpush(second, b"old", b"prior", b"current")

    def scan(cursor: int, match: str, count: int) -> tuple[int, list[str]]:
        assert cursor == 7
        assert match == "fixture:state:*:history:*"
        assert count == 16
        return 23, [first, second]

    monkeypatch.setattr(client, "scan", scan)
    assert state_history.trim_page(client, "fixture", cursor=7, limit=1) == (7, 1)
    assert client.lrange(first, 0, -1) == [b"prior", b"current"]
    assert client.lrange(second, 0, -1) == [b"old", b"prior", b"current"]
    assert state_history.trim_page(client, "fixture", cursor=7, limit=128) == (23, 1)
    assert client.lrange(second, 0, -1) == [b"prior", b"current"]


@pytest.mark.parametrize("argv", [[], ["--cursor", "7", "--limit", "2"]])
def test_command_prints_its_resume_cursor(
    argv: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.events import state_history
    from scripts.swarm import store

    client = object()
    monkeypatch.setattr(store, "redis_client", lambda: client)
    monkeypatch.setattr(store, "PREFIX", "fixture")

    def trim(redis: object, prefix: str, cursor: int, limit: int) -> tuple[int, int]:
        assert redis is client
        assert prefix == "fixture"
        assert (cursor, limit) == ((7, 2) if argv else (0, 16))
        return 31, 2

    monkeypatch.setattr(state_history, "trim_page", trim)
    assert state_history.main(argv) == 0
    assert capsys.readouterr().out == '{"cursor": 31, "removed": 2}\n'


def test_command_refuses_an_unavailable_store(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.events import state_history
    from scripts.swarm import store

    def unavailable() -> None:
        raise ConnectionError("Redis is unavailable")

    monkeypatch.setattr(store, "redis_client", unavailable)
    with pytest.raises(ConnectionError) as error:
        state_history.main([])
    assert str(error.value) == "Redis is unavailable"


def test_default_trim_budget_removes_sixteen_entries() -> None:
    import fakeredis

    from scripts.events import state_history

    client = fakeredis.FakeRedis()
    key = "fixture:state:probe:history:doc"
    client.rpush(key, *[str(index) for index in range(20)])
    assert state_history.trim_page(client, "fixture") == (0, 16)
    assert client.lrange(key, 0, -1) == [b"16", b"17", b"18", b"19"]


def test_trim_shares_the_budget_across_histories(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    from scripts.events import state_history

    client = fakeredis.FakeRedis()
    first = "fixture:state:probe:history:first"
    second = "fixture:state:probe:history:second"
    client.rpush(first, b"old", b"prior", b"current")
    client.rpush(second, b"oldest", b"older", b"old", b"prior", b"current")
    monkeypatch.setattr(client, "scan", lambda *args, **kwargs: (0, [first, second]))
    assert state_history.trim_page(client, "fixture", limit=2) == (0, 2)
    assert client.lrange(first, 0, -1) == [b"prior", b"current"]
    assert client.lrange(second, 0, -1) == [b"older", b"old", b"prior", b"current"]


def test_command_explains_resuming_bounded_cleanup(capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.events import state_history

    with pytest.raises(SystemExit) as error:
        state_history.main(["--help"])
    assert error.value.code == 0
    paragraphs = capsys.readouterr().out.split("\n\n")
    assert paragraphs[1] == "Trim one Redis state history scan page without reading documents"
    assert " ".join(paragraphs[-1].split()) == (
        "Repeat with the returned cursor. Finish only when both cursor and removed are zero."
    )
