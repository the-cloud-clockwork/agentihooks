import time
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_prepush
from scripts.ci_prepush import tracked
from scripts.gates import push_stop
from tests.gates.test_push_stop import FLOOR_S, RESERVE_S, git, install_gate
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
