"""The root hive ends its run between beats when its checkout moved, so its unit starts it again on the new code."""

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.hive import daemon, dispatch

CHECKOUT = Path(daemon.__file__).resolve().parents[2]


def _hive(
    monkeypatch: pytest.MonkeyPatch, revisions: list[str], wait: Mock, busy: list[bool] | None = None
) -> tuple[list[Path], list[str]]:
    """Run the beat loop on stubs: each revision read takes the next of revisions, each beat records the hive id and
    each resume worker check after a beat takes the next of busy, idle when busy is not given."""
    roots: list[Path] = []
    beats: list[str] = []
    readings = iter(revisions)
    workers = iter(busy) if busy is not None else None

    def revision(root: Path) -> str:
        roots.append(root)
        return next(readings)

    monkeypatch.delenv("HIVE_READY_FILE", raising=False)
    monkeypatch.setattr(daemon, "revision", revision)
    monkeypatch.setattr(daemon.dispatch, "busy", lambda: next(workers) if workers is not None else False)
    monkeypatch.setattr(daemon, "hive_id", lambda: "root")
    monkeypatch.setattr(daemon, "beat", lambda redis, hive: beats.append(hive))
    monkeypatch.setattr(daemon.quota_refresh, "refresh", lambda environ: None)
    monkeypatch.setattr(daemon.quota_refresh, "start", lambda environ, worker, attempted_at: (None, attempted_at))
    monkeypatch.setattr(daemon.github_app_cli, "renew", lambda renewed, now: renewed)
    monkeypatch.setattr(daemon.bundle_refresh, "refresh", lambda last, now, environ: last)
    monkeypatch.setattr(daemon, "scheduled_wait", wait)
    return roots, beats


def _connect() -> Mock:
    connection = object()
    return Mock(side_effect=[(connection, connection), AssertionError("reconnected")])


@pytest.mark.feature("hive-restart-on-checkout-move")
def test_a_moved_checkout_ends_the_hive_run_after_its_beat(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wait = Mock(side_effect=[None, AssertionError("waited after the checkout moved")])
    roots, beats = _hive(monkeypatch, ["loaded", "loaded", "moved"], wait)
    daemon.run(_connect())
    assert beats == ["root", "root"]
    assert wait.call_count == 1
    assert roots == [CHECKOUT, CHECKOUT, CHECKOUT]
    assert (
        f"the hive {os.getpid()} restarts on the new code: the checkout moved from loaded to moved"
        in capsys.readouterr().err.splitlines()
    )


@pytest.mark.feature("hive-restart-on-checkout-move")
def test_an_unchanged_checkout_keeps_the_hive_beating(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wait = Mock(side_effect=[None, None, KeyboardInterrupt])
    roots, beats = _hive(monkeypatch, ["loaded"] * 4, wait)
    with pytest.raises(KeyboardInterrupt):
        daemon.run(_connect())
    assert beats == ["root", "root", "root"]
    assert wait.call_count == 3
    assert roots == [CHECKOUT] * 4
    assert "restarts on the new code" not in capsys.readouterr().err


@pytest.mark.feature("hive-restart-on-checkout-move")
def test_an_unreadable_checkout_keeps_the_hive_beating(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wait = Mock(side_effect=[None, KeyboardInterrupt])
    _, beats = _hive(monkeypatch, ["loaded", "", "loaded"], wait)
    with pytest.raises(KeyboardInterrupt):
        daemon.run(_connect())
    assert beats == ["root", "root"]
    assert "restarts on the new code" not in capsys.readouterr().err


@pytest.mark.feature("hive-restart-on-checkout-move")
def test_a_checkout_unread_at_start_restarts_the_hive_once_it_reads(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wait = Mock(side_effect=AssertionError("waited after the checkout became readable"))
    _, beats = _hive(monkeypatch, ["", "abc"], wait)
    daemon.run(_connect())
    assert beats == ["root"]
    assert (
        f"the hive {os.getpid()} restarts on the new code: the checkout moved from  to abc"
        in capsys.readouterr().err.splitlines()
    )


@pytest.mark.feature("hive-restart-on-checkout-move")
def test_a_moved_checkout_waits_for_running_resume_orders(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wait = Mock(side_effect=[None, AssertionError("waited after the resume orders finished")])
    roots, beats = _hive(monkeypatch, ["loaded", "moved"], wait, busy=[True, False])
    daemon.run(_connect())
    assert beats == ["root", "root"]
    assert wait.call_count == 1
    assert roots == [CHECKOUT, CHECKOUT]
    assert capsys.readouterr().err.count("restarts on the new code") == 1


@pytest.mark.feature("hive-restart-waits-resume-processes")
def test_a_moved_checkout_waits_for_a_running_resume_process(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import orders
    from tests.store_double import StoreDouble

    resume = Mock()
    resume.poll.return_value = None

    def resume_ends(*args: object, **kwargs: object) -> None:
        if resume.poll.return_value is not None:
            raise AssertionError("waited after the resume process ended")
        resume.poll.return_value = 0

    busy = dispatch.busy
    monkeypatch.setattr(dispatch, "_resumes", [])
    with monkeypatch.context() as spawn:
        spawn.setattr(orders.subprocess, "Popen", Mock(return_value=resume))
        redis = StoreDouble()
        order = orders.CommandOrder("resume:x:1:1", "resume", "rig", "engineer", "x", 1, "continue", 5, "pane")
        orders.Consumer(redis, "root", Mock())._spawn_resume(order)
    roots, beats = _hive(monkeypatch, ["loaded", "moved"], Mock(side_effect=resume_ends))
    monkeypatch.setattr(dispatch, "busy", busy)
    daemon.run(_connect())
    assert beats == ["root", "root"]
    assert roots == [CHECKOUT, CHECKOUT]
    assert capsys.readouterr().err.count("restarts on the new code") == 1


@pytest.mark.feature("hive-restart-waits-resume-processes")
def test_busy_holds_while_a_tracked_resume_process_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    ended, running, later = Mock(), Mock(), Mock()
    ended.poll.return_value = 0
    running.poll.return_value = None
    later.poll.return_value = None
    monkeypatch.setattr(dispatch, "_resumes", [])
    dispatch.track(ended)
    assert dispatch.busy() is False
    dispatch.track(running)
    assert dispatch.busy() is True
    dispatch.track(later)
    assert dispatch._resumes == [running, later]
    running.poll.return_value = 0
    assert dispatch.busy() is True
    later.poll.return_value = 0
    assert dispatch.busy() is False


def _keeper(monkeypatch: pytest.MonkeyPatch, age: float = 0.0) -> list[Mock]:
    """Stub the login keeper: each start finds the running pass or begins the next one, begun ``age`` seconds ago."""
    passes: list[Mock] = []

    def start(environ: object, worker: Mock | None, attempted_at: float) -> tuple[Mock, float]:
        if worker is not None and worker.is_alive():
            return worker, attempted_at
        passes.append(Mock(is_alive=Mock(return_value=True)))
        return passes[-1], time.monotonic() - age

    monkeypatch.setattr(daemon.master_login_recovery, "start", start)
    return passes


@pytest.mark.feature("hive-restart-waits-login-renewal")
def test_a_moved_checkout_waits_for_a_running_login_pass_and_starts_no_other(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    passes = _keeper(monkeypatch)

    def pass_ends(*args: object, **kwargs: object) -> None:
        if not passes[-1].is_alive():
            raise AssertionError("waited after the login pass ended")
        passes[-1].is_alive.return_value = False

    roots, beats = _hive(monkeypatch, ["loaded", "moved"], Mock(side_effect=pass_ends))
    daemon.run(_connect())
    assert beats == ["root", "root"]
    assert len(passes) == 1
    assert roots == [CHECKOUT, CHECKOUT]
    assert capsys.readouterr().err.count("restarts on the new code") == 1


@pytest.mark.feature("hive-restart-waits-login-renewal")
@pytest.mark.parametrize(("age", "beaten"), [(590.0, 2), (610.0, 1)])
def test_a_login_pass_that_hangs_holds_the_restart_ten_minutes_at_most(
    monkeypatch: pytest.MonkeyPatch, age: float, beaten: int
) -> None:
    passes = _keeper(monkeypatch, age)
    _, beats = _hive(
        monkeypatch,
        ["loaded", "moved"],
        Mock(side_effect=lambda *args, **kwargs: setattr(passes[-1].is_alive, "return_value", False)),
    )
    daemon.run(_connect())
    assert len(beats) == beaten


@pytest.mark.feature("hive-restart-waits-login-renewal")
def test_the_login_keeper_goes_on_while_the_checkout_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    passes = _keeper(monkeypatch)

    def pass_ends(*args: object, **kwargs: object) -> None:
        passes[-1].is_alive.return_value = False
        if len(passes) == 2:
            raise KeyboardInterrupt

    _hive(monkeypatch, ["loaded"] * 4, Mock(side_effect=pass_ends))
    with pytest.raises(KeyboardInterrupt):
        daemon.run(_connect())
    assert len(passes) == 2


STALE = 'Environment="PATH=/usr/bin:/mnt/c/Windows:/bin"\n'


def _unit_file(text: str) -> Path:
    unit = Path.home() / ".config" / "systemd" / "user" / daemon.UNIT
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(text)
    return unit


@pytest.mark.feature("plain-linux-runtime")
def test_a_moved_checkout_writes_the_unit_once_before_the_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    unit = _unit_file(STALE)
    systemctl, children = Mock(return_value=Mock(returncode=0)), list[tuple[list[str], Path]]()

    def child(argv: list[str], *, cwd: Path, **_: object) -> Mock:
        children.append((argv, cwd))
        daemon.install("/bin/agentihooks", unit.parent, systemctl)
        return Mock(returncode=0)

    monkeypatch.setenv("PATH", "/usr/bin:/mnt/c/Windows:/bin")
    monkeypatch.setattr(daemon.subprocess, "run", child)
    _, beats = _hive(monkeypatch, ["loaded", "moved"], Mock(side_effect=AssertionError("waited after the move")))
    daemon.run(_connect())
    assert beats == ["root"]
    assert children == [([sys.executable, "-m", "scripts.entry", "hive", "install"], CHECKOUT)]
    assert unit.read_text() == daemon.unit("/bin/agentihooks")
    assert "/mnt/c" not in unit.read_text()
    assert all("restart" not in call.args[0] for call in systemctl.call_args_list)


@pytest.mark.feature("plain-linux-runtime")
def test_a_moved_checkout_installs_no_unit_where_none_is(monkeypatch: pytest.MonkeyPatch) -> None:
    child = Mock()
    monkeypatch.setattr(daemon.subprocess, "run", child)
    _, beats = _hive(monkeypatch, ["loaded", "moved"], Mock(side_effect=AssertionError("waited after the move")))
    daemon.run(_connect())
    assert beats == ["root"]
    child.assert_not_called()


@pytest.mark.feature("plain-linux-runtime")
@pytest.mark.parametrize(
    ("child", "said"),
    [
        (Mock(return_value=Mock(returncode=1, stderr="no systemd\n")), "no systemd"),
        (Mock(side_effect=subprocess.TimeoutExpired("hive install", 60)), "timed out after 60 seconds"),
    ],
)
def test_a_failed_unit_install_is_told_and_still_restarts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], child: Mock, said: str
) -> None:
    unit = _unit_file(STALE)
    monkeypatch.setattr(daemon.subprocess, "run", child)
    _, beats = _hive(monkeypatch, ["loaded", "moved"], Mock(side_effect=AssertionError("waited after the move")))
    daemon.run(_connect())
    assert beats == ["root"]
    assert unit.read_text() == STALE
    told = [line for line in capsys.readouterr().err.splitlines() if line.startswith("hive unit not renewed")]
    assert len(told) == 1 and said in told[0]


@pytest.mark.feature("plain-linux-runtime")
def test_a_launch_begun_during_the_unit_install_holds_the_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    _unit_file(STALE)
    monkeypatch.setattr(daemon.subprocess, "run", Mock(return_value=Mock(returncode=0)))
    wait = Mock(side_effect=[None, AssertionError("waited after the launch ended")])
    _, beats = _hive(monkeypatch, ["loaded", "moved", "moved"], wait, busy=[False, True, False, False])
    daemon.run(_connect())
    assert beats == ["root", "root"]


def _own_checkout(folder: Path) -> Path:
    """A copy of the code under test that is a linked git worktree, as the lab's trees are."""
    for name in ("hooks", "scripts", "profiles"):
        shutil.copytree(CHECKOUT / name, folder / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (folder / ".git").write_text("gitdir: /work/repositories/agentihooks/worktrees/head\n")
    return folder


@pytest.mark.feature("plain-linux-runtime")
def test_the_real_unit_install_replaces_a_stale_unit_and_leaves_an_equal_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    unit, tools, log = _unit_file(STALE), tmp_path / "tools", tmp_path / "systemctl.log"
    tools.mkdir()
    for name, body in (("systemctl", f'echo "$*" >> "{log}"'), ("agentihooks", "exit 0")):
        (tools / name).write_text(f"#!/bin/sh\n{body}\n")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("HOME", str(Path.home()))
    monkeypatch.setenv("PATH", f"{tools}:/mnt/c/Windows:/usr/bin:/bin")
    monkeypatch.setattr(daemon, "ROOT", _own_checkout(tmp_path / "checkout"))
    assert daemon._unit_renewed()
    written = unit.read_text()
    assert "/mnt/c" not in written and f'ExecStart="{tools}/agentihooks" hive run\n' in written
    assert log.read_text().splitlines().count("--user daemon-reload") == 1
    before = unit.stat().st_mtime_ns
    assert daemon._unit_renewed()
    assert unit.stat().st_mtime_ns == before
    lines = log.read_text().splitlines()
    assert lines.count("--user daemon-reload") == 1
    assert not any("restart" in line for line in lines)
