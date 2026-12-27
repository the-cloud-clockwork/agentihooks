import hashlib
import json
import multiprocessing
import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.profiles import homes, render
from tests.test_profile_render import world  # noqa: F401


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "GRACE_SECONDS", 0)
    monkeypatch.setattr(homes, "live_homes", lambda: [])
    return tmp_path / "profiles"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_live_homes_reads_each_process_profile_home(tmp_path):
    _write(tmp_path / "self" / "environ", "CLAUDE_CONFIG_DIR=/p/self\0")
    (tmp_path / "14").mkdir()
    (tmp_path / "13").mkdir()
    (tmp_path / "13" / "environ").write_bytes(b"\xff=1\0B=2\0CLAUDE_CONFIG_DIR=\0")
    _write(tmp_path / "11" / "environ", "A=1\0CLAUDE_CONFIG_DIR=/p/a=b\0")
    (tmp_path / "12").mkdir()
    (tmp_path / "12" / "environ").write_bytes(b"CODEX_HOME=/p/\xff\0B=2\0")
    order = [tmp_path / name for name in ("self", "14", "13", "11", "12")]

    found = homes.live_homes(SimpleNamespace(iterdir=lambda: iter(order)))

    assert found == [Path("/p/a=b"), Path("/p/�")]


def test_live_homes_resolves_each_path(tmp_path):
    target = tmp_path / "real"
    target.mkdir()
    (tmp_path / "link").symlink_to(target)
    _write(tmp_path / "proc" / "21" / "environ", f"CLAUDE_CONFIG_DIR={tmp_path / 'link'}\0")

    assert homes.live_homes(tmp_path / "proc") == [target]


@pytest.mark.feature("claude-ai-slot-links-home")
def test_the_home_a_slot_folder_links_to_counts_as_live(tmp_path: Path) -> None:
    slot, render, plain = (tmp_path / name for name in ("slot", "render", "plain"))
    for home in (slot, render, plain):
        home.mkdir()
    (slot / homes.binding.FILE).write_text(json.dumps({"home": str(slot), "source": str(render)}))
    (plain / homes.binding.FILE).write_text(json.dumps({"home": str(plain)}))
    _write(tmp_path / "proc" / "21" / "environ", f"CLAUDE_CONFIG_DIR={slot}\0")
    _write(tmp_path / "proc" / "22" / "environ", f"CLAUDE_CONFIG_DIR={plain}\0")

    assert sorted(homes.live_homes(tmp_path / "proc")) == sorted([slot, render, plain])


def test_current_follows_the_pointer_then_a_real_legacy_folder(root):
    assert homes.current(root, "eng") is None
    legacy = root / "eng"
    legacy.mkdir(parents=True)
    assert homes.current(root, "eng") == legacy

    home = homes.fresh(root, "eng", {"a": 1})
    homes.promote(root, "eng", home)

    assert homes.current(root, "eng") == home.resolve()


def test_a_named_link_without_a_pointer_is_no_home(root):
    root.mkdir()
    (root / "eng").symlink_to(root)

    assert homes.current(root, "eng") is None


def test_owner_names_the_profile_of_a_home(root, tmp_path):
    home = homes.fresh(root, "eng", {})
    (home / "claude").mkdir()
    (root / "qa" / "claude").mkdir(parents=True)

    assert homes.owner(root, home / "claude") == "eng"
    assert homes.owner(root, root / "qa" / "claude") == "qa"
    assert homes.owner(root, home) is None
    assert homes.owner(root, root / "qa") is None
    assert homes.owner(root, tmp_path) is None


def test_fresh_homes_are_named_by_the_stamp_and_never_reused(root):
    stamp = {"b": 2, "a": 1}
    digest = hashlib.sha256(json.dumps(stamp, sort_keys=True).encode()).hexdigest()[:12]

    first, second = homes.fresh(root, "eng", stamp), homes.fresh(root, "eng", dict(reversed(stamp.items())))

    assert first.parent == second.parent == root / homes.HOMES / "eng"
    assert first.name.startswith(f"{digest}-") and second.name.startswith(f"{digest}-")
    assert first != second and first.is_dir() and second.is_dir()


def test_promote_points_the_profile_at_the_new_home(root):
    home = homes.fresh(root, "eng", {})

    homes.promote(root, "eng", home)

    pointer = root / homes.HOMES / "eng" / homes.CURRENT
    assert os.readlink(pointer) == home.name
    assert os.readlink(root / "eng") == str(Path(homes.HOMES) / "eng" / homes.CURRENT)
    assert (root / "eng").resolve() == home.resolve()
    assert sorted(p.name for p in pointer.parent.iterdir()) == sorted([home.name, homes.CURRENT])


def test_collect_keeps_the_current_and_live_homes_and_removes_the_rest(root, monkeypatch):
    live, old, kept = (homes.fresh(root, "eng", {"n": n}) for n in range(3))
    monkeypatch.setattr(homes, "live_homes", lambda: [(live / "claude").resolve()])

    homes.promote(root, "eng", kept)

    assert live.is_dir() and kept.is_dir() and not old.exists()


def test_collect_waits_out_the_launch_grace(root, monkeypatch):
    monkeypatch.setattr(homes, "GRACE_SECONDS", 600)
    legacy = _write(root / "eng" / "claude" / "settings.json", "{}").parent.parent
    os.utime(legacy, (1, 1))
    recent = homes.fresh(root, "eng", {})
    expired = homes.fresh(root, "eng", {})
    now = expired.stat().st_mtime + 600
    os.utime(recent, (now, now))
    monkeypatch.setattr(homes.time, "time", lambda: now)

    homes.promote(root, "eng", homes.fresh(root, "eng", {}))

    assert recent.is_dir() and not expired.exists() and legacy.is_symlink()


def test_a_legacy_folder_goes_once_unused_and_the_name_links_to_the_current_home(root, monkeypatch):
    legacy = _write(root / "eng" / "claude" / "settings.json", "{}").parent.parent
    live = [(legacy / "claude").resolve()]
    monkeypatch.setattr(homes, "live_homes", lambda: live)
    first = homes.fresh(root, "eng", {})
    homes.promote(root, "eng", first)

    assert legacy.is_dir() and not legacy.is_symlink()

    live.clear()
    second = homes.fresh(root, "eng", {})
    homes.promote(root, "eng", second)

    assert (root / "eng").is_symlink() and (root / "eng").resolve() == second.resolve()
    assert not first.exists()


@pytest.mark.feature("profile-home-retire-unshipped")
def test_retire_removes_every_home_and_the_name_and_keeps_codex_rollouts(root: Path) -> None:
    current = homes.fresh(root, "smith", {"n": 1})
    homes.promote(root, "smith", current)
    _write(current / "codex" / "sessions" / "rollout-1-abc.jsonl", "{}")
    stale = homes.fresh(root, "smith", {"n": 2})

    assert homes.retire(root, "smith")

    assert not (root / "smith").exists() and not (root / "smith").is_symlink()
    assert not (root / homes.HOMES / "smith").exists() and not stale.exists()
    assert (homes.rollouts(root, "smith") / "sessions" / "rollout-1-abc.jsonl").is_file()


@pytest.mark.feature("profile-home-retire-unshipped")
def test_retire_removes_a_legacy_folder(root: Path) -> None:
    legacy = _write(root / "smith" / "claude" / "settings.json", "{}").parent.parent

    assert homes.retire(root, "smith")

    assert not legacy.exists()


@pytest.mark.feature("profile-home-retire-unshipped")
@pytest.mark.parametrize("held", ["live", "grace"])
def test_retire_spares_a_home_in_use_or_inside_the_launch_grace(
    root: Path, monkeypatch: pytest.MonkeyPatch, held: str
) -> None:
    home = homes.fresh(root, "smith", {})
    homes.promote(root, "smith", home)
    if held == "live":
        monkeypatch.setattr(homes, "live_homes", lambda: [(home / "claude").resolve()])
    else:
        monkeypatch.setattr(homes, "GRACE_SECONDS", 600)

    assert not homes.retire(root, "smith")

    assert (root / "smith").resolve() == home.resolve()


@pytest.mark.feature("profile-home-retire-unshipped")
def test_retire_reports_nothing_retired_when_no_home_exists(root: Path) -> None:
    root.mkdir(parents=True)

    assert not homes.retire(root, "smith")


@pytest.mark.feature("profile-home-retire-unshipped")
def test_retire_removes_a_home_once_the_launch_grace_has_passed(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(homes, "GRACE_SECONDS", 600)
    home = homes.fresh(root, "smith", {})
    homes.promote(root, "smith", home)
    now = home.stat().st_mtime + 600
    monkeypatch.setattr(homes.time, "time", lambda: now)

    assert homes.retire(root, "smith")

    assert not home.exists()


@pytest.mark.feature("profile-homes-side-by-side")
def test_collect_passes_over_a_home_that_vanished_after_the_listing(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone, live, old, kept = (homes.fresh(root, "eng", {"n": n}) for n in range(4))

    def another_render_removes_one() -> list[Path]:
        gone.rmdir()
        return [(live / "claude").resolve()]

    monkeypatch.setattr(homes, "live_homes", another_render_removes_one)

    homes.promote(root, "eng", kept)

    assert live.is_dir() and kept.is_dir() and not old.exists() and not gone.exists()


@pytest.mark.feature("profile-homes-side-by-side")
@pytest.mark.parametrize("held", [True, False])
def test_retire_passes_over_a_home_that_vanished_after_the_listing(
    root: Path, monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    gone, other = homes.fresh(root, "smith", {"n": 1}), homes.fresh(root, "smith", {"n": 2})

    def another_init_removes_one() -> list[Path]:
        gone.rmdir()
        return [(other / "claude").resolve()] if held else []

    monkeypatch.setattr(homes, "live_homes", another_init_removes_one)

    assert homes.retire(root, "smith") is not held

    assert other.is_dir() is held


@pytest.mark.feature("profile-homes-side-by-side")
@pytest.mark.parametrize("cleanup", ["collect", "retire"])
@pytest.mark.parametrize("moment", ["before", "during"])
def test_a_delete_another_render_shares_still_ends_with_the_home_gone(
    root: Path, monkeypatch: pytest.MonkeyPatch, moment: str, cleanup: str
) -> None:
    old = homes.fresh(root, "eng", {"n": 1})
    for name in ("a", "b"):
        _write(old / "claude" / name, "{}")
    rmtree, unlink = shutil.rmtree, os.unlink

    def removed_first(path: Path, **options: Any) -> None:
        rmtree(path)
        rmtree(path, **options)

    def unlinked_first(path: str, *, dir_fd: int | None = None) -> None:
        if dir_fd is not None:
            unlink(path, dir_fd=dir_fd)
        unlink(path, dir_fd=dir_fd)

    if moment == "before":
        monkeypatch.setattr(homes.shutil, "rmtree", removed_first)
    else:
        monkeypatch.setattr(os, "unlink", unlinked_first)

    if cleanup == "collect":
        homes.promote(root, "eng", homes.fresh(root, "eng", {"n": 2}))
    else:
        assert homes.retire(root, "eng")

    assert not old.exists()


@pytest.mark.feature("profile-homes-side-by-side")
@pytest.mark.parametrize("step", ["look", "delete", "copy"])
def test_the_cleanup_still_raises_any_other_error(root: Path, monkeypatch: pytest.MonkeyPatch, step: str) -> None:
    old = homes.fresh(root, "eng", {"n": 1})
    _write(old / "codex" / "sessions" / "rollout-1-abc.jsonl", "{}")
    kept = homes.fresh(root, "eng", {"n": 2})
    unlink = os.unlink

    def refused(*_args: object, **_options: object) -> None:
        raise PermissionError(step)

    def refused_in_a_home(path: str, *, dir_fd: int | None = None) -> None:
        if dir_fd is not None:
            raise PermissionError(step)
        unlink(path)

    def looks_are_refused() -> list[Path]:
        monkeypatch.setattr(Path, "stat", refused)
        return []

    if step == "look":
        monkeypatch.setattr(homes, "live_homes", looks_are_refused)
    elif step == "delete":
        monkeypatch.setattr(os, "unlink", refused_in_a_home)
    else:
        monkeypatch.setattr(homes.shutil, "copy2", refused)

    with pytest.raises(PermissionError, match=step):
        homes.promote(root, "eng", kept)
    monkeypatch.undo()

    assert old.is_dir()


@pytest.mark.feature("profile-homes-side-by-side")
@pytest.mark.parametrize("moment", ["before", "during"])
def test_adoption_passes_over_a_rollout_that_vanished(root: Path, monkeypatch: pytest.MonkeyPatch, moment: str) -> None:
    home = homes.fresh(root, "eng", {})
    name = "rollout-1-abc.jsonl"
    source = _write(home / "codex" / "sessions" / name, "newer")
    stable = _write(homes.rollouts(root, "eng") / "sessions" / name, "adopted by the other render")
    os.utime(stable, (1, 1))
    walk = os.walk

    def listed_then_removed(top: Path) -> list[tuple[str, list[str], list[str]]]:
        found = list(walk(top))
        source.unlink()
        return found

    def removed_while_copied(path: Path, target: Path) -> None:
        shutil.copyfile(path, target)
        path.unlink()
        shutil.copystat(path, target)

    if moment == "before":
        monkeypatch.setattr(homes.os, "walk", listed_then_removed)
    else:
        monkeypatch.setattr(homes.shutil, "copy2", removed_while_copied)

    homes.adopt_rollouts(root, "eng")

    assert [path.name for path in stable.parent.iterdir()] == [name]
    assert stable.read_text() == "adopted by the other render"


@pytest.mark.feature("profile-homes-side-by-side")
def test_promote_accepts_the_named_link_another_first_render_made(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = homes.fresh(root, "eng", {})
    link = Path.symlink_to

    def linked_first(path: Path, target: Path) -> None:
        if path == root / "eng":
            link(path, target)
        link(path, target)

    monkeypatch.setattr(Path, "symlink_to", linked_first)

    homes.promote(root, "eng", home)

    assert (root / "eng").resolve() == home.resolve()


@pytest.mark.feature("profile-homes-side-by-side")
def test_two_renders_of_one_profile_side_by_side_both_end_well(
    world: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = render.rendered_root()
    old = [homes.fresh(root, "rb-role", {"n": n}) for n in range(40)]
    for home in old:
        for name in "abcde":
            _write(home / "claude" / name, "{}")
        os.utime(home, (1, 1))
    fork = multiprocessing.get_context("fork")
    both_listed = fork.Barrier(2)

    def meet() -> list[Path]:
        both_listed.wait(60)
        return []

    monkeypatch.setattr(homes, "live_homes", meet)
    renders = [fork.Process(target=render.render_claude, args=("rb-role", True)) for _ in range(2)]
    for process in renders:
        process.start()
    for process in renders:
        process.join(120)

    assert [process.exitcode for process in renders] == [0, 0]
    assert not [home for home in old if home.exists()]
    left = [path for path in (root / homes.HOMES / "rb-role").iterdir() if path.is_dir() and not path.is_symlink()]
    assert len(left) == 2 and homes.current(root, "rb-role") in [path.resolve() for path in left]


@pytest.mark.feature("profile-homes-side-by-side")
def test_a_render_goes_on_when_another_removes_the_state_it_was_about_to_copy(
    world: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = render.render_claude("rb-role")
    assert first is not None
    copy = shutil.copy2

    def removed_first(source: Path, target: Path, **options: Any) -> object:
        if Path(source).name == ".claude.json":
            Path(source).unlink()
        return copy(source, target, **options)

    monkeypatch.setattr(render.shutil, "copy2", removed_first)

    second = render.render_claude("rb-role", force=True)

    assert not (first / ".claude.json").exists()
    assert second is not None and (second / ".claude.json").is_file()


@pytest.mark.feature("profile-homes-side-by-side")
def test_a_render_goes_on_when_another_drops_the_login_link_first(
    world: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = render.render_claude("rb-role")
    assert first is not None
    link = first / render.LOGIN_CREDENTIALS
    link.symlink_to(first)
    unlink = Path.unlink

    def dropped_first(path: Path, missing_ok: bool = False) -> None:
        if path.name == render.LOGIN_CREDENTIALS:
            unlink(path)
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", dropped_first)

    assert render.render_claude("rb-role", force=True) is not None

    assert not link.is_symlink()
