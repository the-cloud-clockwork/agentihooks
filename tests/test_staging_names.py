"""Every file saved through a staging copy is staged under a name of its own, and a failed save leaves no copy."""

import contextlib
import json
import os
import stat
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from typing import Any

import pytest

from hooks import config, state_file
from hooks.classifier import answer_cache
from hooks.context import (
    conditions,
    context_recycle,
    context_usage,
    operator_mode,
    operator_words,
    project_cache,
    quota_usage,
    scheduled_prompts,
    swarm_refocus,
)
from scripts.ci_mutation import killers
from scripts.feature_checks import staging_files
from scripts.gates import modes, verdicts
from scripts.profiles import homes
from scripts.quick import paths, registry
from scripts.swarm import fresh_proof, safety_nudge, trace_plan
from scripts.swarm_ledger import ledger_ca, ledger_files, ledger_hook, ledger_server, warm_writer
from scripts.swarm_v2 import resource_profiles
from scripts.targets import _common

pytestmark = pytest.mark.unit

TEXTS = ("short", "long " * 5_000)
Save = Callable[[str], object]
Writer = Callable[[Path, pytest.MonkeyPatch], Save]


def _verdict(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    return lambda text: verdicts.Verdicts("s", "g", folder).write("t", "pass", text)


def _gates(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    return lambda text: modes._keep(folder / "gates.json", {"build": text})


def _rollout(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    def save(text: str) -> None:
        source = folder.parent / f"rollout-{len(text)}.jsonl"
        source.write_text(text)
        homes._adopt(source, folder / "rollout.jsonl")

    return save


def _quick_index(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    monkeypatch.setattr(paths, "index_path", lambda environ: folder / paths.INDEX)
    return lambda text: paths._write_index({}, {"quick": text})


def _quick_seats(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    return lambda text: registry.save(folder, registry.Swarm("quick", text, ()))


def _nudges(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    entries: Any = safety_nudge
    return lambda text: entries.save(folder / "nudges.json", {"master": {"pane": text}})


def _plan(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    return lambda text: trace_plan.save(folder, {"reason": text})


def _authority(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    monkeypatch.setattr(ledger_ca, "certificate", bool)
    return lambda text: ledger_ca.place(folder, text, {})


def _bound_session(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    monkeypatch.setattr(ledger_hook, "SESSIONS", folder)
    return lambda text: ledger_hook.write_session(folder / "s1.json", {"name": text})


def _carry(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    monkeypatch.setattr(ledger_server.core, "LEDGER_DIR", folder)
    monkeypatch.setattr(ledger_server.stored, "carry", lambda since: since)
    return lambda text: ledger_server.write_carry({"slug": text})


def _ledger_file(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    return lambda text: ledger_files.atomic_write(folder / "ledger.json", text)


def _resources(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    return lambda text: resource_profiles._install(folder / "profiles.json", {"by": text})


def _installed(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    return lambda text: _common._atomic_write(folder / "config.toml", text)


def _split(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    return lambda text: killers.KillMemory(folder).keep_splits({"f": {"head": [text], "slices": []}})


def _killer(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    def save(text: str) -> None:
        memory = killers.KillMemory(folder)
        memory.mutant = "scripts.a.x_f__mutmut_1"
        report: Any = type("Report", (), {"failed": True, "nodeid": text})
        memory.pytest_runtest_logreport(report)

    return save


def _cost(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    monkeypatch.setattr(killers.KillMemory, "_cost_path", lambda *_: folder / "f.cost")

    def save(text: str) -> None:
        memory = killers.KillMemory(folder)
        memory.mutant, memory.rank = "scripts.a.x_f__mutmut_1", {text: 0}
        memory.wrap(lambda runner, params, **kwargs: 0)(None, [])

    return save


def _answers(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    monkeypatch.setattr(answer_cache, "cache_path", lambda: folder / "answers.json")
    return lambda text: answer_cache.store({text: True})


def _condition_ends(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    return lambda text: conditions._write_json(folder / "ends.json", {text: 1})


def _condition(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    monkeypatch.setattr(conditions, "hive_configured", lambda: False)
    monkeypatch.setattr(conditions, "target_dir", lambda *_: ("bundle", folder))
    return lambda text: conditions.create_condition(
        step="pre", matcher="Bash", name="probe", script=f"echo {text}", replace=True
    )


def _pin(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    monkeypatch.setattr(context_recycle, "AGENTIHOOKS_HOME", folder)
    return lambda text: context_recycle._write_pin("s1", text, 1)


def _mode(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", folder)
    return lambda text: operator_mode._save("s1", {"on": text})


def _words(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    monkeypatch.setattr(operator_words, "_path", lambda name: folder / f"{name}.json")
    return lambda text: operator_words._save("s1", {"words": text})


def _project(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    return lambda text: project_cache._write(folder / "project.json", {"text": text})


def _scheduled(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", folder)
    return lambda text: scheduled_prompts._store("s1", text)


def _usage(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    monkeypatch.setattr(context_usage, "AGENTIHOOKS_HOME", folder)
    window = {"context_window_size": 10, "used_percentage": 5}
    return lambda text: context_usage.record_context_usage("s1", window, float(len(text)))


def _quota(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    monkeypatch.setattr(quota_usage, "AGENTIHOOKS_HOME", folder)
    return lambda text: quota_usage.record_rate_limits("s1", {"seven_day": {"used_percentage": len(text)}}, {})


def _state(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    monkeypatch.setattr(state_file, "_folder", lambda kind: folder)
    return lambda text: state_file.update("kind", "s1", 60.0, lambda state: state.update(text=text))


def _refocus(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Save:
    monkeypatch.setattr(swarm_refocus, "STATE_DIR", folder)

    def save(text: str) -> None:
        with swarm_refocus._session_state("s1") as state:
            state["text"] = text

    return save


SAVED_AT_ONCE: list[Writer] = [
    _verdict,
    _gates,
    _rollout,
    _quick_index,
    _quick_seats,
    _nudges,
    _plan,
    _authority,
    _bound_session,
    _carry,
    _ledger_file,
    _resources,
    _installed,
    _split,
    _killer,
    _cost,
    _answers,
    _condition_ends,
    _condition,
    _pin,
    _mode,
    _words,
    _project,
    _scheduled,
]
SAVED_IN_TURN: list[Writer] = [_state, _refocus]
SAVED_AS_NUMBERS: list[Writer] = [_usage, _quota]


def _together(
    monkeypatch: pytest.MonkeyPatch, folder: Path, read: Callable[[Path], object], saves: list[Callable[[], object]]
) -> list[object]:
    """What each of the saves moved into the folder, once every one of them had staged its own."""
    real, staged = os.replace, Barrier(len(saves), timeout=10)
    moved: list[object] = []

    def replace(source: str | Path, destination: str | Path) -> None:
        if Path(destination).is_relative_to(folder):
            staged.wait()
            moved.append(read(Path(source)))
            staged.wait()
        real(source, destination)

    monkeypatch.setattr(os, "replace", replace)
    with ThreadPoolExecutor(len(saves)) as threads:
        for saving in [threads.submit(save) for save in saves]:
            saving.result()
    return moved


def _held(path: Path) -> list[str]:
    body = path.read_text()
    return [text for text in TEXTS if text in body]


def _left(folder: Path) -> list[Path]:
    """The files of a folder that are no lock."""
    return [path for path in folder.rglob("*") if (path.is_symlink() or path.is_file()) and "lock" not in path.name]


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    found = tmp_path / "saved"
    found.mkdir()
    return found


@pytest.mark.feature("staging-files-own-name")
@pytest.mark.parametrize("writer", SAVED_AT_ONCE)
def test_two_threads_that_save_one_file_at_once_each_move_their_own_text(
    monkeypatch: pytest.MonkeyPatch, folder: Path, writer: Writer
) -> None:
    save = writer(folder, monkeypatch)
    moved = _together(monkeypatch, folder, _held, [lambda text=text: save(text) for text in TEXTS])
    assert sorted(moved, key=str, reverse=True) == [[text] for text in TEXTS]
    assert [_held(path) in moved for path in _left(folder)] == [True]


@pytest.mark.feature("staging-files-own-name")
@pytest.mark.parametrize("writer", SAVED_AS_NUMBERS)
def test_two_status_lines_that_save_one_reading_at_once_each_move_their_own(
    monkeypatch: pytest.MonkeyPatch, folder: Path, writer: Writer
) -> None:
    save = writer(folder, monkeypatch)
    moved = _together(monkeypatch, folder, Path.read_text, [lambda text=text: save(text) for text in TEXTS])
    assert len({str(json.loads(str(body))) for body in moved}) == 2
    left = _left(folder)
    assert [path.read_text() in moved for path in left] == [True]
    assert stat.S_IMODE(left[0].stat().st_mode) == 0o600


@pytest.mark.feature("staging-files-own-name")
@pytest.mark.parametrize("writer", [*SAVED_AT_ONCE, *SAVED_IN_TURN, *SAVED_AS_NUMBERS])
def test_a_save_that_cannot_move_its_file_leaves_no_staging_copy(
    monkeypatch: pytest.MonkeyPatch, folder: Path, writer: Writer
) -> None:
    refused: list[str | Path] = []

    def replace(source: str | Path, destination: str | Path) -> None:
        refused.append(destination)
        raise OSError(f"no move onto {destination}")

    save = writer(folder, monkeypatch)
    monkeypatch.setattr(os, "replace", replace)
    with contextlib.suppress(OSError):
        save("short")
    assert len(refused) == 1
    assert _left(folder) == []


@pytest.mark.feature("staging-files-own-name")
def test_two_threads_that_promote_a_profile_home_each_move_their_own_link(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(homes, "collect", lambda *_: None)
    pointer = homes._homes(tmp_path, "engineer") / homes.CURRENT
    pointer.parent.mkdir(parents=True)
    promotions: list[Callable[[], object]] = [
        lambda name=name: homes.promote(tmp_path, "engineer", Path(name)) for name in ("one", "two")
    ]
    moved = _together(monkeypatch, tmp_path, os.readlink, promotions)
    assert sorted(map(str, moved)) == ["one", "two"]
    assert list(pointer.parent.iterdir()) == [pointer]


@pytest.mark.feature("staging-files-own-name")
def test_a_promotion_that_cannot_move_its_link_leaves_none(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def replace(source: str | Path, destination: str | Path) -> None:
        raise OSError(f"no move onto {destination}")

    folder = homes._homes(tmp_path, "engineer")
    folder.mkdir(parents=True)
    monkeypatch.setattr(os, "replace", replace)
    with pytest.raises(OSError, match="no move onto"):
        homes.promote(tmp_path, "engineer", Path("one"))
    assert list(folder.iterdir()) == []


@pytest.mark.feature("staging-files-own-name")
def test_two_threads_that_bind_the_writer_socket_each_move_their_own(monkeypatch: pytest.MonkeyPatch) -> None:
    servers: list[warm_writer.WriterServer | None] = []
    monkeypatch.setattr(os, "umask", lambda mask: 0)
    with TemporaryDirectory() as home:
        where = Path(home) / "writer.sock"
        binds: list[Callable[[], object]] = [lambda: servers.append(warm_writer.bound(where, taking=True))] * 2
        moved = _together(monkeypatch, where.parent, lambda path: path.stat().st_ino, binds)
        bound = [server for server in servers if server is not None]
        for server in bound:
            server.server_close()
        assert sorted(server.inode for server in bound) == sorted(map(int, map(str, moved)))
        assert len(set(moved)) == 2
        assert list(where.parent.iterdir()) == [where]


@pytest.mark.feature("staging-files-own-name")
def test_a_writer_socket_that_cannot_be_moved_is_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    def replace(source: str | Path, destination: str | Path) -> None:
        raise OSError(f"no move onto {destination}")

    monkeypatch.setattr(os, "replace", replace)
    with TemporaryDirectory() as home:
        with pytest.raises(OSError, match="no move onto"):
            warm_writer.bound(Path(home) / "writer.sock", taking=True)
        assert list(Path(home).iterdir()) == []


@pytest.mark.feature("staging-files-own-name")
def test_a_writer_socket_that_cannot_listen_is_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(server: warm_writer.WriterServer) -> None:
        raise OSError(f"no listening on {server.server_address}")

    monkeypatch.setattr(warm_writer.WriterServer, "server_activate", refuse)
    with TemporaryDirectory() as home:
        with pytest.raises(OSError, match="no listening on"):
            warm_writer.bound(Path(home) / "writer.sock", taking=True)
        assert list(Path(home).iterdir()) == []


@pytest.mark.feature("staging-files-own-name")
@pytest.mark.parametrize("writer", [_authority, _installed])
def test_files_other_programs_read_keep_their_open_mode(
    monkeypatch: pytest.MonkeyPatch, folder: Path, writer: Writer
) -> None:
    previous = os.umask(0o022)
    try:
        writer(folder, monkeypatch)("short")
    finally:
        os.umask(previous)
    assert [stat.S_IMODE(path.stat().st_mode) for path in _left(folder)] == [0o644]


def _shared(path: Path, data: bytes, mode: int) -> None:
    staged = path.with_name(f"{path.name}.{os.getpid()}")
    staged.write_bytes(data)
    os.replace(staged, path)


def _left_behind(path: Path, data: bytes, mode: int) -> None:
    path.with_name(f"{path.name}.{len(data)}").write_bytes(data)
    staged = path.with_name(f"{path.name}.{len(data)}.moved")
    staged.write_bytes(data)
    os.replace(staged, path)


@pytest.mark.feature("staging-files-own-name")
@pytest.mark.parametrize("broken", [_shared, _left_behind])
@pytest.mark.parametrize("module", [verdicts, trace_plan])
def test_the_registered_check_fails_once_a_staging_file_is_shared_or_left(
    monkeypatch: pytest.MonkeyPatch, module: Any, broken: Callable[[Path, bytes, int], None]
) -> None:
    check = fresh_proof.CHECKS["staging-files-own-name"]
    assert check is staging_files.own_name
    assert check() is True
    monkeypatch.setattr(module, "atomic_write", broken)
    assert check() is False
