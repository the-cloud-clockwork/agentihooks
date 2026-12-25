import json
from pathlib import Path
from typing import Any

import pytest

from scripts import cli_delegates
from scripts.events.redis_state import RedisStateStore
from scripts.scheduler import cli, commands

pytestmark = pytest.mark.unit

OWNER = "engineer@323133-1958"
NOW = 1000.0


@pytest.fixture
def scheduler(monkeypatch):
    from scripts.scheduler.core import Scheduler
    from scripts.swarm.store import RedisStore, SwarmConfig
    from tests.store_double import StoreDouble

    found = Scheduler(RedisStateStore(StoreDouble(), "scheduler"), machine="proof")
    RedisStore(found.state.redis).create(SwarmConfig("sw", "/repo", 2, 1))
    monkeypatch.setattr(commands, "connect", lambda: found)
    monkeypatch.setattr(commands.time, "time", lambda: NOW)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", OWNER)
    return found


def run(capsys, command, argv):
    code = command(argv)
    captured = capsys.readouterr()
    return code, json.loads(captured.out) if captured.out else None, captured.err


@pytest.mark.parametrize(("noun", "command"), [("timer", cli.timer), ("stopwatch", cli.stopwatch), ("cron", cli.cron)])
def test_each_noun_is_an_agentihooks_command(noun, command):
    assert cli_delegates.delegated_cli([noun, "list"]) is command


def test_timer_add_in_a_delay_reaches_the_fleet(capsys, scheduler):
    code, view, err = run(capsys, cli.timer, ["add", "--in", "5m", "--fleet", "hello", "world"])
    assert (code, err) == (0, "")
    assert view == {
        "id": view["id"],
        "kind": "timer",
        "state": "active",
        "owner": OWNER,
        "payload": "hello world",
        "due": NOW + 300,
        "targets": [{"kind": "broadcast", "channel": None}],
    }
    assert scheduler.get(view["id"]).state == "active"


def test_timer_add_at_a_time_reaches_a_session(capsys, scheduler):
    code, view, _ = run(
        capsys, cli.timer, ["add", "--at", "2026-10-18T09:30:00+00:00", "--session", "sid-1", "wake", "up"]
    )
    assert code == 0
    assert (view["due"], view["payload"]) == (1792315800.0, "wake up")
    assert view["targets"] == [{"kind": "inbox", "address": "sid-1"}]


def test_timer_list_and_cancel(capsys, scheduler):
    _, first, _ = run(capsys, cli.timer, ["add", "--in", "90", "--swarm", "sw", "one"])
    _, second, _ = run(capsys, cli.timer, ["add", "--in", "10", "--seat", "master@sw", "two"])
    code, listed, _ = run(capsys, cli.timer, ["list"])
    assert code == 0
    assert [view["id"] for view in listed] == [second["id"], first["id"]]
    assert listed[1]["targets"] == [{"kind": "swarm", "slug": "sw"}]
    code, cancelled, _ = run(capsys, cli.timer, ["cancel", second["id"]])
    assert (code, cancelled["state"]) == (0, "cancelled")
    assert [view["id"] for view in run(capsys, cli.timer, ["list"])[1]] == [first["id"]]


def test_a_refused_timer_command_says_why_and_fails(capsys, scheduler):
    assert run(capsys, cli.timer, ["cancel", "nope"]) == (1, None, "agentihooks timer: no timer nope\n")
    assert run(capsys, cli.timer, ["add", "--in", "soon", "--fleet", "x"]) == (
        1,
        None,
        "agentihooks timer: soon is not a duration such as 90, 90s, 5m or 2h\n",
    )
    assert run(capsys, cli.timer, ["add", "--in", "5", "--seat", OWNER, "x"]) == (
        1,
        None,
        f"agentihooks timer: {OWNER} is not a seat address\n",
    )
    assert run(capsys, cli.timer, ["add", "--in", "5", "--swarm", "nope", "x"]) == (
        1,
        None,
        "agentihooks timer: no swarm nope\n",
    )
    assert run(capsys, cli.timer, ["add", "--at", "2026-10-18T09:30:00", "--fleet", "x"]) == (
        1,
        None,
        "agentihooks timer: 2026-10-18T09:30:00 is not an ISO time with an offset such as 2026-10-18T09:30:00+00:00\n",
    )


@pytest.mark.parametrize(
    "argv",
    [
        ["add", "--in", "5", "--at", "2026-10-18T09:30:00+00:00", "--fleet", "x"],
        ["add", "--fleet", "x"],
        ["add", "--in", "5", "x"],
        ["add", "--in", "5", "--fleet", "--swarm", "sw", "x"],
        ["add", "--in", "5", "--fleet"],
        ["cancel"],
        ["stop"],
    ],
)
def test_timer_usage_errors_exit_two(capsys, scheduler, argv):
    with pytest.raises(SystemExit) as exit_:
        cli.timer(argv)
    assert exit_.value.code == 2


def test_a_command_without_an_identity_is_refused(capsys, scheduler, monkeypatch):
    from scripts.inbox import cli as inbox_cli

    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(inbox_cli, "registered_name", lambda: "")
    assert run(capsys, cli.stopwatch, ["start", "--limit", "5", "--fleet", "x"]) == (
        1,
        None,
        "agentihooks stopwatch: this session has no identity: set AGENTIHOOKS_AGENT_NAME"
        " or run inside a Claude Code session\n",
    )


def test_stopwatch_start_show_and_stop(capsys, scheduler, monkeypatch):
    code, started, _ = run(capsys, cli.stopwatch, ["start", "--limit", "1m", "--seat", "master@sw", "over", "time"])
    assert code == 0
    assert started == {
        "id": started["id"],
        "kind": "stopwatch",
        "state": "active",
        "owner": OWNER,
        "payload": "over time",
        "due": NOW + 60,
        "targets": [{"kind": "inbox", "address": "master@sw"}],
        "limit": 60.0,
    }
    monkeypatch.setattr(commands.time, "time", lambda: NOW + 15)
    code, shown, _ = run(capsys, cli.stopwatch, ["show", started["id"]])
    assert (code, shown["state"], shown["elapsed"]) == (0, "active", 15)
    code, stopped, _ = run(capsys, cli.stopwatch, ["stop", started["id"]])
    assert (code, stopped["state"], stopped["elapsed"]) == (0, "stopped", 15)
    assert run(capsys, cli.stopwatch, ["stop", started["id"]]) == (
        1,
        None,
        f"agentihooks stopwatch: stopwatch {started['id']} is already stopped\n",
    )
    assert run(capsys, cli.stopwatch, ["show", "nope"]) == (1, None, "agentihooks stopwatch: no stopwatch nope\n")


def test_stopwatch_start_needs_a_limit(scheduler):
    with pytest.raises(SystemExit) as exit_:
        cli.stopwatch(["start", "--fleet", "x"])
    assert exit_.value.code == 2


def test_cron_add_list_and_remove(capsys, scheduler):
    code, added, _ = run(capsys, cli.cron, ["add", "--expr", "*/5 * * * *", "--swarm", "sw", "stand", "up"])
    assert code == 0
    assert added == {
        "id": added["id"],
        "kind": "cron",
        "state": "active",
        "owner": OWNER,
        "payload": "stand up",
        "due": 1200.0,
        "targets": [{"kind": "swarm", "slug": "sw"}],
        "expression": "*/5 * * * *",
        "timezone": "UTC",
    }
    _, zoned, _ = run(capsys, cli.cron, ["add", "--expr", "0 9 * * *", "--tz", "Europe/Madrid", "--fleet", "nine"])
    assert (zoned["timezone"], zoned["due"]) == ("Europe/Madrid", 8 * 3600.0)
    code, listed, _ = run(capsys, cli.cron, ["list"])
    assert (code, [view["id"] for view in listed]) == (0, [added["id"], zoned["id"]])
    code, removed, _ = run(capsys, cli.cron, ["remove", added["id"]])
    assert (code, removed["state"]) == (0, "cancelled")
    assert [view["id"] for view in run(capsys, cli.cron, ["list"])[1]] == [zoned["id"]]
    assert run(capsys, cli.cron, ["add", "--expr", "* *", "--fleet", "x"]) == (
        1,
        None,
        "agentihooks cron: a cron expression needs five fields\n",
    )


def test_cron_add_needs_an_expression(scheduler):
    with pytest.raises(SystemExit) as exit_:
        cli.cron(["add", "--fleet", "x"])
    assert exit_.value.code == 2


@pytest.mark.feature("session-cron-block")
def test_cron_add_refuses_a_session_and_saves_nothing(capsys: pytest.CaptureFixture[str], scheduler: Any) -> None:
    argv = ["add", "--expr", "*/30 * * * *", "--session", "sid-1", "check", "in"]
    assert run(capsys, cli.cron, argv) == (
        1,
        None,
        "agentihooks cron: a cron cannot target a session, which ends with its agent: aim it at a seat with"
        " --seat SEAT@SLUG or use a one shot timer\n",
    )
    assert run(capsys, cli.cron, ["list"]) == (0, [], "")


@pytest.mark.feature("session-cron-block")
def test_cron_add_on_a_seat_and_timer_add_on_a_session_still_arm(
    capsys: pytest.CaptureFixture[str], scheduler: Any
) -> None:
    code, cron, _ = run(capsys, cli.cron, ["add", "--expr", "*/30 * * * *", "--seat", "master@sw", "check", "in"])
    assert code == 0 and cron is not None
    assert cron["targets"] == [{"kind": "inbox", "address": "master@sw"}]
    code, timer, _ = run(capsys, cli.timer, ["add", "--in", "5m", "--session", "sid-1", "window", "reset"])
    assert code == 0 and timer is not None
    assert timer["targets"] == [{"kind": "inbox", "address": "sid-1"}]


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_cron_on_a_seat_of_a_swarm_lives_in_its_seat_cron_document(
    capsys: pytest.CaptureFixture[str], scheduler: Any
) -> None:
    from scripts.swarm import seat_crons
    from scripts.swarm.store import RedisStore

    code, cron, _ = run(capsys, cli.cron, ["add", "--expr", "*/10 * * * *", "--seat", "master@sw", "doc", "check"])
    assert code == 0 and cron is not None
    swarm = seat_crons.document(RedisStore(scheduler.state.redis), "sw")
    assert [view["id"] for view in commands.entries(swarm, "cron")] == [cron["id"]]
    assert commands.entries(scheduler, "cron") == []
    _, listed, _ = run(capsys, cli.cron, ["list"])
    assert listed is not None and [view["id"] for view in listed] == [cron["id"]]
    _, removed, _ = run(capsys, cli.cron, ["remove", cron["id"]])
    assert removed is not None and removed["state"] == "cancelled"
    assert run(capsys, cli.cron, ["list"])[1] == []


@pytest.mark.feature("scheduler-lease-names-its-holder")
def test_cron_holder_shows_who_holds_this_scheduler_and_each_swarm_document(
    capsys: pytest.CaptureFixture[str], scheduler: Any
) -> None:
    from scripts.scheduler import lease
    from scripts.swarm import seat_crons
    from scripts.swarm.store import RedisStore

    idle = {"document": scheduler.key("entries"), "state": "none", "machine": "", "seat": ""}
    assert run(capsys, cli.cron, ["holder"]) == (0, [idle], "")
    run(capsys, cli.cron, ["add", "--expr", "*/10 * * * *", "--seat", "master@sw", "doc", "check"])
    swarm = seat_crons.document(RedisStore(scheduler.state.redis), "sw")
    held = lease.acquire(swarm.state, swarm.name("entries"), holder=swarm.holder)
    _, shown, _ = run(capsys, cli.cron, ["holder"])
    assert shown is not None and [row["document"] for row in shown] == [scheduler.key("entries"), swarm.key("entries")]
    assert (shown[1]["state"], shown[1]["machine"], shown[1]["seat"]) == ("held", swarm.machine, "master@sw")
    lease.release(swarm.state, held)
    _, shown, _ = run(capsys, cli.cron, ["holder"])
    assert shown is not None
    assert (shown[1]["state"], shown[1]["machine"], shown[1]["seat"]) == ("released", swarm.machine, "master@sw")


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_timer_on_a_seat_of_a_swarm_lives_in_its_seat_cron_document(
    capsys: pytest.CaptureFixture[str], scheduler: Any
) -> None:
    from scripts.swarm import seat_crons
    from scripts.swarm.store import RedisStore

    _, made, _ = run(capsys, cli.timer, ["add", "--in", "5m", "--seat", "slave@sw", "look", "again"])
    assert made is not None
    swarm = seat_crons.document(RedisStore(scheduler.state.redis), "sw")
    assert [view["id"] for view in commands.entries(swarm, "timer")] == [made["id"]]
    assert commands.entries(scheduler, "timer") == []
    assert run(capsys, cli.timer, ["list"])[1] == [made]
    assert run(capsys, cli.timer, ["cancel", made["id"]])[1] == {**made, "state": "cancelled"}
    assert run(capsys, cli.timer, ["list"])[1] == []


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_swarm_store_that_does_not_answer_leaves_the_timers_of_this_computer_in_reach(
    capsys: pytest.CaptureFixture[str], scheduler: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm.store import Unreachable

    def down(state: object) -> None:
        raise Unreachable("the swarm store is down")

    monkeypatch.setattr(commands, "swarm_store", down, raising=False)
    code, made, err = run(capsys, cli.timer, ["add", "--in", "5m", "--seat", "master@sw", "look", "again"])
    assert code == 0 and made is not None
    assert "the swarm store is down" in err
    assert [view["id"] for view in commands.entries(scheduler, "timer")] == [made["id"]]
    assert run(capsys, cli.timer, ["list"])[1] == [made]
    assert run(capsys, cli.timer, ["cancel", made["id"]])[:2] == (0, {**made, "state": "cancelled"})


@pytest.mark.parametrize(("command", "prog"), [(cli.timer, "timer"), (cli.stopwatch, "stopwatch"), (cli.cron, "cron")])
def test_help_names_the_command_and_every_target(capsys, command, prog):
    with pytest.raises(SystemExit):
        command(["--help"])
    out = capsys.readouterr().out
    assert out.startswith(f"usage: agentihooks {prog} ")
    assert " TARGET is --fleet, --swarm SLUG, --seat SEAT@SLUG, --session NAME or --workflow NAME --case FILE. " in (
        " ".join(out.split()) + " "
    )


@pytest.mark.feature("scheduler-workflow-target-case")
def test_timer_add_reaches_a_workflow_with_its_case(capsys, scheduler, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    case = tmp_path / "case.json"
    case.write_text("{}")
    code, view, err = run(
        capsys, cli.timer, ["add", "--in", "1h", "--workflow", "nightly", "--case", str(case), "run", "it"]
    )
    assert (code, err) == (0, "")
    assert view is not None
    assert view["targets"] == [
        {
            "kind": "workflow",
            "name": "nightly",
            "case": str(case),
            "project": str(tmp_path),
            "placement": "local",
            "needs": [],
        }
    ]
    assert (view["payload"], view["due"]) == ("run it", NOW + 3600)


@pytest.mark.feature("scheduled-run-hive-placement")
def test_cron_add_places_a_workflow_on_a_hive_with_its_needs(
    capsys: pytest.CaptureFixture[str], scheduler: object, tmp_path: Path
) -> None:
    case = tmp_path / "case.json"
    case.write_text("{}")
    argv = ["add", "--expr", "0 9 * * *", "--workflow", "nightly", "--case", str(case)]
    code, view, err = run(capsys, cli.cron, [*argv, "--placement", "hive", "--needs", "build,lint", "go"])
    assert (code, err) == (0, "")
    assert view is not None
    assert (view["targets"][0]["placement"], view["targets"][0]["needs"]) == ("hive", ["build", "lint"])


@pytest.mark.feature("scheduled-run-hive-placement")
def test_cron_add_refuses_an_unknown_placement(
    capsys: pytest.CaptureFixture[str], scheduler: object, tmp_path: Path
) -> None:
    case = tmp_path / "case.json"
    case.write_text("{}")
    argv = ["add", "--expr", "0 9 * * *", "--workflow", "nightly", "--case", str(case), "--placement", "cloud", "go"]
    assert run(capsys, cli.cron, argv) == (1, None, "agentihooks cron: placement must be local or hive, not cloud\n")


@pytest.mark.feature("scheduler-workflow-target-case")
def test_a_case_on_another_target_is_refused(capsys, scheduler, tmp_path):
    case = tmp_path / "case.json"
    case.write_text("{}")
    argv = ["add", "--expr", "0 9 * * *", "--swarm", "sw", "--case", str(case), "x"]
    assert run(capsys, cli.cron, argv) == (1, None, "agentihooks cron: only the workflow target takes a case\n")


@pytest.mark.parametrize("command", [cli.timer, cli.stopwatch, cli.cron])
def test_a_command_without_an_action_names_the_missing_action(capsys, command):
    with pytest.raises(SystemExit) as exit_:
        command([])
    assert exit_.value.code == 2
    assert capsys.readouterr().err.splitlines()[-1].endswith("error: the following arguments are required: action")
