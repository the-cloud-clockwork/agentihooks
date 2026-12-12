import fcntl
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from scripts import type_env

_WORKERS = "AGENTIHOOKS_TYPE_WORKERS"


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / ".github").mkdir(parents=True)
    for name in type_env.INPUTS:
        (root / name).write_text(f"{name}\n")
    return root


def _environments(home: Path) -> list[str]:
    return sorted(path.name for path in home.iterdir() if path.is_dir())


class _Uv:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, str] | None]] = []

    def __call__(self, command: list[str], check: bool, env: dict[str, str] | None = None) -> Any:
        assert check
        self.calls.append((command, env))
        if command[1] == "venv":
            Path(command[-1], "bin").mkdir(parents=True, exist_ok=True)
            Path(command[-1], "bin", "python").touch()
        return subprocess.CompletedProcess(command, 0)


def _use(returned: list[Path], root: Path, home: Path, uv: _Uv) -> None:
    returned.append(type_env.environment(root, home, uv))


@pytest.mark.parametrize("name", type_env.INPUTS)
def test_the_key_follows_every_input_that_decides_the_packages(tmp_path: Path, name: str) -> None:
    root = _root(tmp_path)
    before = type_env.key(root)

    (root / name).write_text("moved\n")

    assert type_env.key(root) != before


def test_the_environment_is_built_with_the_ci_install_command(tmp_path: Path) -> None:
    root = _root(tmp_path)
    home = tmp_path / "cache" / "home"
    uv = _Uv()

    python = type_env.environment(root, home, uv)

    target = home / type_env.key(root)
    assert python == target / "bin" / "python"
    assert uv.calls == [
        (["uv", "venv", "-q", "--clear", "--python", "3.12", str(target)], None),
        (
            [
                "uv",
                "pip",
                "install",
                "-q",
                "--python",
                str(python),
                "--constraint",
                str(root / ".github/test-requirements.lock"),
                "--excludes",
                str(root / ".github/test-excludes.txt"),
                "-e",
                f"{root}[dev,all]",
            ],
            uv.calls[1][1],
        ),
    ]
    assert uv.calls[1][1] is not None
    assert uv.calls[1][1]["UV_CONSTRAINT"] == str(root / ".github/test-constraints.txt")
    assert (target / type_env.READY).is_file()


def test_a_built_environment_is_reused(tmp_path: Path) -> None:
    root = _root(tmp_path)
    home = tmp_path / "home"
    type_env.environment(root, home, _Uv())
    uv = _Uv()

    type_env.environment(root, home, uv)

    assert uv.calls == []


def test_a_build_removes_only_environments_unused_for_a_week(tmp_path: Path) -> None:
    root = _root(tmp_path)
    home = tmp_path / "home"
    type_env.environment(root, home, _Uv())
    old = home / type_env.key(root)
    (root / type_env.LOCK).write_text("recent\n")
    type_env.environment(root, home, _Uv())
    recent = home / type_env.key(root)
    aged = time.time() - type_env.STALE_SECONDS - 60
    os.utime(old / type_env.READY, (aged, aged))
    (root / type_env.LOCK).write_text("moved\n")

    type_env.environment(root, home, _Uv())

    assert _environments(home) == sorted([recent.name, type_env.key(root)])


def test_a_build_keeps_only_the_most_recently_used_environments(tmp_path: Path) -> None:
    root = _root(tmp_path)
    home = tmp_path / "home"
    built = []
    for number in range(type_env.MAX_ENVIRONMENTS + 1):
        (root / type_env.LOCK).write_text(f"{number}\n")
        type_env.environment(root, home, _Uv())
        used = time.time() - 100 + number
        os.utime(home / type_env.key(root) / type_env.READY, (used, used))
        built.append(type_env.key(root))

    assert _environments(home) == sorted(built[1:])


def test_a_build_keeps_an_environment_whose_lock_another_run_holds(tmp_path: Path) -> None:
    root = _root(tmp_path)
    home = tmp_path / "home"
    type_env.environment(root, home, _Uv())
    held = home / type_env.key(root)
    aged = time.time() - type_env.STALE_SECONDS - 60
    os.utime(held / type_env.READY, (aged, aged))
    (root / type_env.LOCK).write_text("moved\n")

    with (home / f"{held.name}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        type_env.environment(root, home, _Uv())

    assert _environments(home) == sorted([held.name, type_env.key(root)])


def test_a_held_environment_does_not_stop_the_prune_of_older_ones(tmp_path: Path) -> None:
    root = _root(tmp_path)
    home = tmp_path / "home"
    aged = time.time() - type_env.STALE_SECONDS - 60
    built = []
    for number in range(2):
        (root / type_env.LOCK).write_text(f"{number}\n")
        type_env.environment(root, home, _Uv())
        built.append(home / type_env.key(root))
    for number, stale in enumerate(built):
        os.utime(stale / type_env.READY, (aged + number, aged + number))
    (root / type_env.LOCK).write_text("moved\n")

    with (home / f"{built[1].name}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        type_env.environment(root, home, _Uv())

    assert _environments(home) == sorted([built[1].name, type_env.key(root)])


def test_an_environment_removed_during_the_scan_does_not_stop_the_prune(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _root(tmp_path)
    home = tmp_path / "home"
    type_env.environment(root, home, _Uv())
    old = home / type_env.key(root)
    aged = time.time() - type_env.STALE_SECONDS - 60
    os.utime(old / type_env.READY, (aged, aged))
    (root / type_env.LOCK).write_text("moved\n")
    gone = home / "gone"
    iterdir = Path.iterdir
    is_dir = Path.is_dir
    monkeypatch.setattr(Path, "iterdir", lambda self: iter([gone, *iterdir(self)]) if self == home else iterdir(self))
    monkeypatch.setattr(Path, "is_dir", lambda self: self == gone or is_dir(self))

    type_env.environment(root, home, _Uv())
    monkeypatch.undo()

    assert _environments(home) == [type_env.key(root)]


def test_a_build_keeps_an_environment_used_exactly_at_the_cutoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _root(tmp_path)
    home = tmp_path / "home"
    type_env.environment(root, home, _Uv())
    edge = home / type_env.key(root)
    now = 10 * type_env.STALE_SECONDS
    os.utime(edge / type_env.READY, (now - type_env.STALE_SECONDS, now - type_env.STALE_SECONDS))
    monkeypatch.setattr(type_env.time, "time", lambda: now)
    (root / type_env.LOCK).write_text("moved\n")

    type_env.environment(root, home, _Uv())

    assert _environments(home) == sorted([edge.name, type_env.key(root)])


def test_reuse_marks_the_environment_used(tmp_path: Path) -> None:
    root = _root(tmp_path)
    home = tmp_path / "home"
    type_env.environment(root, home, _Uv())
    ready = home / type_env.key(root) / type_env.READY
    os.utime(ready, (0, 0))

    type_env.environment(root, home, _Uv())

    assert ready.stat().st_mtime > 0


def test_an_environment_without_its_interpreter_is_rebuilt(tmp_path: Path) -> None:
    root = _root(tmp_path)
    home = tmp_path / "home"
    (home / type_env.key(root) / "bin").mkdir(parents=True)
    (home / type_env.key(root) / type_env.READY).write_text("ready\n")
    uv = _Uv()

    type_env.environment(root, home, uv)

    assert [command[1] for command, _ in uv.calls] == ["venv", "pip"]


@pytest.mark.feature("type-env-ready-fast-path")
def test_a_ready_environment_returns_while_a_grade_holds_its_shared_lock(tmp_path: Path) -> None:
    root = _root(tmp_path)
    home = tmp_path / "home"
    python = type_env.environment(root, home, _Uv())
    uv = _Uv()
    returned: list[Path] = []
    reuse = threading.Thread(target=_use, args=(returned, root, home, uv), daemon=True)

    with (home / f"{type_env.key(root)}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        reuse.start()
        reuse.join(2)
        waited = reuse.is_alive()
    reuse.join()

    assert not waited
    assert returned == [python]
    assert uv.calls == []


@pytest.mark.feature("type-env-ready-fast-path")
def test_builders_racing_for_one_environment_build_it_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _root(tmp_path)
    home = tmp_path / "home"
    flock = fcntl.flock
    both = threading.Barrier(2, timeout=30)

    def meet(lock: Any, operation: int) -> None:
        if operation == fcntl.LOCK_EX:
            both.wait()
        flock(lock, operation)

    monkeypatch.setattr(type_env.fcntl, "flock", meet)
    stubs = [_Uv(), _Uv()]
    returned: list[Path] = []
    builders = [threading.Thread(target=_use, args=(returned, root, home, uv), daemon=True) for uv in stubs]
    for builder in builders:
        builder.start()
    for builder in builders:
        builder.join(30)

    assert returned == [home / type_env.key(root) / "bin" / "python"] * 2
    assert sorted(len(uv.calls) for uv in stubs) == [0, 2]


@pytest.mark.feature("type-env-ready-fast-path")
def test_reuse_waits_while_a_build_holds_the_lock(tmp_path: Path) -> None:
    root = _root(tmp_path)
    home = tmp_path / "home"
    python = type_env.environment(root, home, _Uv())
    returned: list[Path] = []
    reuse = threading.Thread(target=_use, args=(returned, root, home, _Uv()), daemon=True)

    with (home / f"{type_env.key(root)}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        reuse.start()
        reuse.join(0.5)
        waited = reuse.is_alive()
    reuse.join()

    assert waited
    assert returned == [python]


@pytest.mark.feature("type-env-ready-fast-path")
def test_reuse_leaves_other_environments_in_place(tmp_path: Path) -> None:
    root = _root(tmp_path)
    home = tmp_path / "home"
    type_env.environment(root, home, _Uv())
    old = home / type_env.key(root)
    (root / type_env.LOCK).write_text("moved\n")
    type_env.environment(root, home, _Uv())
    aged = time.time() - type_env.STALE_SECONDS - 60
    os.utime(old / type_env.READY, (aged, aged))

    type_env.environment(root, home, _Uv())

    assert _environments(home) == sorted([old.name, type_env.key(root)])


def test_main_runs_the_grader_with_the_environment_python_under_its_shared_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _root(tmp_path)
    python = tmp_path / "home" / "env" / "bin" / "python"
    python.parent.mkdir(parents=True)
    seen: list[tuple[list[str], Path, dict[str, str] | None]] = []

    def run(command: list[str], cwd: Path, env: dict[str, str] | None) -> subprocess.CompletedProcess[bytes]:
        with (tmp_path / "home" / "env.lock").open("a") as lock:
            with pytest.raises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        seen.append((command, cwd, env))
        return subprocess.CompletedProcess(command, 3)

    monkeypatch.delenv(_WORKERS, raising=False)
    monkeypatch.setattr(type_env, "workers", lambda: 3)
    monkeypatch.setattr(type_env, "environment", lambda given: python if given == root else None)
    monkeypatch.setattr(type_env.subprocess, "run", run)

    code = type_env.main(["--grader", str(tmp_path / "gate.py"), "--root", str(root), "--base", "b", "--head", "h"])

    assert code == 3
    command = [str(python), "-I", str(tmp_path / "gate.py"), "--base", "b", "--head", "h"]
    assert seen == [(command, root, {**os.environ, _WORKERS: "3"})]


def test_direct_importers_reach_the_grader_as_its_setting_not_its_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _root(tmp_path)
    python = tmp_path / "home" / "env" / "bin" / "python"
    python.parent.mkdir(parents=True)
    seen: list[tuple[list[str], dict[str, str] | None]] = []
    monkeypatch.delenv(_WORKERS, raising=False)
    monkeypatch.setattr(type_env, "workers", lambda: 3)
    monkeypatch.setattr(type_env, "environment", lambda given: python)
    monkeypatch.setattr(
        type_env.subprocess,
        "run",
        lambda command, cwd, env: seen.append((command, env)) or subprocess.CompletedProcess(command, 0),
    )

    assert type_env.main(["--grader", "g.py", "--root", str(root), "--direct-importers", "--base", "b"]) == 0

    [(command, env)] = seen
    assert command[3:] == ["--base", "b"]
    assert env == {**os.environ, type_env.DIRECT_IMPORTERS: "1", _WORKERS: "3"}


def _grader_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str]) -> dict[str, str]:
    root = _root(tmp_path)
    python = tmp_path / "home" / "env" / "bin" / "python"
    python.parent.mkdir(parents=True)
    seen: list[dict[str, str] | None] = []
    monkeypatch.setattr(type_env, "environment", lambda given: python)
    monkeypatch.setattr(
        type_env.subprocess,
        "run",
        lambda command, cwd, env: seen.append(env) or subprocess.CompletedProcess(command, 0),
    )

    assert type_env.main(["--grader", "g.py", "--root", str(root), *flags]) == 0

    [env] = seen
    return dict(os.environ) if env is None else env


@pytest.mark.feature("type-env-worker-floor")
@pytest.mark.parametrize("flags", [[], ["--direct-importers"]])
def test_a_worker_count_the_caller_set_reaches_the_grader_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str]
) -> None:
    monkeypatch.setenv(_WORKERS, "2")

    assert _grader_env(tmp_path, monkeypatch, flags)[_WORKERS] == "2"


@pytest.mark.feature("type-env-worker-floor")
@pytest.mark.parametrize("flags", [[], ["--direct-importers"]])
def test_the_runner_hands_the_grader_its_workers_count_when_the_caller_names_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str]
) -> None:
    monkeypatch.delenv(_WORKERS, raising=False)
    monkeypatch.setattr(type_env, "workers", lambda: 3)

    assert _grader_env(tmp_path, monkeypatch, flags)[_WORKERS] == "3"


@pytest.mark.feature("type-env-worker-floor")
def test_a_caller_worker_count_reaches_the_grader_without_sizing_the_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse() -> int:
        raise AssertionError("workers sized although the caller named a count")

    monkeypatch.setenv(_WORKERS, "1")
    monkeypatch.setattr(type_env, "workers", refuse)

    assert _grader_env(tmp_path, monkeypatch, ["--direct-importers"])[_WORKERS] == "1"


def _sized(monkeypatch: pytest.MonkeyPatch, gate: int, cpus: int, quota: float | None) -> int:
    monkeypatch.setattr(type_env, "worker_count", lambda: gate)
    monkeypatch.setattr(type_env.os, "sched_getaffinity", lambda pid: set(range(cpus)) if pid == 0 else set())
    monkeypatch.setattr(type_env.ci_cpu_quota, "quota_cpus", lambda: quota)
    return type_env.workers()


@pytest.mark.feature("type-env-worker-floor")
@pytest.mark.parametrize(
    ("gate", "cpus", "quota", "expected"),
    [(1, 16, None, 2), (3, 16, None, 3), (4, 16, None, 4), (1, 1, None, 1), (4, 16, 3.0, 3), (1, 16, 1.5, 1)],
)
def test_workers_raise_the_gate_count_to_two_within_the_cpus_the_process_may_use(
    monkeypatch: pytest.MonkeyPatch, gate: int, cpus: int, quota: float | None, expected: int
) -> None:
    assert _sized(monkeypatch, gate, cpus, quota) == expected


def _no_affinity(pid: int) -> set[int]:
    raise OSError(pid)


@pytest.mark.feature("type-env-worker-floor")
@pytest.mark.parametrize("missing", [True, False])
@pytest.mark.parametrize(("count", "expected"), [(8, 2), (1, 1), (None, 1)])
def test_workers_count_every_host_cpu_when_affinity_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, missing: bool, count: int | None, expected: int
) -> None:
    if missing:
        monkeypatch.delattr(type_env.os, "sched_getaffinity", raising=False)
    else:
        monkeypatch.setattr(type_env.os, "sched_getaffinity", _no_affinity)
    monkeypatch.setattr(type_env.os, "cpu_count", lambda: count)
    monkeypatch.setattr(type_env, "worker_count", lambda: 1)
    monkeypatch.setattr(type_env.ci_cpu_quota, "quota_cpus", lambda: None)

    assert type_env.workers() == expected


def test_main_defaults_to_the_current_repository_and_its_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _root(tmp_path.resolve())
    python = tmp_path / "home" / "env" / "bin" / "python"
    python.parent.mkdir(parents=True)
    seen: list[list[str]] = []
    monkeypatch.chdir(root)
    monkeypatch.setattr(type_env, "environment", lambda given: python if given == root else None)
    monkeypatch.setattr(
        type_env.subprocess,
        "run",
        lambda command, cwd, env: seen.append(command) or subprocess.CompletedProcess(command, 0),
    )

    assert type_env.main(["--write"]) == 0

    assert seen == [[str(python), "-I", str(root / "scripts" / "type_gate.py"), "--write"]]


def test_main_fails_when_the_environment_cannot_be_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(root: Path) -> Path:
        raise subprocess.CalledProcessError(2, ["uv"])

    monkeypatch.setattr(type_env, "environment", refuse)

    assert type_env.main(["--root", str(tmp_path)]) == 1
    assert "The CI type environment could not run the type gate" in capsys.readouterr().out
