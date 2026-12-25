import re
import shutil
import stat
from pathlib import Path

import pytest

from scripts.ci_lab import uv_cache
from scripts.ci_lab.sandbox import CannotRun


def _node(folder: Path, warmed: str) -> Path:
    bucket = folder / "bucket"
    bucket.mkdir(parents=True)
    (folder / "warmed-lock").write_text(warmed)
    (folder / "package").write_text("original")
    (folder / "package").chmod(0o444)
    (bucket / "tool").write_text("binary")
    (bucket / "tool").chmod(0o555)
    (bucket / "link").symlink_to(folder / "package")
    (folder / ".tmpHalfDone").mkdir()
    bucket.chmod(0o555)
    return folder


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.feature("lab-venv-offline-cache")
def test_the_worker_copy_is_writable_and_leaves_the_node_cache_as_it_was(tmp_path: Path) -> None:
    source, root = _node(tmp_path / "node", "first\n"), tmp_path / "worker"
    copy = uv_cache.cache_for(source, root)
    assert copy.parent == root / "uv-cache"
    assert (copy / "package").read_text() == "original"
    assert (_mode(copy / "package"), _mode(copy / "bucket" / "tool"), _mode(copy / "bucket")) == (0o644, 0o755, 0o755)
    assert (copy / "bucket" / "link").readlink() == source / "package"
    assert not (copy / ".tmpHalfDone").exists()
    (copy / "package").write_text("private")
    (copy / "bucket" / "new").write_text("new")
    assert (source / "package").read_text() == "original"
    assert (_mode(source / "package"), _mode(source / "bucket")) == (0o444, 0o555)
    assert not (source / "bucket" / "new").exists()


@pytest.mark.feature("lab-venv-offline-cache")
def test_a_copy_is_reused_until_the_node_warms_again_and_then_removed(tmp_path: Path) -> None:
    source, root = _node(tmp_path / "node", "first\n"), tmp_path / "worker"
    first = uv_cache.cache_for(source, root)
    (first / "package").write_text("private")
    assert uv_cache.cache_for(source, root) == first
    assert (first / "package").read_text() == "private"
    (source / "warmed-lock").write_text("second\n")
    second = uv_cache.cache_for(source, root)
    assert (second.parent, second == first) == (first.parent, False)
    assert (second / "package").read_text() == "original"
    assert not first.exists()


@pytest.mark.feature("lab-venv-offline-cache")
def test_a_copy_a_build_still_reads_outlives_the_next_warming(tmp_path: Path) -> None:
    source, root = _node(tmp_path / "node", "first\n"), tmp_path / "worker"
    with uv_cache.lent(source, root) as first:
        (source / "warmed-lock").write_text("second\n")
        with uv_cache.lent(source, root) as second:
            assert second != first
            assert (first / "package").read_text() == "original"
    assert uv_cache.cache_for(source, root) == second
    assert not first.exists()


@pytest.mark.feature("lab-venv-offline-cache")
@pytest.mark.parametrize("warmings", [1, 2], ids=["once", "twice"])
def test_a_copy_torn_by_a_warming_is_made_once_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, warmings: int
) -> None:
    source, root = _node(tmp_path / "node", "0\n"), tmp_path / "worker"
    copied, warmed = shutil.copyfile, iter(range(1, warmings + 1))

    def warm_meanwhile(item: Path, target: Path) -> None:
        copied(item, target)
        if item.name == "tool" and (number := next(warmed, None)) is not None:
            (source / "warmed-lock").write_text(f"{number}\n")

    monkeypatch.setattr(uv_cache.shutil, "copyfile", warm_meanwhile)
    if warmings == 2:
        with pytest.raises(CannotRun, match=f"^the node uv cache {re.escape(str(source))} could not be copied: "):
            uv_cache.cache_for(source, root)
        assert not [path for path in (root / "uv-cache").iterdir() if path.is_dir()]
    else:
        assert (uv_cache.cache_for(source, root) / "warmed-lock").read_text() == "1\n"


@pytest.mark.feature("lab-venv-offline-cache")
def test_a_copy_that_fails_names_the_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source, root = _node(tmp_path / "node", "first\n"), tmp_path / "worker"

    def full(item: Path, target: Path) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(uv_cache.shutil, "copyfile", full)
    with pytest.raises(CannotRun, match="could not be copied: .*No space left on device"):
        uv_cache.cache_for(source, root)
    assert not [path for path in (root / "uv-cache").iterdir() if path.is_dir()]


@pytest.mark.feature("lab-venv-offline-cache")
@pytest.mark.parametrize("exists", [False, True], ids=["missing", "unwarmed"])
def test_a_node_cache_that_never_finished_warming_fails_by_name(tmp_path: Path, exists: bool) -> None:
    source = tmp_path / "node"
    if exists:
        source.mkdir()
    message = (
        f"^uv cache miss: the node uv cache {re.escape(str(source))} holds no warmed-lock marker, "
        "so node warming never finished$"
    )
    with pytest.raises(CannotRun, match=message):
        uv_cache.cache_for(source, tmp_path / "worker")


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_finished_head_cache_is_lent_and_the_nodes_own_copy_stays_and_never_holds_it(tmp_path: Path) -> None:
    source, root = _node(tmp_path / "node", "first\n"), tmp_path / "worker"
    loaded = source / "heads" / "abc"
    loaded.mkdir(parents=True)
    (loaded / "raised").write_text("raised")
    with uv_cache.lent_for(source, "abc", root) as unfinished:
        assert not (unfinished / "raised").exists()
        assert not (unfinished / "heads").exists()
    (loaded / "warmed-lock").write_text("abc 1\n")
    with uv_cache.lent_for(source, "abc", root) as copy:
        assert (copy / "raised").read_text() == "raised"
        assert unfinished.is_dir()
    with uv_cache.lent_for(source, "other", root) as own:
        assert own == unfinished
        assert copy.is_dir()
