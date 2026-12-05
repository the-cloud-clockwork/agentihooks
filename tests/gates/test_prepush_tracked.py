import fcntl
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import ci_prepush
from scripts.ci_prepush import tracked
from scripts.gates import push_stop
from tests.gates.test_push_stop import FLOOR_S, RESERVE_S, git, gone, install_gate
from tests.gates.test_push_stop import rig as rig


def until_exists(path: Path) -> None:
    deadline = time.monotonic() + 10
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert path.exists()


def stamp_code() -> str:
    return (
        "from pathlib import Path\n"
        "import subprocess\n"
        "gitdir = subprocess.check_output(['git', 'rev-parse', '--absolute-git-dir'], text=True).strip()\n"
        "head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()\n"
        "(Path(gitdir) / 'ci_prepush').write_text(head)\n"
    )


@pytest.mark.feature("prepush-stop-tracked-run")
def test_a_current_stamp_authorizes_without_starting_the_gate(rig: Any) -> None:
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    log = install_gate(rig, 1)
    head = git(rig.tree, "rev-parse", "HEAD")
    ci_prepush.stamp_path(rig.tree).write_text(head)

    assert rig.stop().allowed
    assert rig.remote_head() == head
    assert not log.exists()


@pytest.mark.feature("prepush-stop-tracked-run")
def test_a_new_commit_cannot_use_an_old_success_stamp(rig: Any) -> None:
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    install_gate(rig, 1)
    ci_prepush.stamp_path(rig.tree).write_text(git(rig.tree, "rev-parse", "HEAD"))
    rig.commit()

    assert not rig.stop().allowed
    assert rig.remote_head() == ""
    assert not ci_prepush.passed(rig.tree)


@pytest.mark.feature("prepush-stop-tracked-run")
def test_a_second_stop_observes_the_same_running_gate(monkeypatch: pytest.MonkeyPatch, rig: Any) -> None:
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    release = rig.root / "release"
    log = install_gate(
        rig,
        0,
        before=(
            "from pathlib import Path\n"
            "import time\n"
            f"while not Path({str(release)!r}).exists():\n    time.sleep(0.01)\n" + stamp_code()
        ),
    )
    monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", RESERVE_S + FLOOR_S)
    try:
        rig.ticks[:] = [0.0]
        assert not rig.stop(started=0.0).allowed
        until_exists(log)
        rig.ticks[:] = [0.0]
        assert not rig.stop(started=0.0).allowed
        assert rig.remote_head() == ""
        assert len(log.read_text().splitlines()) == 1
    finally:
        release.touch()


def controlled_gate(rig: Any) -> tuple[Path, Path, Path]:
    release, started = rig.root / "release", rig.root / "started"
    stage = (
        "from pathlib import Path\nimport time\n"
        f"Path({str(started)!r}).touch()\n"
        f"while not Path({str(release)!r}).exists():\n    time.sleep(0.01)\n"
    )
    source = str(Path(ci_prepush.__file__).resolve())
    log = install_gate(
        rig,
        0,
        before=(
            "import importlib.util, sys\nfrom pathlib import Path\n"
            f"spec = importlib.util.spec_from_file_location('gate_under_proof', {source!r})\n"
            "module = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(module)\n"
            f"module.plan = lambda *args: [('controlled', [sys.executable, '-c', {stage!r}])]\n"
            "raise SystemExit(module.main(['--base', 'base']))\n"
        ),
    )
    return release, started, log


def until_finished(root: Path) -> None:
    state = ci_prepush.stamp_path(root).with_name("ci_prepush.run")
    deadline = time.monotonic() + 10
    while len(state.read_text().split()) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(state.read_text().split()) == 3


@pytest.mark.feature("prepush-stop-tracked-run")
def test_a_completed_current_run_stamps_and_publishes_without_a_second_run(
    monkeypatch: pytest.MonkeyPatch, rig: Any
) -> None:
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    release, started, log = controlled_gate(rig)
    monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", RESERVE_S + FLOOR_S)
    try:
        rig.ticks[:] = [0.0]
        assert not rig.stop(started=0.0).allowed
        until_exists(started)
        release.touch()
        until_finished(rig.tree)
        assert ci_prepush.passed(rig.tree)
        monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", 10)
        assert rig.stop().allowed
        assert rig.remote_head() == git(rig.tree, "rev-parse", "HEAD")
        assert len(log.read_text().splitlines()) == 1
    finally:
        release.touch()
        until_finished(rig.tree)


@pytest.mark.feature("prepush-stop-tracked-run")
@pytest.mark.parametrize("finished", [False, True])
def test_a_new_commit_invalidates_a_running_or_finished_run(
    monkeypatch: pytest.MonkeyPatch, rig: Any, finished: bool
) -> None:
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    release, started, log = controlled_gate(rig)
    monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", RESERVE_S + FLOOR_S)
    try:
        rig.ticks[:] = [0.0]
        assert not rig.stop(started=0.0).allowed
        until_exists(started)
        if finished:
            release.touch()
            until_finished(rig.tree)
            assert ci_prepush.passed(rig.tree)
        head = rig.commit("later")
        assert not ci_prepush.passed(rig.tree)
        if not finished:
            rig.ticks[:] = [0.0]
            assert not rig.stop(started=0.0).allowed
            assert len(log.read_text().splitlines()) == 1
            release.touch()
            until_finished(rig.tree)
            assert not ci_prepush.passed(rig.tree)
        assert rig.remote_head() == ""
        monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", 10)
        assert rig.stop().allowed
        assert rig.remote_head() == head
        assert len(log.read_text().splitlines()) == 2
    finally:
        release.touch()
        until_finished(rig.tree)


@pytest.mark.feature("prepush-stop-tracked-run")
def test_a_zero_exit_without_a_current_stamp_never_authorizes_a_push(rig: Any) -> None:
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    log = install_gate(rig, 0, before="raise SystemExit(0)\n")

    assert not rig.stop().allowed
    assert not rig.stop().allowed
    assert rig.remote_head() == ""
    assert len(log.read_text().splitlines()) == 1


@pytest.mark.feature("prepush-stop-tracked-run")
def test_a_failed_run_is_not_restarted_for_the_same_commit(rig: Any) -> None:
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    log = install_gate(rig, 1)

    assert not rig.stop().allowed
    assert tracked.observe(rig.tree, FLOOR_S) == "failed"
    assert not rig.stop().allowed
    assert len(log.read_text().splitlines()) == 1
    assert rig.remote_head() == ""


@pytest.mark.feature("prepush-stop-tracked-run")
def test_observe_returns_running_within_its_budget_while_the_gate_runs(rig: Any) -> None:
    release = rig.root / "release"
    install_gate(
        rig,
        1,
        before=(
            "import time\ndeadline = time.monotonic() + 3\n"
            f"while not Path({str(release)!r}).exists() and time.monotonic() < deadline:\n    time.sleep(0.01)\n"
        ),
    )
    try:
        assert tracked.observe(rig.tree, 0.05) == "running"
    finally:
        release.touch()
        until_finished(rig.tree)


@pytest.mark.feature("prepush-stop-tracked-run")
def test_observe_reports_a_run_holding_the_lock_as_running_and_starts_none(rig: Any) -> None:
    log = install_gate(rig, 1)
    stamp = ci_prepush.stamp_path(rig.tree)
    with stamp.with_name("ci_prepush.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert tracked.observe(rig.tree, 0.2) == "running"
    assert not log.exists()
    assert not stamp.with_name("ci_prepush.run").exists()


@pytest.mark.feature("prepush-stop-tracked-run")
@pytest.mark.parametrize(("code", "status"), [(0, "passed"), (1, "failed")])
def test_observe_names_the_result_of_the_current_commit_run(rig: Any, code: int, status: str) -> None:
    log = install_gate(rig, code)

    assert tracked.observe(rig.tree, 10) == status
    assert tracked.observe(rig.tree, 10) == status
    assert len(log.read_text().splitlines()) == 1


@pytest.mark.feature("prepush-stop-tracked-run")
@pytest.mark.parametrize("record", ["", "{head}"])
def test_observe_reruns_an_unfinished_record_for_the_current_commit(rig: Any, record: str) -> None:
    log = install_gate(rig, 0)
    head = git(rig.tree, "rev-parse", "HEAD")
    state = ci_prepush.stamp_path(rig.tree).with_name("ci_prepush.run")
    state.write_text(record.format(head=head))

    assert tracked.observe(rig.tree, 10) == "passed"
    assert state.read_text().split()[:2] == [head, "0"]
    assert len(log.read_text().splitlines()) == 1


@pytest.mark.feature("prepush-stop-tracked-run")
def test_a_gate_stamping_the_head_it_reads_last_cannot_stamp_a_commit_made_during_the_run(rig: Any) -> None:
    release = rig.root / "release"
    install_gate(
        rig,
        1,
        before=(
            "import time\ndeadline = time.monotonic() + 3\n"
            f"while not Path({str(release)!r}).exists() and time.monotonic() < deadline:\n    time.sleep(0.01)\n"
            + stamp_code()
            + "raise SystemExit(0)\n"
        ),
    )
    try:
        assert tracked.observe(rig.tree, 0.05) == "running"
        rig.commit("later")
    finally:
        release.touch()
        until_finished(rig.tree)

    assert not ci_prepush.passed(rig.tree)
    assert not ci_prepush.stamp_path(rig.tree).exists()


@pytest.mark.feature("prepush-stop-tracked-run")
def test_the_tracked_worker_leaves_the_callers_session_streams_and_directory(rig: Any) -> None:
    probe = rig.root / "probe"
    install_gate(
        rig,
        1,
        before=(
            "parent = os.getppid()\n"
            f"Path({str(probe)!r}).write_text(' '.join([os.readlink('/proc/self/fd/0'), "
            "str(os.getsid(0) == parent), os.readlink(f'/proc/{parent}/cwd')]))\n"
        ),
    )
    read, write = os.pipe()
    saved = os.dup(0)
    os.dup2(read, 0)
    try:
        assert tracked.observe(rig.tree, 10) == "failed"
    finally:
        os.dup2(saved, 0)
        for descriptor in (saved, read, write):
            os.close(descriptor)
    output = ci_prepush.stamp_path(rig.tree).with_name("ci_prepush.log").read_text()

    assert probe.read_text().split() == ["/dev/null", "True", str(rig.tree.resolve())]
    assert sorted(output.splitlines()) == ["gate errors", "gate output"]


@pytest.mark.feature("prepush-stop-tracked-run")
def test_work_grades_its_commit_in_the_tree_holding_the_lock_and_records_the_result(
    monkeypatch: pytest.MonkeyPatch, rig: Any
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_PREPUSH_HEAD", raising=False)
    probe, state = rig.root / "probe", rig.root / "state"
    descriptor = os.open(rig.root / "lock", os.O_WRONLY | os.O_CREAT)
    try:
        log = install_gate(
            rig,
            3,
            before=(
                f"os.fstat({descriptor})\n"
                f"Path({str(probe)!r}).write_text(os.environ.get('AGENTIHOOKS_PREPUSH_HEAD', ''))\n"
            ),
        )
        head = git(rig.tree, "rev-parse", "HEAD")
        monkeypatch.setattr(tracked, "time", SimpleNamespace(monotonic=iter([10.0, 12.5]).__next__, time=lambda: 0.0))
        assert tracked.work(rig.tree, head, state, descriptor) == 3
    finally:
        os.close(descriptor)

    assert state.read_text() == f"{head} 3 2.500000"
    assert probe.read_text() == head
    assert log.read_text() == f"{rig.tree} \n"


@pytest.mark.feature("prepush-stop-tracked-run")
@pytest.mark.parametrize("current", [False, True])
def test_work_keeps_a_stamp_only_when_it_names_the_graded_commit(
    monkeypatch: pytest.MonkeyPatch, rig: Any, current: bool
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_PREPUSH_HEAD", raising=False)
    stamp = ci_prepush.stamp_path(rig.tree)
    written = "head" if current else repr("0" * 40)
    install_gate(rig, 1, before=f"Path({str(stamp)!r}).write_text({written})\nraise SystemExit(0)\n")
    descriptor = os.open(rig.root / "lock", os.O_WRONLY | os.O_CREAT)
    try:
        assert (
            tracked.work(rig.tree, git(rig.tree, "rev-parse", "HEAD"), stamp.with_name("ci_prepush.run"), descriptor)
            == 0
        )
    finally:
        os.close(descriptor)

    assert stamp.exists() is current
    assert ci_prepush.passed(rig.tree) is current
    assert stamp.with_name("ci_prepush.run").read_text().split()[1] == ("0" if current else "1")


@pytest.mark.feature("prepush-stop-tracked-run")
def test_work_keeps_neither_a_stamp_nor_a_result_when_the_tree_ends_dirty(
    monkeypatch: pytest.MonkeyPatch, rig: Any
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_PREPUSH_HEAD", raising=False)
    stamp = ci_prepush.stamp_path(rig.tree)
    state = stamp.with_name("ci_prepush.run")
    install_gate(
        rig,
        1,
        before=f"Path({str(stamp)!r}).write_text(head)\nPath('readme').write_text('edited')\nraise SystemExit(0)\n",
    )
    head = git(rig.tree, "rev-parse", "HEAD")
    state.write_text(head)
    descriptor = os.open(rig.root / "lock", os.O_WRONLY | os.O_CREAT)
    try:
        assert tracked.work(rig.tree, head, state, descriptor) == 0
    finally:
        os.close(descriptor)

    assert not stamp.exists()
    fields = state.read_text().split()
    assert fields[0] == head and fields[1].startswith("running:") and len(fields) == 2


@pytest.mark.feature("prepush-stop-tracked-run")
def test_a_run_refused_on_a_dirty_tree_is_run_again_once_the_tree_is_clean(rig: Any) -> None:
    log = install_gate(rig, 0)
    readme = rig.tree / "readme"
    readme.write_text("edited\n")

    assert tracked.observe(rig.tree, 10) == "failed"
    assert not ci_prepush.stamp_path(rig.tree).exists()
    readme.write_text("seed\n")
    assert tracked.observe(rig.tree, 10) == "passed"
    assert len(log.read_text().splitlines()) == 2


def one_step(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci_prepush, "plan", lambda *args: [("controlled", [sys.executable, "-c", "pass"])])


def passing(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(command, 0)


@pytest.mark.feature("prepush-stop-tracked-run")
def test_run_grades_nothing_when_the_tracked_run_started_on_another_commit(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, rig: Any
) -> None:
    one_step(monkeypatch)
    monkeypatch.setenv("AGENTIHOOKS_PREPUSH_HEAD", "0" * 40)
    calls: list[list[str]] = []

    def record(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return passing(command)

    assert ci_prepush.run(rig.tree, "base", record) == 1

    assert calls == []
    assert not ci_prepush.passed(rig.tree)
    assert capsys.readouterr().out == (
        "ci_prepush: HEAD changed before the tracked run started; run again on the current commit.\n"
    )


@pytest.mark.feature("prepush-stop-tracked-run")
def test_run_stamps_the_commit_the_tracked_run_started_on(monkeypatch: pytest.MonkeyPatch, rig: Any) -> None:
    one_step(monkeypatch)
    monkeypatch.setenv("AGENTIHOOKS_PREPUSH_HEAD", git(rig.tree, "rev-parse", "HEAD"))

    assert ci_prepush.run(rig.tree, "base", passing) == 0
    assert ci_prepush.passed(rig.tree)


@pytest.mark.feature("prepush-stop-tracked-run")
def test_run_leaves_no_stamp_when_head_moves_during_the_gates(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, rig: Any
) -> None:
    one_step(monkeypatch)
    monkeypatch.delenv("AGENTIHOOKS_PREPUSH_HEAD", raising=False)

    def commit_during(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        rig.commit("later")
        return passing(command)

    assert ci_prepush.run(rig.tree, "base", commit_during) == 1

    assert not ci_prepush.stamp_path(rig.tree).exists()
    assert capsys.readouterr().out == (
        "ci_prepush: controlled\nci_prepush: HEAD changed during the run; run again on the current commit.\n"
    )


@pytest.mark.feature("prepush-stop-tracked-run")
def test_run_leaves_no_stamp_when_tracked_files_change_during_the_gates(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, rig: Any
) -> None:
    one_step(monkeypatch)
    monkeypatch.delenv("AGENTIHOOKS_PREPUSH_HEAD", raising=False)

    def edit_during(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        (rig.tree / "readme").write_text("edited\n")
        return passing(command)

    assert ci_prepush.run(rig.tree, "base", edit_during) == 1

    assert not ci_prepush.stamp_path(rig.tree).exists()
    assert capsys.readouterr().out == (
        "ci_prepush: controlled\n"
        "ci_prepush: tracked files changed during the run; commit or set them aside and run again.\n"
    )


def wrap_git(rig: Any, monkeypatch: pytest.MonkeyPatch) -> Path:
    calls, folder = rig.root / "git.calls", rig.root / "bin"
    folder.mkdir()
    wrapper = folder / "git"
    wrapper.write_text(
        "#!/bin/sh\n"
        f'printf \'%s %s\\n\' "${{GIT_OPTIONAL_LOCKS:-unset}}" "$*" >> {shlex.quote(str(calls))}\n'
        f'exec {shlex.quote(str(shutil.which("git")))} "$@"\n'
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    return calls


@pytest.mark.feature("prepush-stop-tracked-run")
def test_every_git_status_of_the_tracked_worker_takes_no_optional_lock(
    monkeypatch: pytest.MonkeyPatch, rig: Any
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_PREPUSH_HEAD", raising=False)
    monkeypatch.delenv("GIT_OPTIONAL_LOCKS", raising=False)
    release, _, _ = controlled_gate(rig)
    release.touch()
    head = git(rig.tree, "rev-parse", "HEAD")
    state = ci_prepush.stamp_path(rig.tree).with_name("ci_prepush.run")
    calls = wrap_git(rig, monkeypatch)
    descriptor = os.open(rig.root / "lock", os.O_WRONLY | os.O_CREAT)
    try:
        assert tracked.work(rig.tree, head, state, descriptor) == 0
    finally:
        os.close(descriptor)

    statuses = [line.split() for line in calls.read_text().splitlines() if " status " in line]
    assert len(statuses) == 3
    assert all(words[0] == "0" or "--no-optional-locks" in words for words in statuses)


@pytest.mark.feature("prepush-stop-tracked-run")
def test_observe_runs_the_gate_again_when_a_passing_record_lost_its_stamp(rig: Any) -> None:
    log = install_gate(rig, 0)
    head = git(rig.tree, "rev-parse", "HEAD")
    ci_prepush.stamp_path(rig.tree).with_name("ci_prepush.run").write_text(f"{head} 0 1.000000")

    assert tracked.observe(rig.tree, 10) == "passed"
    assert log.is_file() and len(log.read_text().splitlines()) == 1


@pytest.mark.feature("prepush-stop-tracked-run")
def test_the_running_record_names_the_worker_and_its_start(rig: Any) -> None:
    release = rig.root / "release"
    install_gate(
        rig,
        1,
        before=(
            "import time\ndeadline = time.monotonic() + 3\n"
            f"while not Path({str(release)!r}).exists() and time.monotonic() < deadline:\n    time.sleep(0.01)\n"
        ),
    )
    head = git(rig.tree, "rev-parse", "HEAD")
    state = ci_prepush.stamp_path(rig.tree).with_name("ci_prepush.run")
    try:
        assert tracked.observe(rig.tree, 0.05) == "running"
        deadline = time.monotonic() + 10
        while len(state.read_text().split()) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        fields = state.read_text().split()
        running = fields[1].split(":") if len(fields) == 2 else []
        command = Path(f"/proc/{running[1]}/cmdline").read_bytes() if len(running) == 3 else b""
    finally:
        release.touch()
        until_finished(rig.tree)

    assert fields[0] == head
    assert running[:1] == ["running"]
    assert b"tracked.py" in command
    assert abs(int(running[2]) - time.time()) < 60


@pytest.mark.wall_clock
@pytest.mark.feature("prepush-stop-tracked-run")
def test_a_gate_past_the_deadline_is_stopped_with_its_group_and_leaves_no_result(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, rig: Any
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_PREPUSH_HEAD", raising=False)
    monkeypatch.setattr(tracked, "DEADLINE_S", 0.5, raising=False)
    pids = rig.root / "pids"
    install_gate(
        rig,
        0,
        before=(
            "import sys, time\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)'])\n"
            f"Path({str(pids)!r}).write_text(f'{{os.getpid()}} {{child.pid}}')\n"
            "time.sleep(3)\n"
        ),
    )
    head = git(rig.tree, "rev-parse", "HEAD")
    state = ci_prepush.stamp_path(rig.tree).with_name("ci_prepush.run")
    descriptor = os.open(rig.root / "lock", os.O_WRONLY | os.O_CREAT)
    started = time.monotonic()
    try:
        tracked.work(rig.tree, head, state, descriptor)
    finally:
        os.close(descriptor)
    took = time.monotonic() - started

    assert took < 2.5
    assert all(gone(int(pid)) for pid in pids.read_text().split())
    fields = state.read_text().split()
    assert fields[0] == head and fields[1].startswith("running:")
    assert not ci_prepush.passed(rig.tree)
    assert "ran past" in capsys.readouterr().out


@pytest.mark.feature("prepush-stop-tracked-run")
def test_observe_waits_within_its_budget_for_a_run_that_ends_in_it(rig: Any) -> None:
    release = rig.root / "release"
    log = install_gate(
        rig,
        0,
        before=(
            "import time\ndeadline = time.monotonic() + 5\n"
            f"while not Path({str(release)!r}).exists() and time.monotonic() < deadline:\n    time.sleep(0.01)\n"
        ),
    )
    timer = threading.Timer(0.5, release.touch)
    try:
        assert tracked.observe(rig.tree, 0.05) == "running"
        timer.start()
        assert tracked.observe(rig.tree, 4) == "passed"
        assert len(log.read_text().splitlines()) == 1
    finally:
        timer.cancel()
        release.touch()
        until_finished(rig.tree)


@pytest.mark.feature("prepush-stop-tracked-run")
def test_a_hand_run_waits_for_the_tracked_run_holding_the_lock_before_it_grades(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, rig: Any
) -> None:
    graded = rig.root / "graded"
    monkeypatch.setattr(
        ci_prepush, "plan", lambda *args: [("controlled", [sys.executable, "-c", f"open({str(graded)!r}, 'w')"])]
    )
    monkeypatch.delenv("AGENTIHOOKS_PREPUSH_HEAD", raising=False)
    monkeypatch.chdir(rig.tree)
    results: list[int] = []
    hand = threading.Thread(target=lambda: results.append(ci_prepush.main(["--base", "base"])))
    with ci_prepush.stamp_path(rig.tree).with_name("ci_prepush.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        hand.start()
        time.sleep(0.5)
        held = (hand.is_alive(), graded.exists())
    hand.join(10)

    assert held == (True, False)
    assert results == [0]
    assert ci_prepush.passed(rig.tree)
    assert capsys.readouterr().out.startswith("ci_prepush: waiting for the tracked run")
