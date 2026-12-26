"""The session names a master gives its crew at quick up: kept through every start, refused before a pane opens."""

import json
from pathlib import Path
from typing import Any

import pytest

from hooks.proc import Process
from scripts import herdr_host, terminate_agent
from scripts.quick import cli, handoff, launch, member, paths, registry
from tests.quick.test_cli import FakePanes, IdleHerdr
from tests.quick.test_handoff import VALID

pytestmark = pytest.mark.unit

OWN = "d039e169-c93c-4613-a495-d6dfb5284ff5"
CREW = ["--agents", "3", "--harness", "claude,codex"]
SEATS = {"eng-1": ("w1:p2", "marketer"), "eng-2": ("w1:p3", "video-director")}


class Host:
    """One computer: the panes quick up splits, its live sessions, and what the launcher and herdr were asked."""

    def __init__(self, tmp_path: Path) -> None:
        self.directory = tmp_path
        self.folder = tmp_path / "scratchpad" / "repo" / "quick-d039e169"
        self.environ = {
            "HOME": str(tmp_path),
            "AGENTIHOOKS_HOME": str(tmp_path / ".agentihooks"),
            "CLAUDE_CODE_SESSION_ID": OWN,
            "HERDR_PANE_ID": "w1:p1",
        }
        self.live: list[terminate_agent.Session] = []
        self.splits = 0
        self.started = 0
        self.closed: set[str] = set()
        self.launched: list[tuple[str, str]] = []
        self.renamed: list[tuple[str, str]] = []

    def runs(self, name: str, session_id: str = "other-session", pid: int = 4000) -> None:
        process = Process(pid, 1, pid, pid, 1, "S", "claude", ("claude",))
        self.live.append(terminate_agent.Session(session_id, "claude", name, process, "/work", "alive"))

    def up(self, *options: str) -> int:
        return cli.main(["up", *CREW, *options, "--dir", str(self.directory)], self.environ)

    def names(self) -> list[str]:
        swarm = registry.load(self.folder)
        return [seat.name for seat in swarm.seats] if swarm else []

    def start(self, command: list[str], env: dict[str, str]) -> int:
        self.launched.append((env[member.SEAT_ENV], command[command.index("--name") + 1]))
        pane = command[command.index("--pane") + 1]
        self.started += 1
        assert registry.bind(self.folder, env[member.SEAT_ENV], pane, f"session-{self.started}") is not None
        return 0


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Host:
    found = Host(tmp_path)

    class Panes(FakePanes):
        def split(self, pane_id: str, ratio: float) -> str:
            found.splits += 1
            return super().split(pane_id, ratio)

    class Started:
        def __init__(self, command: list[str], env: dict[str, str]) -> None:
            self.code = found.start(command, env)

        def wait(self) -> int:
            return self.code

    def rename(pane_id: str, name: str, environ: dict[str, str], timeout: float = 15.0) -> bool:
        found.renamed.append((pane_id, name))
        return True

    monkeypatch.setattr(cli.guard, "require", lambda environ: "w1:p1")
    monkeypatch.setattr(cli.layout, "HerdrPanes", Panes)
    monkeypatch.setattr(cli.launch, "exited", lambda seats, bare, **options: [])
    monkeypatch.setattr(cli.safety_nudge, "install", lambda environ: "line")
    monkeypatch.setattr(cli.tick, "LiveHerdr", lambda environ: IdleHerdr())
    monkeypatch.setattr(launch.subprocess, "Popen", Started)
    monkeypatch.setattr(herdr_host, "repo_label", lambda directory: "repo")
    monkeypatch.setattr(herdr_host, "gone", lambda pane_id, environ: pane_id in found.closed)
    monkeypatch.setattr(herdr_host, "rename_agent", rename)
    monkeypatch.setattr(terminate_agent, "sessions", lambda: found.live)
    return found


@pytest.mark.feature("quick-crew-names")
def test_up_starts_each_engineer_under_its_given_name_and_keeps_the_seat_ids(host: Host) -> None:
    assert host.up("--names", "marketer, video-director", "--master-name", "orchestrator") == 0
    assert host.names() == ["orchestrator", "marketer", "video-director"]
    assert host.launched == [("eng-1", "marketer"), ("eng-2", "video-director")]
    swarm = registry.load(host.folder)
    assert swarm is not None and [seat.seat for seat in swarm.seats] == ["master", "eng-1", "eng-2"]
    assert paths.plan(host.folder, "eng-1").is_file()
    assert "session marketer" in launch.opening(member.Member(host.folder, swarm, swarm.seats[0]))
    assert "SendMessage to orchestrator" not in launch.opening(member.Member(host.folder, swarm, swarm.seats[1]))
    assert host.renamed == [("w1:p1", "orchestrator")]


@pytest.mark.feature("quick-crew-names")
@pytest.mark.parametrize("seat", sorted(SEATS))
@pytest.mark.parametrize("transition", ["handoff", "force", "retry"])
def test_every_later_start_gives_the_agent_the_same_name(host: Host, seat: str, transition: str) -> None:
    assert host.up("--names", "marketer,video-director") == 0
    pane, name = SEATS[seat]
    host.launched.clear()
    ended: list[str] = []
    options: dict[str, Any] = {
        "bare": lambda pane_id: pane_id == pane,
        "start": host.start,
        "sleep": lambda seconds: None,
    }
    if transition == "force":
        assert launch.force(host.folder, seat, host.environ, end=ended.append, **options) == "started"
        assert ended == [name]
    else:
        if transition == "handoff":
            swarm = registry.load(host.folder)
            occupant = swarm.seat(seat) if swarm else None
            assert swarm is not None and occupant is not None
            document = host.directory / "handoff.md"
            document.write_text(VALID)
            assert handoff.accept(member.Member(host.folder, swarm, occupant), document) == []
        else:
            registry.set_state(host.folder, seat, registry.PENDING)
        assert launch.relaunch(host.folder, seat, host.environ, **options) == "started"
    assert host.launched == [(seat, name)] and host.renamed == [(pane, name)]
    assert host.names()[1:] == ["marketer", "video-director"]


@pytest.mark.feature("quick-crew-names")
def test_the_masters_successor_starts_under_its_given_name(host: Host) -> None:
    assert host.up("--master-name", "orchestrator") == 0
    host.launched.clear()
    registry.set_state(host.folder, "master", registry.PENDING)
    outcome = launch.relaunch(
        host.folder, "master", host.environ, bare=lambda pane: True, start=host.start, sleep=lambda seconds: None
    )
    assert outcome == "started" and host.launched == [("master", "orchestrator")]
    assert host.names() == ["orchestrator", "quick-d039e169-eng-1", "quick-d039e169-eng-2"]


@pytest.mark.feature("quick-crew-names")
def test_a_crew_without_names_keeps_todays_names_and_reads_no_session(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(terminate_agent, "sessions", lambda: pytest.fail("a crew without names listed the sessions"))
    assert host.up() == 0
    assert host.names() == [f"quick-d039e169-{seat}" for seat in ("master", "eng-1", "eng-2")]
    assert host.launched == [("eng-1", "quick-d039e169-eng-1"), ("eng-2", "quick-d039e169-eng-2")]
    assert host.renamed == []


def _refused(host: Host, capsys: pytest.CaptureFixture[str], *options: str) -> str:
    assert host.up(*options) == 2
    assert host.splits == 0 and host.names() == [] and host.launched == [] and host.renamed == []
    return capsys.readouterr().err


@pytest.mark.feature("quick-crew-names")
@pytest.mark.parametrize(("given", "count"), [("marketer", 1), ("marketer,publisher,editor", 3)])
def test_a_list_that_does_not_match_the_engineers_is_refused(
    host: Host, capsys: pytest.CaptureFixture[str], given: str, count: int
) -> None:
    assert f"--names holds {count} names for 2 engineers" in _refused(host, capsys, "--names", given)


@pytest.mark.feature("quick-crew-names")
@pytest.mark.parametrize(
    "options",
    [
        ("--names", "marketer,marketer"),
        ("--names", "marketer,publisher", "--master-name", "publisher"),
        ("--names", "marketer,quick-d039e169-master"),
    ],
)
def test_a_name_given_twice_is_refused(
    host: Host, capsys: pytest.CaptureFixture[str], options: tuple[str, ...]
) -> None:
    assert "is given twice" in _refused(host, capsys, *options)


@pytest.mark.feature("quick-crew-names")
@pytest.mark.parametrize("live", ["marketer", "Marketer"])
def test_a_name_a_live_session_has_is_refused(host: Host, capsys: pytest.CaptureFixture[str], live: str) -> None:
    host.runs(live)
    error = _refused(host, capsys, "--names", "marketer,publisher")
    assert "marketer" in error and "live session" in error and "4000" in error


@pytest.mark.feature("quick-crew-names")
def test_the_master_may_take_the_name_its_own_session_already_has(host: Host) -> None:
    host.runs("orchestrator", OWN)
    host.runs("orchestrator", "", 4000)
    assert host.up("--master-name", "orchestrator") == 0
    assert host.names()[0] == "orchestrator"


@pytest.mark.feature("quick-crew-names")
def test_an_engineer_never_takes_the_name_of_the_masters_own_session(
    host: Host, capsys: pytest.CaptureFixture[str]
) -> None:
    host.runs("marketer", OWN)
    assert "live session" in _refused(host, capsys, "--names", "marketer,publisher")


def other_crew(host: Host, name: str, pane: str) -> None:
    folder = host.directory / "quick-11112222"
    seat = registry.Seat(2, "eng-1", pane, "claude", name, state=registry.PENDING)
    registry.save(folder, registry.Swarm("quick-11112222", "/work", (seat,)))
    paths.register(host.environ, "quick-11112222", folder)


@pytest.mark.feature("quick-crew-names")
def test_a_name_saved_by_another_crew_is_refused_while_its_pane_stands(
    host: Host, capsys: pytest.CaptureFixture[str]
) -> None:
    other_crew(host, "marketer", "w2:p2")
    error = _refused(host, capsys, "--names", "marketer,publisher")
    assert "eng-1 of quick-11112222" in error and "w2:p2" in error
    host.closed.add("w2:p2")
    assert host.up("--names", "marketer,publisher") == 0


@pytest.mark.feature("quick-crew-names")
@pytest.mark.parametrize("name", ["master@code", "engineer@323133-29356", "master-323133-1734", "code-eng-3"])
def test_the_name_of_a_swarm_agent_is_refused(host: Host, capsys: pytest.CaptureFixture[str], name: str) -> None:
    assert f"{name} is the name of a swarm agent" in _refused(host, capsys, "--names", f"marketer,{name}")


@pytest.mark.feature("quick-crew-names")
@pytest.mark.parametrize(
    "name",
    [
        "",
        "Marketer",
        "video director",
        "video_director",
        "../marketer",
        "-marketer",
        "7up",
        "a" * 33,
        "help",
        "operator",
    ],
)
def test_a_name_herdr_or_a_folder_cannot_take_or_that_is_reserved_is_refused(
    host: Host, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    error = _refused(host, capsys, f"--master-name={name}")
    assert "cannot name a session" in error


@pytest.mark.feature("quick-crew-names")
def test_the_longest_name_herdr_keeps_is_taken(host: Host) -> None:
    assert host.up("--master-name", "a" * 32) == 0
    assert host.names()[0] == "a" * 32


@pytest.mark.feature("quick-crew-names")
def test_a_master_pane_herdr_does_not_rename_is_said_and_the_crew_still_starts(
    host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(herdr_host, "rename_agent", lambda pane_id, name, environ: False)
    assert host.up("--master-name", "orchestrator") == 0
    captured = capsys.readouterr()
    assert "herdr did not take the name orchestrator" in captured.err
    assert json.loads(captured.out.splitlines()[0])["started"] == {"eng-1": 0, "eng-2": 0}


@pytest.mark.feature("quick-crew-names")
def test_a_master_that_is_a_swarm_agent_keeps_its_herdr_name(host: Host) -> None:
    host.environ["AGENTIHOOKS_SWARM"] = "rig-grade-swarm"
    assert host.up("--master-name", "orchestrator") == 0
    assert host.names()[0] == "orchestrator" and host.renamed == []
