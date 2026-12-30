"""The place a solo link may write to, and how it writes there."""

from pathlib import Path

import pytest

from scripts.profiles.solo_types import SoloError, place, write


def test_a_place_follows_a_link_inside_the_folder_and_refuses_one_that_leaves_it(tmp_path: Path) -> None:
    into = tmp_path / "agent"
    (into / ".claude" / "skills").mkdir(parents=True)
    (into / ".agents").symlink_to(".claude")
    (into / "away").symlink_to(tmp_path)

    assert place(into, ".agents/skills", "film") == ".claude/skills/film"
    assert place(into, "not/there", "film") == "not/there/film"
    with pytest.raises(SoloError, match="outside"):
        place(into, "away", "film")


def test_a_write_replaces_a_link_and_leaves_its_target_and_no_other_file(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_text("theirs")
    path = tmp_path / "new" / "file"
    path.parent.mkdir()
    path.symlink_to(target)

    write(path, b"mine")

    assert (path.read_text(), path.is_symlink(), target.read_text()) == ("mine", False, "theirs")
    assert [entry.name for entry in path.parent.iterdir()] == ["file"]


@pytest.mark.parametrize(
    ("before", "mode", "after"), [(None, 0o644, 0o644), (None, 0o600, 0o600), (0o640, 0o600, 0o640)]
)
def test_a_new_file_gets_the_mode_and_an_old_one_keeps_its_own(
    tmp_path: Path, before: int | None, mode: int, after: int
) -> None:
    path = tmp_path / "file"
    if before is not None:
        path.touch()
        path.chmod(before)

    write(path, b"x", mode)

    assert path.stat().st_mode & 0o777 == after
