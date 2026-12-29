"""A quick swarm on a computer with no Redis: every seat's handoff starts its successor through the real admission
check, a start that cannot work is refused before the session ends, and a failed start names the way back."""

import argparse
import contextlib
import io
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hooks.lifecycle import handoff_close
from scripts import herdr_host, init_agent, launch_admission
from scripts.quick import cli, launch, member, paths, registry, tick
from scripts.swarm.store import Unreachable
from tests.quick.test_handoff import VALID

pytestmark = pytest.mark.unit

QUICK = "quick-6d0c893d"
SEATS = {"master": "w1:p1", "eng-1": "w1:p2"}
RUN = subprocess.run


class Host:
    """One computer without Redis: its panes, and the commands the hook and the quick swarm run on it."""

    def __init__(self, tmp_path: Path, seat: str) -> None:
        self.folder = tmp_path / QUICK
        self.seat, self.pane = seat, SEATS[seat]
        self.alive: bool | None = True
        self.openings: list[str] = []
        self.shown: list[str] = []
        self.closed: set[str] = set()
        self.environ = {
            "HOME": str(tmp_path),
            "AGENTIHOOKS_HOME": str(tmp_path / ".agentihooks"),
            "XDG_RUNTIME_DIR": str(tmp_path),
            "AGENTIHOOKS_SWARM_REDIS_URL": f"unix://{tmp_path / 'no-redis.sock'}",
            "HERDR_PANE_ID": self.pane,
            member.DIR_ENV: str(self.folder),
            member.SEAT_ENV: seat,
        }

    def bare(self, pane_id: str) -> bool | None:
        assert pane_id == self.pane
        return None if self.alive is None else not self.alive

    def show(self, pane_id: str, text_file: Path) -> bool:
        assert pane_id == self.pane
        self.shown.append(text_file.read_text())
        return True

    def status(self, pane_id: str) -> str:
        assert pane_id == self.pane
        return "idle"

    def typed(self, pane_id: str) -> str:
        assert pane_id == self.pane
        return ""

    def prompt(self, pane_id: str, text: str) -> bool:
        assert pane_id == self.pane
        return herdr_host.prompt(pane_id, text, self.environ)

    def record(self) -> registry.Seat:
        swarm = registry.load(self.folder)
        seat = swarm.seat(self.seat) if swarm else None
        assert seat is not None
        return seat

    def run(self, argv: list[str], **options: Any) -> subprocess.CompletedProcess[Any]:
        if argv[1:3] == ["pane", "read"]:
            return subprocess.CompletedProcess(argv, 0, "❯ \n", "")
        if argv[1:2] not in (["terminate-agent"], ["quick"]) and argv[1:3] != ["-m", "scripts.init_agent"]:
            return RUN(argv, **options)
        errors, code = io.StringIO(), 0
        with contextlib.redirect_stderr(errors):
            if argv[1] == "terminate-agent":
                self.alive = False
            elif argv[1] == "quick":
                code = cli.main(argv[2:], self.environ)
            else:
                code = self._init_agent(argv[3:], dict(options["env"]))
        text = errors.getvalue()
        return subprocess.CompletedProcess(argv, code, "", text if options.get("text") else text.encode())

    def _init_agent(self, arguments: list[str], environ: dict[str, str]) -> int:
        dry = "--dry-run" in arguments
        code = init_agent.main(arguments if dry else [*arguments, "--dry-run"], environ)
        if code == 0 and not dry:
            self.openings.append(Path(arguments[arguments.index("--prompt-file") + 1]).read_text())
            assert registry.bind(self.folder, self.seat, self.pane, "successor-session") is not None
            self.alive = True
        return code


def _default(monkeypatch: pytest.MonkeyPatch, function: Callable[..., object], name: str, value: object) -> None:
    defaults: dict[str, object] = getattr(function, "__kwdefaults__")
    monkeypatch.setitem(defaults, name, value)


def _elsewhere(host: Host) -> dict[str, str]:
    """A plain shell on the same computer: no herdr pane and no seat variables."""
    seated = ("HERDR_PANE_ID", member.DIR_ENV, member.SEAT_ENV)
    return {name: value for name, value in host.environ.items() if name not in seated}


@pytest.fixture
def host(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Host:
    found = Host(tmp_path, getattr(request, "param", "master"))
    seats = tuple(
        registry.Seat(position, name, pane, "claude", f"{QUICK}-{name}", session_id=f"first-{name}")
        for position, (name, pane) in enumerate(SEATS.items(), 1)
    )
    registry.save(found.folder, registry.Swarm(QUICK, str(tmp_path), seats))
    paths.create(found.folder, SEATS)
    paths.handoff(found.folder, found.seat).write_text(VALID)
    monkeypatch.setattr(herdr_host, "binary", lambda: "/bin/herdr")
    monkeypatch.setattr(herdr_host, "server_running", lambda environ: True)
    monkeypatch.setattr(herdr_host, "gone", lambda pane_id, environ: pane_id in found.closed)
    monkeypatch.setattr(tick, "LiveHerdr", lambda environ: found)
    monkeypatch.setattr(subprocess, "run", found.run)
    _default(monkeypatch, launch.relaunch, "sleep", lambda seconds: None)
    return found


@pytest.mark.feature("quick-handoff-without-redis")
@pytest.mark.parametrize("host", ["master", "eng-1"], indirect=True)
def test_a_handoff_without_redis_starts_the_successor_in_the_same_pane(host: Host, tmp_path: Path) -> None:
    assert cli.main(["handoff"], host.environ) == 0
    pending = handoff_close.quick_pending(host.environ)
    assert pending is not None
    close, again = handoff_close.close_command(42, keep_pane=True), handoff_close.relaunch_command(pending)
    handoff_close.close_and_relaunch(close, again, tmp_path / "claim")
    seat = host.record()
    assert (seat.state, seat.session_id, seat.pane_id) == (registry.READY, "successor-session", host.pane)
    assert len(host.openings) == 1 and VALID.strip() in host.openings[0]
    assert host.shown == []


@pytest.mark.feature("quick-handoff-without-redis")
def test_a_handoff_whose_successor_cannot_start_is_refused_and_the_session_stays(
    host: Host, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    swarm = registry.load(host.folder)
    assert swarm is not None
    registry.save(host.folder, registry.Swarm(QUICK, str(tmp_path / "gone"), swarm.seats))
    assert cli.main(["handoff"], host.environ) == 1
    captured = capsys.readouterr()
    assert "accepted" not in captured.out
    assert "the successor cannot start now" in captured.err and str(tmp_path / "gone") in captured.err
    assert "This session stays open" in captured.err
    assert host.record().state == registry.READY


@pytest.mark.feature("quick-handoff-without-redis")
@pytest.mark.parametrize(
    ("result", "reason"),
    [
        (None, "herdr does not answer for pane w1:p1"),
        (subprocess.CompletedProcess([], 2, "", ""), "init-agent ended with exit 2"),
        (subprocess.TimeoutExpired([], 120), "the check of its start did not end within 120 s"),
    ],
)
def test_the_check_before_a_handoff_names_what_it_could_not_read(
    host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], result: Any, reason: str
) -> None:
    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[Any]:
        if isinstance(result, Exception):
            raise result
        return result

    host.alive = None if result is None else True
    monkeypatch.setattr(subprocess, "run", run)
    assert cli.main(["handoff"], host.environ) == 1
    assert f"cannot start now: {reason}\n" in capsys.readouterr().err
    assert host.record().state == registry.READY


def _sleeping(monkeypatch: pytest.MonkeyPatch, then: Callable[[int], None]) -> list[float]:
    from scripts.quick import recovery

    naps: list[float] = []

    def sleep(seconds: float) -> None:
        naps.append(seconds)
        then(len(naps))

    assert recovery.persist.__defaults__ is not None
    monkeypatch.setattr(recovery.persist, "__defaults__", (sleep,))
    return naps


def _refusing(host: Host, code: int, error: str) -> Callable[..., subprocess.CompletedProcess[Any]]:
    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[Any]:
        return subprocess.CompletedProcess(argv, code, "", error)

    return run


@pytest.mark.feature("quick-handoff-without-redis")
def test_a_failed_start_names_the_way_back_in_the_pane_and_is_tried_again(
    host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def repair(nap: int) -> None:
        if nap == 2:
            monkeypatch.setattr(subprocess, "run", host.run)

    naps = _sleeping(monkeypatch, repair)
    registry.set_state(host.folder, "master", registry.PENDING)
    host.alive = False
    monkeypatch.setattr(subprocess, "run", _refusing(host, 2, "agentihooks init-agent: no account is free"))
    argv = ["relaunch", "master", "--folder", str(host.folder), "--keep-trying"]
    assert cli.main(argv, host.environ) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "started"
    assert naps == [60.0, 120.0]
    assert len(host.shown) == 1
    said = host.shown[0]
    assert "master did not start again: agentihooks init-agent: no account is free\n" in said
    assert f"  agentihooks quick relaunch master --folder {host.folder} --force\n" in said
    assert "  agentihooks claude --resume first-master\n" in said
    assert f"  agentihooks quick relaunch master --folder {host.folder} --adopt\n" in said
    assert host.record().state == registry.READY


@pytest.mark.feature("quick-handoff-without-redis")
def test_a_start_that_never_works_ends_after_its_tries_and_leaves_the_seat_pending(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    naps = _sleeping(monkeypatch, lambda nap: None)
    host.alive = False
    _default(monkeypatch, launch.force, "end", lambda name: None)
    _default(monkeypatch, launch.force, "sleep", lambda seconds: None)
    monkeypatch.setattr(subprocess, "run", _refusing(host, 3, ""))
    monkeypatch.setattr(host, "show", lambda pane_id, text_file: False)
    argv = ["relaunch", "master", "--folder", str(host.folder), "--force", "--keep-trying"]
    assert cli.main(argv, host.environ) == 1
    assert naps == [60.0, 120.0, 240.0, 480.0]
    assert host.record().state == registry.PENDING
    assert not (paths.seat_dir(host.folder, "master") / "start-failed.txt").exists()


@pytest.mark.feature("quick-handoff-without-redis")
def test_a_pane_that_runs_something_is_never_typed_into_and_a_seat_taken_back_ends_the_tries(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    def adopt(nap: int) -> None:
        registry.adopt(host.folder, "master", host.pane, "returned-session")

    naps = _sleeping(monkeypatch, adopt)
    registry.set_state(host.folder, "master", registry.PENDING)
    _default(monkeypatch, launch.relaunch, "wait_s", 0.0)
    argv = ["relaunch", "master", "--folder", str(host.folder), "--keep-trying"]
    assert cli.main(argv, host.environ) == 1
    assert naps == [60.0] and host.shown == [] and host.openings == []
    assert (host.record().state, host.record().session_id) == (registry.READY, "returned-session")


@pytest.mark.feature("quick-handoff-without-redis")
@pytest.mark.parametrize(("state", "forced"), [(registry.PENDING, False), (registry.READY, True)])
def test_a_relaunch_typed_in_the_seats_own_pane_leaves_the_pane_first(
    host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], state: str, forced: bool
) -> None:
    detached: list[tuple[list[str], dict[str, Any]]] = []
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **options: detached.append((argv, options)))
    registry.set_state(host.folder, "master", state)
    option = ["--force"] if forced else []
    argv = ["relaunch", "master", "--folder", str(host.folder), *option]
    assert cli.main(argv, host.environ) == 0
    assert "master starts in this pane" in capsys.readouterr().out
    command, options = detached[0]
    assert command[1:] == ["-m", "scripts.quick.cli", *argv[:4], "--keep-trying", *option]
    assert options["start_new_session"] is True and options["env"] == host.environ
    assert len(detached) == 1 and host.record().state == state


@pytest.mark.feature("quick-handoff-without-redis")
def test_a_relaunch_of_a_seat_that_is_not_pending_answers_in_its_own_pane(
    host: Host, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["relaunch", "master", "--folder", str(host.folder)], host.environ) == 1
    assert capsys.readouterr().out == "not-pending\n"


@pytest.mark.feature("quick-handoff-without-redis")
@pytest.mark.parametrize("host", ["master"], indirect=True)
def test_adopt_from_the_wrong_pane_names_the_seats_own_pane_and_the_full_command(
    host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli.guard, "require", lambda environ: host.pane)
    assert cli.main(["relaunch", "eng-1", "--folder", str(host.folder), "--adopt"], host.environ) == 1
    out, err = capsys.readouterr()
    assert out == "pane-of-master\n"
    assert (
        f"agentihooks quick: eng-1 adopts only from inside its own pane, {SEATS['eng-1']}; run there: "
        f"agentihooks quick relaunch eng-1 --folder {host.folder} --adopt\n"
    ) == err


@pytest.mark.feature("quick-handoff-without-redis")
def test_status_names_each_seats_current_session_and_the_way_back(
    host: Host, capsys: pytest.CaptureFixture[str]
) -> None:
    registry.adopt(host.folder, "master", host.pane, "third-session")
    registry.adopt(host.folder, "eng-1", SEATS["eng-1"], "")
    assert cli.main(["status"], host.environ) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    restart = f"agentihooks quick relaunch master --folder {host.folder} --force"
    assert (rows[0]["resume"], rows[0]["restart"]) == ("agentihooks claude --resume third-session", restart)
    assert rows[1]["resume"] == ""


@pytest.mark.feature("quick-handoff-without-redis")
def test_the_way_back_to_a_codex_seat_and_the_notice_of_a_seat_without_a_session(tmp_path: Path) -> None:
    from scripts.quick import recovery

    codex = registry.Seat(2, "eng-1", "w1:p2", "codex", "n", session_id="abc")
    assert recovery.resume(codex) == "agentihooks codex resume abc"
    text = recovery.notice(tmp_path, registry.Seat(2, "eng-1", "w1:p2", "codex", "n"), "why")
    assert "why" in text and "To return to it" not in text


@pytest.mark.feature("quick-handoff-without-redis")
def test_a_program_seat_has_no_agent_start_to_check(tmp_path: Path) -> None:
    from scripts.quick import recovery

    seat = registry.Seat(2, "eng-1", "w1:p2", "program", "n", command=("/usr/bin/env",))
    found = member.Member(tmp_path, registry.Swarm(QUICK, "/work", (seat,)), seat)
    assert recovery.refusal(found, {}, lambda pane: None) == ""


@pytest.mark.feature("quick-seat-without-a-registered-account")
@pytest.mark.parametrize("host", ["master", "eng-1"], indirect=True)
@pytest.mark.parametrize("tokens", [{}, {"AH_CC_TOKEN_alpha": "unused"}])
def test_a_routed_seat_insists_on_an_account_only_where_one_is_registered(
    host: Host, monkeypatch: pytest.MonkeyPatch, tokens: dict[str, str]
) -> None:
    asked: list[list[str]] = []

    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[Any]:
        if argv[1:3] == ["-m", "scripts.init_agent"]:
            asked.append(argv[3:])
        return host.run(argv, **options)

    monkeypatch.setattr(subprocess, "run", run)
    host.environ |= tokens
    assert cli.main(["handoff"], host.environ) == 0
    host.alive = False
    argv = ["relaunch", host.seat, "--folder", str(host.folder)]
    assert cli.main(argv, _elsewhere(host)) == 0
    assert host.record().state == registry.READY
    assert [("--routed-only" in arguments, "--auth" in arguments) for arguments in asked] == [(bool(tokens), False)] * 2


@pytest.mark.feature("quick-handoff-without-redis")
def test_a_quick_seat_never_asks_a_redis_that_answers_and_leaves_no_admission_mark(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(launch_admission, "connect", lambda environ: pytest.fail("a quick seat asked for Redis"))
    marks = {name: "" if name == launch_admission.SWARM else "stale" for name in launch_admission.EXPORTS}
    seat = {member.QUICK_ENV: QUICK, member.SEAT_ENV: "eng-1", member.DIR_ENV: str(tmp_path)}
    environ = {**marks, **seat, "XDG_RUNTIME_DIR": str(tmp_path)}
    args = ["--host", "herdr", "--agent", "claude", "--dir", str(tmp_path), "--name", "n", "--prompt", "x", "--dry-run"]
    assert init_agent.main(args, environ) == 0
    launcher = next((tmp_path / "agentihooks-claude-terminal").glob("n-*.sh")).read_text()
    assert "server:inbox" not in launcher
    for name in launch_admission.EXPORTS:
        assert f"unset {name}\n" in launcher and f"export {name}=" not in launcher


@pytest.mark.feature("quick-handoff-without-redis")
@pytest.mark.parametrize("quick", [True, False])
def test_a_launch_of_a_ledger_swarm_is_still_refused_without_redis(tmp_path: Path, quick: bool) -> None:
    environ = {"AGENTIHOOKS_SWARM_REDIS_URL": f"unix://{tmp_path / 'none.sock'}", "HOME": str(tmp_path)}
    environ |= {launch_admission.SWARM: "mine", **({member.DIR_ENV: str(tmp_path)} if quick else {})}
    with pytest.raises(Unreachable, match="Redis is unreachable"):
        launch_admission.check(environ, "n", "claude", dry_run=True)


@pytest.mark.feature("handoff-without-redis-outside-a-swarm")
def test_an_ordinary_handoff_without_redis_is_admitted_with_no_mark_left(tmp_path: Path) -> None:
    kept = {"AGENTIHOOKS_SWARM_REDIS_URL": f"unix://{tmp_path / 'none.sock'}", "HOME": str(tmp_path)}
    environ = {**kept, **dict.fromkeys(launch_admission.EXPORTS, "stale"), launch_admission.SWARM: ""}
    args = argparse.Namespace(handoff=True, dry_run=False, execution="")
    init_agent._check_successor(args, environ, "n", "claude")
    assert environ == kept


@pytest.mark.feature("quick-seat-reopens-a-closed-pane")
@pytest.mark.parametrize("neighbour", [True, False])
def test_a_seat_whose_pane_was_closed_starts_in_a_new_pane_at_once(
    host: Host, monkeypatch: pytest.MonkeyPatch, neighbour: bool
) -> None:
    opened: list[tuple[object, ...]] = []

    def split(pane_id: str, directory: Path, environ: dict[str, str], ratio: float) -> herdr_host.Placement:
        opened.append(("beside", pane_id, directory))
        return herdr_host.Placement("w1", "t1", "w1:p9")

    def tab(directory: Path, title: str, *rest: object) -> herdr_host.Placement:
        opened.append(("tab", title, directory))
        return herdr_host.Placement("w1", "t2", "w1:p9")

    monkeypatch.setattr(herdr_host, "split_right", split)
    monkeypatch.setattr(herdr_host, "open_pane", tab)
    _default(monkeypatch, launch.force, "end", lambda name: None)
    _default(monkeypatch, launch.force, "sleep", lambda seconds: None)
    host.closed = {"w1:p1"} if neighbour else set(SEATS.values())
    host.pane, host.alive = "w1:p9", False
    directory = Path(host.environ["HOME"])
    assert cli.main(["relaunch", "master", "--folder", str(host.folder), "--force"], _elsewhere(host)) == 0
    assert opened == [("beside", "w1:p2", directory) if neighbour else ("tab", f"{QUICK}-master", directory)]
    seat = host.record()
    assert (seat.state, seat.pane_id, seat.session_id) == (registry.READY, "w1:p9", "successor-session")


@pytest.mark.feature("quick-seat-reopens-a-closed-pane")
def test_a_closed_pane_herdr_cannot_replace_is_named_at_once_with_the_way_out(
    host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(*args: object) -> herdr_host.Placement:
        raise herdr_host.HerdrError("no room")

    monkeypatch.setattr(herdr_host, "split_right", refuse)
    host.closed = {"w1:p1"}
    registry.set_state(host.folder, "master", registry.PENDING)
    assert cli.main(["relaunch", "master", "--folder", str(host.folder)], _elsewhere(host)) == 2
    said = capsys.readouterr().err
    assert "the pane of master is closed and herdr opened no new one: no room" in said
    assert f"agentihooks quick relaunch master --folder {host.folder} --adopt" in said
    assert (host.record().state, host.record().pane_id) == (registry.PENDING, "w1:p1")


@pytest.mark.feature("quick-seat-reopens-a-closed-pane")
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (herdr_host.HerdrError("herdr pane get: pane w1:p1 not found"), True),
        (herdr_host.HerdrError("herdr is not installed"), False),
        (subprocess.TimeoutExpired([], 30), False),
        (None, False),
    ],
)
def test_only_herdrs_own_answer_makes_a_pane_gone(
    monkeypatch: pytest.MonkeyPatch, error: Exception | None, expected: bool
) -> None:
    def answer(args: list[str], environ: dict[str, str]) -> dict[str, Any]:
        if error is not None:
            raise error
        return {"pane": {"workspace_id": "w1", "tab_id": "t1", "pane_id": "w1:p1"}}

    monkeypatch.setattr(herdr_host, "_cli", answer)
    assert herdr_host.gone("w1:p1", {}) is expected


@pytest.mark.feature("quick-handoff-without-redis")
def test_the_notice_is_printed_by_the_panes_own_shell(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    ran: list[tuple[list[str], dict[str, str]]] = []
    monkeypatch.setattr(herdr_host, "_cli", lambda args, environ: ran.append((args, environ)) or {})
    text = tmp_path / "a b.txt"
    assert tick.LiveHerdr({"E": "1"}).show("w1:p1", text) is True
    assert ran == [(["pane", "run", "w1:p1", f"cat '{text}'"], {"E": "1"})]

    def refuse(args: list[str], environ: dict[str, str]) -> dict[str, Any]:
        raise herdr_host.HerdrError("gone")

    monkeypatch.setattr(herdr_host, "_cli", refuse)
    assert tick.LiveHerdr({}).show("w1:p1", text) is False
