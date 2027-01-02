from __future__ import annotations

import json
import os
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from hooks.lifecycle import owned
from hooks.lifecycle.liveness import Snapshot
from hooks.proc import processes
from scripts import owned_launches
from scripts.profiles import homes
from tests.lifecycle.test_owned import process

DAY = 86400
KIND = "install-folder"


class World:
    def __init__(self, tmp: Path) -> None:
        self.proc, self.home, self.root = tmp / "proc", tmp / "state", tmp / "state" / "profiles"
        boot = self.proc / "sys/kernel/random/boot_id"
        boot.parent.mkdir(parents=True)
        boot.write_text("boot-one")
        self.made = time.time()
        self.cwds: tuple[str, ...] = ()

    def folder(self, name: str = "engineer") -> Path:
        made = homes.fresh(self.root, name, {})
        (made / "claude").mkdir()
        old = self.made - DAY
        os.utime(made, (old, old))
        return made

    def sweep(self, after: float, act: bool = True) -> dict[str, Any]:
        snap = Snapshot("boot-one", 1000 + after, self.made + after, processes(self.proc), self.cwds)
        return owned.sweep_owned(snap, self.home, act=act, proc=self.proc)

    def row(self, after: float, act: bool = True) -> tuple[str, str]:
        [found] = self.sweep(after, act)["records"]
        return found["action"], found["reason"]

    def uses(self, folder: Path, start: int = 10**9) -> None:
        process(self.proc, 101, start, "worker")
        (self.proc / "101/environ").write_text(f"CLAUDE_CONFIG_DIR={folder / 'claude'}\0")


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(tmp_path / "state"))
    return World(tmp_path)


def switch_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(owned.POLICIES, KIND, replace(owned.POLICIES[KIND], ends=True))


@pytest.mark.feature("owned-install-folders")
def test_a_new_home_is_recorded_by_its_device_and_inode(world: World) -> None:
    folder = world.folder()
    assert owned.read_records(world.home) == []
    [record] = owned.read_records(homes.records(world.root))
    info = folder.stat()
    assert (record["kind"], record["scope"]) == (KIND, str(folder))
    identity = record["identity"]
    assert (identity["path"], identity["device"], identity["inode"]) == (str(folder), info.st_dev, info.st_ino)


@pytest.mark.feature("owned-install-folders")
def test_a_home_is_made_though_its_record_cannot_be_written(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refused(*_: object) -> None:
        raise OSError("read only")

    monkeypatch.setattr(owned_launches, "atomic", refused)
    assert world.folder().is_dir()
    assert capsys.readouterr().err == f"{KIND} made without an ownership record: read only\n"


@pytest.mark.feature("owned-install-folders")
def test_an_unused_home_waits_a_day_and_stays_while_its_kind_is_off(world: World) -> None:
    folder = world.folder()
    assert world.row(0) == ("keep", "unused, confirmation grace remains")
    assert world.row(DAY - 10) == ("keep", "unused, confirmation grace remains")
    assert world.row(DAY + 10) == ("would remove", "unused for the whole grace")
    assert folder.is_dir()


@pytest.mark.feature("owned-install-folders")
def test_a_switched_on_kind_removes_the_home_logs_why_and_keeps_its_conversations(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    switch_on(monkeypatch)
    folder = world.folder()
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "talk.jsonl").write_text("kept")
    (folder / "claude" / "projects").symlink_to(shared)
    rollout = folder / "codex" / "sessions" / "rollout-1-a.jsonl"
    rollout.parent.mkdir(parents=True)
    rollout.write_text("codex talk")
    os.utime(folder, (world.made - DAY, world.made - DAY))
    world.row(0)
    assert world.row(DAY + 10, act=False)[0] == "would remove"
    assert folder.is_dir()
    assert world.row(DAY + 20) == ("remove", "unused for the whole grace")
    assert not folder.exists()
    assert (shared / "talk.jsonl").read_text() == "kept"
    assert (homes.rollouts(world.root, "engineer") / "sessions" / rollout.name).read_text() == "codex talk"
    lines = [json.loads(line) for line in (world.home / "gc-owned.jsonl").read_text().splitlines()]
    assert lines[-2]["records"][0]["action"] == "remove"
    assert (lines[-1]["action"], lines[-1]["reason"]) == ("removed", "unused for the whole grace")
    assert world.row(DAY + 30) == ("keep", "folder gone")
    assert owned.read_records(homes.records(world.root)) == []


@pytest.mark.feature("owned-install-folders")
def test_a_home_recorded_in_the_machine_registry_is_still_judged_and_retired_there(world: World) -> None:
    folder = world.folder()
    [record] = owned.read_records(homes.records(world.root))
    owned_launches.record_path(homes.records(world.root), record["id"]).unlink()
    owned_launches.atomic(owned_launches.record_path(world.home, record["id"]), record)
    assert world.row(0) == ("keep", "unused, confirmation grace remains")
    assert world.row(DAY + 10)[0] == "would remove"
    folder.rename(world.home / "moved")
    assert world.row(DAY + 20) == ("keep", "folder gone")
    assert owned.read_records(world.home) == owned.read_records(homes.records(world.root)) == []


@pytest.mark.feature("owned-install-folders")
@pytest.mark.parametrize(
    ("use", "why"),
    [
        ("newest", "the newest home of its profile"),
        ("environment", "in use or just made"),
        ("folder", "a process works in it"),
        ("open file", "a process works in it"),
        ("argument", "a process works in it"),
        ("just made", "in use or just made"),
        ("replaced", "resource identity changed"),
        ("unreadable", "a process that may use it cannot be read"),
    ],
)
def test_a_home_somebody_may_use_is_kept(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, use: str, why: str
) -> None:
    switch_on(monkeypatch)
    folder = world.folder()
    if use == "newest":
        (folder.parent / homes.CURRENT).symlink_to(folder.name)
    if use == "environment":
        world.uses(folder)
    if use == "folder":
        world.cwds = (str(folder / "claude"),)
    if use == "open file":
        process(world.proc, 101, 1001)
        (world.proc / "101/fd/3").symlink_to(folder / "claude" / "settings.json")
    if use == "argument":
        process(world.proc, 101, 1001, f"{folder}/claude/hook")
    if use == "just made":
        os.utime(folder, (world.made + DAY, world.made + DAY))
        monkeypatch.setattr(homes.time, "time", lambda: world.made + DAY + 10)
    if use == "replaced":
        folder.rename(tmp_path / "moved")
        folder.mkdir()
    if use == "unreadable":
        world.uses(folder)
        original = Path.read_bytes

        def read(path: Path) -> bytes:
            if path.name == "environ":
                raise PermissionError("environ")
            return original(path)

        monkeypatch.setattr(Path, "read_bytes", read)
    world.sweep(0)
    assert world.row(2 * DAY) == ("keep", why)
    assert folder.is_dir()


@pytest.mark.feature("owned-install-folders")
def test_an_older_process_that_cannot_be_read_does_not_hold_a_home(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.folder()
    process(world.proc, 101, 1)

    def read(path: Path) -> bytes:
        raise PermissionError(str(path))

    monkeypatch.setattr(Path, "read_bytes", read)
    world.sweep(0)
    assert world.row(DAY + 10)[0] == "would remove"


@pytest.mark.feature("owned-install-folders")
def test_a_home_used_again_starts_its_day_over(world: World) -> None:
    folder = world.folder()
    world.row(0)
    world.uses(folder)
    assert world.row(DAY)[0] == "keep"
    (world.proc / "101").rename(world.proc / "ended")
    assert world.row(DAY + 10) == ("keep", "unused, confirmation grace remains")
    assert world.row(2 * DAY + 20)[0] == "would remove"


@pytest.mark.feature("owned-install-folders")
def test_a_look_that_cannot_read_a_process_keeps_the_home_and_does_not_start_its_day_over(world: World) -> None:
    world.folder()
    world.row(0)
    process(world.proc, 101, 10**9)
    (world.proc / "101/environ").mkdir()
    assert world.row(DAY - 10) == ("keep", "a process that may use it cannot be read")
    assert world.row(DAY + 10) == ("keep", "a process that may use it cannot be read")
    (world.proc / "101").rename(world.proc / "ended")
    assert world.row(DAY + 20) == ("would remove", "unused for the whole grace")


@pytest.mark.feature("owned-install-folders")
def test_a_launch_between_the_plan_and_the_removal_keeps_the_home(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch_on(monkeypatch)
    folder = world.folder()
    world.row(0)
    audit = owned.audit

    def launched(home: Path, report: dict[str, Any]) -> None:
        audit(home, report)
        world.uses(folder)

    monkeypatch.setattr(owned, "audit", launched)
    world.sweep(DAY + 10)
    assert folder.is_dir()
    last = json.loads((world.home / "gc-owned.jsonl").read_text().splitlines()[-1])
    assert (last["action"], last["reason"]) == ("kept after refusal", "in use or just made")


@pytest.mark.feature("owned-install-folders")
def test_a_home_without_a_record_is_reported_and_never_removed(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    switch_on(monkeypatch)
    older = world.root / homes.HOMES / "native-default-claude" / "44136fa355b3-older"
    older.mkdir(parents=True)
    recorded = world.folder()
    assert world.sweep(0)["unrecorded_folders"] == [str(older)]
    world.sweep(2 * DAY)
    assert older.is_dir() and not recorded.exists()
