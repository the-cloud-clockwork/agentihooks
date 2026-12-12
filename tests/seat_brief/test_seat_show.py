"""agentihooks seat show: the seat address a session holds, read by scripts that act only from one seat."""

import pytest

import scripts.seat_brief as seat_brief
from scripts import cli_delegates
from scripts.seat_brief import sources
from scripts.swarm.store import AgentRecord, RedisStore, Unreachable

pytestmark = pytest.mark.unit

NAME = "slave@323133-0002"
SEATED = {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_AGENT_NAME": NAME}


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    import fakeredis

    found = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    found.put_agent("sw", AgentRecord(NAME, "slave", "t1", seat="slave@sw"))
    found.put_agent("sw", AgentRecord("master@323133-0001", "master", "t0", seat="master@sw"))
    monkeypatch.setattr(sources, "connect", lambda: found)
    return found


@pytest.mark.feature("seat-show-address")
def test_seat_show_prints_the_seat_the_sessions_agent_record_holds(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert seat_brief.main(["show"], SEATED) == 0

    assert capsys.readouterr().out == "slave@sw\n"


@pytest.mark.feature("seat-show-address")
def test_seat_show_prints_an_empty_line_without_a_seat(store: RedisStore, capsys: pytest.CaptureFixture[str]) -> None:
    store.put_agent("sw", AgentRecord("slave@323133-0003", "slave", "t2", seat=""))

    assert seat_brief.main(["show"], {}) == 0
    assert seat_brief.main(["show"], {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_AGENT_NAME": "slave@323133-0009"}) == 0
    assert seat_brief.main(["show"], {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_AGENT_NAME": "slave@323133-0003"}) == 0
    assert seat_brief.main(["show"], {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_AGENT_NAME": "someone"}) == 0

    assert capsys.readouterr().out == "\n\n\n\n"


@pytest.mark.feature("seat-show-address")
def test_seat_show_names_a_store_failure_and_exits_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def down() -> RedisStore:
        raise Unreachable("Redis is unreachable (refused)")

    monkeypatch.setattr(sources, "connect", down)

    assert seat_brief.main(["show"], SEATED) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "seat brief: Redis is unreachable (refused)\n"


@pytest.mark.feature("seat-show-address")
def test_seat_show_runs_through_the_agentihooks_command_line() -> None:
    assert cli_delegates.delegated_cli(["seat", "show"]) is seat_brief.main
    shown = " ".join(seat_brief.build_parser().format_help().split()) + " "
    assert " show Print the seat address this session holds, an empty line when it holds none " in shown
