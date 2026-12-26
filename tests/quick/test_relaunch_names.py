"""A seat of a crew that already runs gets a session name: ended by its old name, started under the new one."""

import subprocess
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.feature_checks import quick_crew_names
from scripts.quick import cli, launch, names, paths, recovery, registry
from scripts.swarm import fresh_proof
from tests.quick import test_names as crew
from tests.quick.test_cli import IdleHerdr

pytestmark = pytest.mark.unit

RUN = subprocess.run
host = crew.host


class Running:
    """The agents of a crew that is up: an ended one leaves its pane bare, a started one fills it."""

    def __init__(self, host: crew.Host) -> None:
        self.host = host
        self.code = 0
        self.deaf: set[str] = set()
        self.ended: list[str] = []
        swarm = registry.load(host.folder)
        assert swarm is not None
        self.panes = {seat.pane_id: {seat.name, seat.session_id} for seat in swarm.seats}

    def run(self, command: list[str], **options: Any) -> Any:
        if "scripts.terminate_agent" in command:
            selector = command[command.index("scripts.terminate_agent") + 1]
            self.ended.append(selector)
            if selector not in self.deaf:
                self.panes = {pane: known for pane, known in self.panes.items() if selector not in known}
            return SimpleNamespace(returncode=0)
        if "scripts.init_agent" in command:
            if self.code:
                return SimpleNamespace(returncode=self.code)
            self.panes[command[command.index("--pane") + 1]] = {command[command.index("--name") + 1]}
            return SimpleNamespace(returncode=self.host.start(command, options["env"]))
        return RUN(command, **options)

    def bare(self, pane_id: str) -> bool:
        return pane_id not in self.panes


def _running(host: crew.Host, monkeypatch: pytest.MonkeyPatch, *options: str) -> Running:
    assert host.up(*options) == 0
    host.launched.clear()
    running = Running(host)

    class Herdr(IdleHerdr):
        def bare(self, pane_id: str) -> bool:
            return running.bare(pane_id)

    clock = iter(range(0, 100_000, 1000))
    monkeypatch.setattr(cli.tick, "LiveHerdr", lambda environ: Herdr())
    monkeypatch.setattr(launch.subprocess, "run", running.run)
    monkeypatch.setattr(launch, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    return running


def _renamed(host: crew.Host, seat: str, name: str, *options: str) -> int:
    return cli.main(["relaunch", seat, "--name", name, *options], host.environ)


def _seat(host: crew.Host, name: str) -> registry.Seat:
    swarm = registry.load(host.folder)
    found = swarm.seat(name) if swarm else None
    assert found is not None
    return found


@pytest.mark.feature("quick-crew-names")
@pytest.mark.parametrize("seat", sorted(crew.SEATS))
def test_a_running_seat_is_ended_by_its_old_name_and_starts_under_the_new_one(
    host: crew.Host, monkeypatch: pytest.MonkeyPatch, seat: str
) -> None:
    running = _running(host, monkeypatch)
    paths.handoff(host.folder, seat).write_text("the handoff it left")
    assert _renamed(host, seat, "publisher") == 0
    assert running.ended == [f"quick-d039e169-{seat}"] and host.launched == [(seat, "publisher")]
    found = _seat(host, seat)
    assert (found.pane_id, found.name, found.state) == (crew.SEATS[seat][0], "publisher", registry.READY)
    assert host.renamed == [(crew.SEATS[seat][0], "publisher")]
    assert "the handoff it left" in paths.opening(host.folder, seat).read_text()
    assert len([name for name in host.names() if name.startswith("quick-d039e169-")]) == 2


@pytest.mark.feature("quick-crew-names")
def test_the_first_master_whose_session_has_another_name_is_ended_by_its_session(
    host: crew.Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = _running(host, monkeypatch)
    running.panes["w1:p1"] = {"whatever-he-called-it", crew.OWN}
    host.environ["HERDR_PANE_ID"] = "w1:p2"
    assert _renamed(host, "master", "orchestrator") == 0
    assert running.ended == ["quick-d039e169-master", crew.OWN]
    assert host.launched == [("master", "orchestrator")] and host.names()[0] == "orchestrator"


@pytest.mark.feature("quick-crew-names")
def test_a_master_that_names_its_own_seat_hands_the_name_to_the_detached_start(
    host: crew.Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = _running(host, monkeypatch)
    commands: list[list[str]] = []
    monkeypatch.setattr(recovery.subprocess, "Popen", lambda command, **options: commands.append(command))
    assert _renamed(host, "master", "orchestrator") == 0
    assert len(commands) == 1 and running.ended == [] and host.names()[0] == "quick-d039e169-master"
    host.environ["HERDR_PANE_ID"] = "w1:p2"
    assert cli.main(commands[0][commands[0].index("relaunch") :], host.environ) == 0
    assert host.launched == [("master", "orchestrator")] and host.names()[0] == "orchestrator"


@pytest.mark.feature("quick-crew-names")
def test_a_failed_start_keeps_the_new_name_for_the_retry(host: crew.Host, monkeypatch: pytest.MonkeyPatch) -> None:
    running = _running(host, monkeypatch)
    running.code = 5
    assert _renamed(host, "eng-1", "publisher") == 1
    assert (_seat(host, "eng-1").name, _seat(host, "eng-1").state) == ("publisher", registry.PENDING)
    running.code = 0
    assert launch.relaunch(host.folder, "eng-1", host.environ, bare=running.bare) == "started"
    assert host.launched == [("eng-1", "publisher")]


@pytest.mark.feature("quick-crew-names")
def test_a_name_asked_for_a_seat_waits_until_a_start_takes_it(host: crew.Host) -> None:
    assert host.up() == 0
    registry.ask_name(host.folder, "eng-1", "publisher")
    seat = _seat(host, "eng-1")
    assert seat.state == registry.READY and registry.give_name(host.folder, seat) == seat
    assert registry.take(host.folder, "eng-1", registry.READY, registry.LAUNCHING) is not None
    assert registry.give_name(host.folder, seat).name == "publisher" == _seat(host, "eng-1").name


@pytest.mark.feature("quick-crew-names")
def test_a_seat_whose_old_session_does_not_end_keeps_the_old_name_that_ends_it(
    host: crew.Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = _running(host, monkeypatch)
    running.deaf = running.panes["w1:p2"].copy()
    assert _renamed(host, "eng-1", "publisher") == 1
    assert _seat(host, "eng-1").name == "quick-d039e169-eng-1" and host.launched == []
    running.deaf.clear()
    assert cli.main(["relaunch", "eng-1", "--force"], host.environ) == 0
    assert host.launched == [("eng-1", "publisher")]


@pytest.mark.feature("quick-crew-names")
def test_the_tries_after_a_busy_pane_still_give_the_new_name(host: crew.Host, monkeypatch: pytest.MonkeyPatch) -> None:
    running = _running(host, monkeypatch)
    running.deaf = running.panes["w1:p2"].copy()

    def freed(seconds: float) -> None:
        running.panes.pop("w1:p2", None)

    monkeypatch.setattr(recovery.persist, "__defaults__", (freed,))
    assert _renamed(host, "eng-1", "publisher", "--keep-trying") == 0
    assert host.launched == [("eng-1", "publisher")]


@pytest.mark.feature("quick-crew-names")
@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("video-director", "is given twice"),
        ("master@code", "is the name of a swarm agent"),
        ("Publisher", "cannot name a session"),
        ("editor", "live session"),
        ("archivist", "eng-1 of quick-11112222"),
    ],
)
def test_a_refused_new_name_ends_and_starts_nothing(
    host: crew.Host,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    reason: str,
) -> None:
    running = _running(host, monkeypatch, "--names", "marketer,video-director")
    host.runs("editor")
    crew.other_crew(host, "archivist", "w2:p2")
    assert _renamed(host, "eng-1", name) == 2
    assert reason in capsys.readouterr().err
    assert running.ended == [] and host.launched == []
    assert host.names()[1:] == ["marketer", "video-director"]


@pytest.mark.feature("quick-crew-names")
def test_a_seat_may_take_the_name_its_own_session_already_has(host: crew.Host, monkeypatch: pytest.MonkeyPatch) -> None:
    _running(host, monkeypatch)
    host.runs("publisher", _seat(host, "eng-1").session_id)
    assert _renamed(host, "eng-1", "publisher") == 0
    assert host.launched == [("eng-1", "publisher")]


@pytest.mark.feature("quick-crew-names")
def test_a_new_name_never_goes_with_adopt_nor_to_a_seat_the_crew_lacks(
    host: crew.Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    running = _running(host, monkeypatch)
    assert _renamed(host, "eng-1", "publisher", "--adopt") == 2
    assert "--adopt" in capsys.readouterr().err
    assert _renamed(host, "eng-7", "publisher") == 2
    assert "no seat eng-7" in capsys.readouterr().err
    assert running.ended == [] and host.launched == []


@pytest.mark.feature("quick-crew-names")
@pytest.mark.parametrize("options", [(), ("--names", "marketer,video-director")])
def test_a_forced_relaunch_without_a_name_keeps_the_saved_one(
    host: crew.Host, monkeypatch: pytest.MonkeyPatch, options: tuple[str, ...]
) -> None:
    running = _running(host, monkeypatch, *options)
    before = host.names()
    assert cli.main(["relaunch", "eng-2", "--folder", str(host.folder), "--force"], host.environ) == 0
    assert running.ended == [before[2]] and host.launched == [("eng-2", before[2])] and host.names() == before


@pytest.mark.feature("quick-crew-names")
def test_the_fresh_check_fails_once_a_name_is_lost_or_a_swarm_agents_name_is_taken(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check = fresh_proof.CHECKS["quick-crew-names"]
    assert check is quick_crew_names.kept and check()
    with monkeypatch.context() as patched:
        patched.setattr(registry, "give_name", lambda folder, seat: seat)
        assert not check()
    with monkeypatch.context() as patched:
        patched.setattr(names, "crew", lambda quick_id, seats, *given: [f"{quick_id}-{seat}" for seat in seats])
        assert not check()
    with monkeypatch.context() as patched:
        patched.setattr(names, "_writable", lambda name: None)
        assert not check()
