import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.codex_session.binding import CONNECTED, EXITED, FAILED, BindingStore, TransportRecord
from scripts.herdr_panes import PaneRecord
from scripts.scheduler import pane_probe
from scripts.scheduler.pane_watch import Watch
from scripts.swarm import naming
from scripts.swarm.store import AgentRecord, RedisStore
from tests.store_double import StoreDouble

NAME = naming.build("engineer", "a1b2c3", 1)
SHELL = [{"name": "bash", "pid": 1, "argv": ["/bin/bash"]}]
ATTACH = ["python", "-P", "-m", "scripts.codex_session", "attach", "--slug", "swarm", "--agent"]
LAUNCH = PaneRecord("pane", "terminal", "tab", "space", "init-agent", naming.plain(NAME), 1, owner_swarm="swarm")
TRANSPORT = TransportRecord("execution", 1, "seat", NAME, "task", "unix:///socket")


def viewer_of(name: str) -> list[dict[str, Any]]:
    return [{"name": "python", "pid": 2, "argv": [*ATTACH, name]}, {"name": "codex", "pid": 3, "argv": ["codex"]}]


@dataclass
class Machine:
    store: RedisStore
    panes: dict[str, str] = field(default_factory=lambda: {"pane": "terminal"})
    foreground: list[dict[str, Any]] = field(default_factory=lambda: SHELL)
    launched: list[PaneRecord] = field(default_factory=list)
    agents: list[AgentRecord] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)
    read: list[str] = field(default_factory=list)

    def call(self, argv: list[str], environ: dict[str, str]) -> dict[str, Any]:
        if argv[:2] == ["pane", "list"]:
            return {"panes": [{"pane_id": pane, "terminal_id": term} for pane, term in self.panes.items()]}
        if argv[:2] == ["pane", "close"]:
            self.closed.append(argv[2])
            del self.panes[argv[2]]
            return {}
        return {"process_info": {"shell_pid": 1, "foreground_processes": self.foreground}}

    def screen(self, pane: str, environ: dict[str, str]) -> str:
        self.read.append(pane)
        return "Reconnect failed"

    def left(self, name: str = NAME, execution: str = "execution", reason: str = "handed off") -> None:
        row = {"name": name, "execution_id": execution, "reason": reason, "ended_at": 1}
        self.store.redis.rpush(self.store.key("swarm", "history"), json.dumps(row))

    def keep(self, record: TransportRecord) -> None:
        bindings = BindingStore(self.store)
        bindings.reserve("swarm", record)
        bindings.put("swarm", record)


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch) -> Machine:
    store = RedisStore(StoreDouble())
    found = Machine(store)
    monkeypatch.setattr(store, "slugs", lambda: ["swarm"])
    monkeypatch.setattr(store, "agents", lambda slug: found.agents)
    monkeypatch.setattr(pane_probe, "connect", lambda: store)
    monkeypatch.setattr(pane_probe, "call", found.call)
    monkeypatch.setattr(pane_probe, "screen", found.screen)
    monkeypatch.setattr(pane_probe, "process_table", lambda: {1: Mock(state="S", sid=1, comm="bash")})
    monkeypatch.setattr(pane_probe.herdr_panes, "load", lambda environ: found.launched)
    return found


@pytest.fixture
def viewed(machine: Machine) -> Machine:
    BindingStore(machine.store).add_viewer("swarm", "execution", "pane", "terminal")
    return machine


def watched(root: Path) -> list[dict[str, Any]]:
    backend = Mock()
    backend.machines.return_value = ["local"]
    backend.observe.side_effect = lambda name: pane_probe.snapshot({})
    backend.act.side_effect = lambda name, row, action: pane_probe.act(row, action, {})
    watch = Watch(root, backend)
    watch.run_pass(1000)
    return watch.last_day(1000)


@pytest.mark.parametrize("foreground", [SHELL, viewer_of(NAME)], ids=["ended-viewer", "hung-viewer"])
@pytest.mark.feature("dead-pane-watch-forgotten-transport")
def test_a_viewer_whose_agent_record_is_gone_is_closed_after_its_lines_and_reason_are_saved(
    viewed: Machine, tmp_path: Path, foreground: list[dict[str, Any]]
) -> None:
    viewed.left()
    viewed.foreground = foreground
    pending, closed = watched(tmp_path)
    assert viewed.closed == ["pane"]
    assert (pending["outcome"], closed["outcome"]) == ("pending", "success")
    assert pending["agent"] == NAME and pending["execution"] == "execution" and pending["slug"] == "swarm"
    assert pending["last_lines"] == "Reconnect failed"
    assert pending["reason"] == "agent left the swarm: handed off"


@pytest.mark.feature("dead-pane-watch-forgotten-transport")
def test_the_launch_record_of_this_machine_names_a_departed_agent(machine: Machine, tmp_path: Path) -> None:
    machine.launched = [LAUNCH]
    machine.left()
    assert watched(tmp_path)[0]["agent"] == NAME
    assert machine.closed == ["pane"]


@pytest.mark.parametrize("state", [EXITED, FAILED])
@pytest.mark.feature("dead-pane-watch-forgotten-transport")
def test_a_launched_screen_is_closed_while_its_ended_transport_record_still_stands(
    machine: Machine, tmp_path: Path, state: str
) -> None:
    machine.launched = [LAUNCH]
    machine.left()
    machine.keep(replace(TRANSPORT, state=state))
    watched(tmp_path)
    assert machine.closed == ["pane"]


def unnamed(machine: Machine) -> None:
    """The swarm never had an agent of this execution."""


def other_terminal(machine: Machine) -> None:
    machine.left()
    machine.launched = [LAUNCH]
    machine.panes["pane"] = "operator-terminal"


def live_execution(machine: Machine) -> None:
    machine.left()
    machine.agents = [AgentRecord(naming.build("engineer", "a1b2c3", 2), "eng", "task", execution_id="execution")]


def live_name(machine: Machine) -> None:
    machine.left()
    machine.agents = [AgentRecord(NAME, "eng", "task", execution_id="newer")]


def live_server(machine: Machine) -> None:
    machine.left()
    machine.keep(replace(TRANSPORT, state=CONNECTED, host_id="another-machine"))


def ended_elsewhere(machine: Machine) -> None:
    machine.left()
    machine.keep(replace(TRANSPORT, state=EXITED, host_id="another-machine"))


def harness_of_someone(machine: Machine) -> None:
    machine.left()
    machine.foreground = [{"name": "claude", "pid": 9, "argv": ["claude"]}]


def program_of_someone(machine: Machine) -> None:
    machine.left()
    machine.foreground = [{"name": "vim", "pid": 9, "argv": ["vim"]}]


def viewer_of_another_agent(machine: Machine) -> None:
    machine.left()
    machine.foreground = viewer_of(naming.build("engineer", "a1b2c3", 2))


def other_swarm(machine: Machine) -> None:
    machine.left()
    BindingStore(machine.store).forget_viewers("swarm", ["pane"])
    machine.launched = [replace(LAUNCH, owner_swarm="another")]


def command_pane(machine: Machine) -> None:
    machine.left()
    BindingStore(machine.store).forget_viewers("swarm", ["pane"])
    machine.launched = [replace(LAUNCH, kind="run-in-terminal")]


@pytest.mark.parametrize(
    "arrange",
    [
        unnamed,
        other_terminal,
        live_execution,
        live_name,
        live_server,
        ended_elsewhere,
        harness_of_someone,
        program_of_someone,
        viewer_of_another_agent,
        other_swarm,
        command_pane,
    ],
)
@pytest.mark.feature("dead-pane-watch-forgotten-transport")
def test_any_other_screen_is_named_and_neither_read_nor_closed(viewed: Machine, tmp_path: Path, arrange: Any) -> None:
    arrange(viewed)
    (row,) = watched(tmp_path)
    assert (row["pane"], row["kind"], row["action"]) == ("pane", "dead-pane-unknown", "leave unchanged")
    assert viewed.read == [] and viewed.closed == []


@pytest.mark.feature("dead-pane-watch-forgotten-transport")
def test_a_live_agent_of_a_later_swarm_keeps_the_screen(viewed: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    viewed.left()
    live = AgentRecord(naming.build("engineer", "d4e5f6", 1), "eng", "task", pane_id="pane", execution_id="other")
    viewed.launched = [replace(LAUNCH, owner_session=live.name, owner_swarm="zone")]
    monkeypatch.setattr(viewed.store, "slugs", lambda: ["swarm", "zone"])
    monkeypatch.setattr(viewed.store, "agents", lambda slug: [live] if slug == "zone" else [])
    (row,) = pane_probe.observe({}, viewed.store)
    assert (row["agent"], row["slug"]) == (live.name, "zone")


@pytest.mark.feature("dead-pane-watch-forgotten-transport")
def test_a_screen_taken_over_before_the_close_stays(viewed: Machine) -> None:
    viewed.left()
    expected = pane_probe.observe({}, viewed.store)[0]
    viewed.foreground = [{"name": "vim", "pid": 9, "argv": ["vim"]}]
    with pytest.raises(RuntimeError, match="ownership changed"):
        pane_probe.act(expected, "close", {})
    assert viewed.closed == []


@pytest.mark.feature("dead-pane-watch-forgotten-transport")
def test_a_screen_without_any_record_reads_no_history(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pane_probe, "left_agents", Mock(side_effect=AssertionError("history read")))
    assert pane_probe.observe({}, machine.store)[0]["owned"] is False


@pytest.mark.feature("dead-pane-watch-forgotten-transport")
def test_the_registered_check_passes_and_fails_without_the_match(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import pane_watch_closes_forgotten_viewers as probe
    from scripts.feature_checks.register import Register

    assert Register()["pane-watch-closes-forgotten-viewers"]() is True
    monkeypatch.setattr(pane_probe, "departed", lambda *args, **kwargs: [])
    assert probe.holds() is False
