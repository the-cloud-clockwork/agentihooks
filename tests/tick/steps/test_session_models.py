import json
from typing import Any
from unittest.mock import patch

import fakeredis
import pytest

from scripts.hive import auth, scope
from scripts.swarm import fencing, session_model
from scripts.swarm.naming import NameRegistry
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick.steps import agents


@pytest.fixture(params=[False, True], ids=["document", "records"])
def store(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> RedisStore:
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    monkeypatch.setenv("SWARM_HOST_PROJECTION_ENABLED", "true")
    result = RedisStore(fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True))
    result.create(SwarmConfig("fixture", ".", 2, 0, state="running"))
    if request.param:
        fencing.migrate_records(result, "fixture", writers_upgraded=True)
    return result


def _join(redis: Any, member: str) -> None:
    redis.hset(f"{auth.PREFIX}:member:{member}", mapping={"name": member, "ledger": "digest"})
    redis.sadd(auth.INDEX, member)


def _agent(store: RedisStore, hive: str = "m1") -> str:
    name = store.next_name("fixture", "eng")
    store.start_execution(
        "fixture",
        AgentRecord(
            name,
            "eng",
            "task",
            model="opus",
            effort="high",
            started_at=1,
            hive=hive,
            seat=f"eng-{name.rsplit('-', 1)[-1]}@fixture",
        ),
    )
    return name


def _reports(store: RedisStore, monkeypatch: pytest.MonkeyPatch, placement: str) -> tuple[list[str], dict[str, Any]]:
    _join(store.redis, "m1")
    remote = _agent(store)
    local = _agent(store, "")
    unjoined = _agent(store, "unknown")
    absent = _agent(store)
    registry = NameRegistry(store.redis)
    alias = "legacy-agent"
    store.redis.set(registry.key("alias", alias), remote)
    if placement == "missing":
        store.redis.hdel(store.key("fixture", "hosts"), remote, local, unjoined, absent)
    if placement == "disabled":
        store.redis.hset(store.key("fixture", "hosts"), remote, "unknown")
        monkeypatch.setenv("SWARM_HOST_PROJECTION_ENABLED", "false")
    if placement == "member":
        monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "m1")
        monkeypatch.setenv("AGENTIHOOKS_SWARM_REDIS_URL", "redis://member.invalid")
        monkeypatch.setenv("AGENTIHOOKS_HIVE_REDIS_URL", "redis://member.invalid")
    reports = {
        remote: {"model": "claude-opus-5-5", "effort": "xhigh", "at": 3},
        local: {"model": "sonnet", "effort": "high", "at": 4},
        unjoined: {"model": "gpt-5.3-codex", "effort": "medium", "at": 5},
    }
    for name, hive in ((remote, "m1"), (local, ""), (unjoined, "")):
        world = "m1" if placement == "member" else hive
        store.redis.set(f"{scope.root(world)}:swarm:fixture:session-model:{name}", json.dumps(reports[name]))
    store.redis.set(f"{scope.root('m1')}:swarm:fixture:session-model:{absent}", "")
    return [remote, alias, local, unjoined, absent, "missing-agent"], {
        **reports,
        alias: reports[remote],
        absent: None,
        "missing-agent": None,
    }


@pytest.mark.feature("swarm-tick-agents-session-models")
@pytest.mark.parametrize("placement", ["projected", "missing", "disabled", "member"])
def test_single_model_reads_preserve_aliases_and_host_scope(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, placement: str
) -> None:
    names, expected = _reports(store, monkeypatch, placement)
    with scope.one_pass():
        assert {name: session_model.get(store.redis, "fixture", name) for name in names} == expected


@pytest.mark.feature("swarm-tick-agents-session-models")
@pytest.mark.parametrize("placement", ["projected", "missing", "disabled", "member"])
def test_batch_model_reads_equal_single_reads(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, placement: str
) -> None:
    names, expected = _reports(store, monkeypatch, placement)
    with scope.one_pass():
        single = {name: session_model.get(store.redis, "fixture", name) for name in names}
        assert session_model.get_many(store.redis, "fixture", names) == single == expected


@pytest.mark.feature("swarm-tick-agents-session-models")
@pytest.mark.parametrize("flag", ["false", "0", "no", "off", " FALSE "])
def test_batch_model_reads_honor_disabled_projection_spellings(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    names, expected = _reports(store, monkeypatch, "disabled")
    monkeypatch.setenv("SWARM_HOST_PROJECTION_ENABLED", flag)
    with scope.one_pass():
        assert session_model.get_many(store.redis, "fixture", names) == expected


@pytest.mark.feature("swarm-tick-agents-session-models")
def test_batch_model_reads_preserve_json_errors(store: RedisStore) -> None:
    name = _agent(store, "")
    store.redis.set(session_model.key(store.redis, "fixture", name), "{")
    with pytest.raises(json.JSONDecodeError):
        session_model.get(store.redis, "fixture", name)
    with pytest.raises(json.JSONDecodeError):
        session_model.get_many(store.redis, "fixture", [name])


@pytest.mark.feature("swarm-tick-agents-session-models")
def test_a_listed_agent_without_an_execution_reads_shared_models(store: RedisStore) -> None:
    _join(store.redis, "m1")
    name = store.next_name("fixture", "eng")
    store.put_agent("fixture", AgentRecord(name, "eng", "task"))
    store.redis.hdel(store.key("fixture", "hosts"), name)
    report = {"model": "opus", "effort": "high", "at": 3}
    store.redis.set(f"{scope.root('')}:swarm:fixture:session-model:{name}", json.dumps(report))
    with scope.one_pass():
        assert store.execution_registry.hive("fixture", name) == ""
        assert session_model.get(store.redis, "fixture", name) == report
        assert session_model.get_many(store.redis, "fixture", [name]) == {name: report}


def _count(redis: Any, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    issued: list[Any] = []
    direct = redis.execute_command
    opened = redis.pipeline

    def command(*args: Any, **kwargs: Any) -> Any:
        issued.append(args[0])
        return direct(*args, **kwargs)

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = opened(*args, **kwargs)
        run = pipe.execute

        def execute(*inner: Any, **options: Any) -> Any:
            issued.append(tuple(entry[0][0] for entry in pipe.command_stack))
            return run(*inner, **options)

        monkeypatch.setattr(pipe, "execute", execute)
        return pipe

    monkeypatch.setattr(redis, "execute_command", command)
    monkeypatch.setattr(redis, "pipeline", pipeline)
    return issued


@pytest.mark.feature("swarm-tick-agents-session-models")
def test_empty_batch_model_read_issues_no_commands(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    issued = _count(store.redis, monkeypatch)
    assert session_model.get_many(store.redis, "fixture", []) == {}
    assert issued == []


@pytest.mark.feature("swarm-tick-agents-session-models")
@pytest.mark.parametrize("population", [0, 1, 16, 128])
@pytest.mark.parametrize("projection,bound", [("projected", 7), ("missing", 10), ("disabled", 9), ("unjoined", 6)])
def test_unchanged_session_models_use_fixed_round_trips(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, population: int, projection: str, bound: int
) -> None:
    if projection != "unjoined":
        _join(store.redis, "m1")
    for _ in range(population):
        name = _agent(store)
        session_model.put(store.redis, "fixture", name, "opus", "high", 3)
    if projection == "missing":
        store.redis.delete(store.key("fixture", "hosts"))
    if projection == "disabled":
        monkeypatch.setenv("SWARM_HOST_PROJECTION_ENABLED", "false")
    before = store.agents("fixture")
    with scope.one_pass():
        scope.joined(store.redis)
        with monkeypatch.context() as counted:
            issued = _count(store.redis, counted)
            with patch.object(store, "put_agent") as written:
                agents._session_models("fixture", store)
            written.assert_not_called()
            assert len(issued) <= bound, issued
    assert store.agents("fixture") == before


@pytest.mark.feature("swarm-tick-agents-session-models")
def test_session_models(store: RedisStore) -> None:
    predecessor = AgentRecord("old", "eng", "task", state="finished", seat="eng-1", generation=1, model="opus")
    successor = AgentRecord("new", "eng", "task", seat="eng-1", generation=2, model="opus")
    report = {"model": "sonnet", "effort": "high", "at": 3}
    with (
        patch.object(store, "agents", return_value=[predecessor, successor]),
        patch.object(session_model, "get_many", return_value={"old": report, "new": report}) as read,
        patch.object(store, "put_agent") as written,
    ):
        agents._session_models("fixture", store)
    read.assert_called_once_with(store.redis, "fixture", ["old", "new"])
    written.assert_called_once_with("fixture", session_model.apply(successor, report))
