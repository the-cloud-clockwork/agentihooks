import io
import shutil
import subprocess
import sys
import tarfile
import threading
import urllib.error
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.stream_keeper import files
from tests.joined_server import joined

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def served(tmp_path: Path) -> Iterator[str]:
    stream = tmp_path / "store" / "jetstream" / "ACME" / "streams" / "KV_kept"
    (stream / "msgs").mkdir(parents=True)
    (stream / "meta.inf").write_text('{"name":"KV_kept"}')
    (stream / "msgs" / "1.blk").write_bytes(b"\x00records\xff" * 1000)
    (tmp_path / "store" / "secret").write_text("not a stream")
    held = joined(files.server(tmp_path / "store", "127.0.0.1", 0, "the token", tmp_path / "before"))
    threading.Thread(target=held.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{held.server_address[1]}"
    finally:
        held.shutdown()
        held.server_close()


def test_the_folder_of_a_stream_is_fetched_whole_as_a_store_of_its_own(served: str, tmp_path: Path) -> None:
    target = files.fetch(served, "the token", "ACME", "KV_kept", tmp_path / "copy")

    assert target == tmp_path / "copy" / "jetstream" / "ACME" / "streams" / "KV_kept"
    assert (target / "meta.inf").read_text() == '{"name":"KV_kept"}'
    assert (target / "msgs" / "1.blk").read_bytes() == b"\x00records\xff" * 1000


def test_the_copies_from_before_a_start_are_named_and_handed_out_as_they_stood(served: str, tmp_path: Path) -> None:
    names = [("ACME", "KV_kept")]
    block = tmp_path / "store" / "jetstream" / "ACME" / "streams" / "KV_kept" / "msgs" / "1.blk"
    files.keep(tmp_path / "store", tmp_path / "before", names, "20261227T040000Z")
    block.write_bytes(b"after the start")
    files.keep(tmp_path / "store", tmp_path / "before", names, "20261227T040100Z")
    block.write_bytes(b"as it stands")

    assert files.kept_at(served, "the token", "ACME", "KV_kept") == ["20261227T040000Z", "20261227T040100Z"]
    assert files.kept_at(served, "the token", "ACME", "KV_other") == []
    first = files.fetch(served, "the token", "ACME", "KV_kept", tmp_path / "first", "20261227T040000Z")
    assert (first / "msgs" / "1.blk").read_bytes() == b"\x00records\xff" * 1000
    second = files.fetch(served, "the token", "ACME", "KV_kept", tmp_path / "second", "20261227T040100Z")
    assert (second / "msgs" / "1.blk").read_bytes() == b"after the start"
    live = files.fetch(served, "the token", "ACME", "KV_kept", tmp_path / "live")
    assert (live / "msgs" / "1.blk").read_bytes() == b"as it stands"
    for kept, where in (("../store", "path"), ("20261227T050000Z", "none")):
        with pytest.raises(urllib.error.HTTPError) as refused:
            files.fetch(served, "the token", "ACME", "KV_kept", tmp_path / where, kept)
        assert refused.value.code == 404


def test_the_keeper_s_word_that_every_stream_leads_leaves_a_file_server_only_its_newest_copy(
    served: str, tmp_path: Path
) -> None:
    for stamp in ("20261227T040000Z", "20261227T040100Z", "20261227T040200Z"):
        files.keep(tmp_path / "store", tmp_path / "before", [("ACME", "KV_kept")], stamp)
    with pytest.raises(urllib.error.HTTPError) as refused:
        files.settle(served, "another token")
    assert refused.value.code == 401
    assert len(files.kept_at(served, "the token", "ACME", "KV_kept")) == 3

    files.settle(served, "the token")

    assert files.kept_at(served, "the token", "ACME", "KV_kept") == ["20261227T040200Z"]


@pytest.mark.parametrize(("most_files", "most_bytes"), [(3, 1 << 20), (100, 8999)])
def test_a_copy_with_more_files_or_bytes_than_a_stream_may_hold_is_refused_before_the_rest_is_written(
    served: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, most_files: int, most_bytes: int
) -> None:
    monkeypatch.setattr(files, "MOST_FILES", most_files)
    monkeypatch.setattr(files, "MOST_BYTES", most_bytes)

    with pytest.raises(files.TooMuch) as refused:
        files.fetch(served, "the token", "ACME", "KV_kept", tmp_path / "copy")

    assert isinstance(refused.value, tarfile.TarError)
    assert not list((tmp_path / "copy").rglob("1.blk"))


def test_a_copy_that_was_cut_off_or_whose_files_changed_while_they_were_read_is_refused(
    served: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cut = io.BytesIO()
    with tarfile.open(fileobj=cut, mode="w") as packed:
        packed.addfile(tarfile.TarInfo("./meta.inf"))
    cut.seek(0)
    with tarfile.open(fileobj=cut, mode="r|") as held, pytest.raises(files.Cut):
        files.unpack(held, tmp_path / "cut")
    sizes = iter(range(10))
    monkeypatch.setattr(files, "listing", lambda folder: [("msgs/1.blk", next(sizes), 0)])

    with pytest.raises(files.Cut):
        files.fetch(served, "the token", "ACME", "KV_kept", tmp_path / "changed")


def test_a_file_of_a_copy_that_would_land_outside_its_folder_is_refused_and_not_written(tmp_path: Path) -> None:
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w") as out:
        outside = tarfile.TarInfo("../outside.blk")
        outside.size = 4
        out.addfile(outside, io.BytesIO(b"lost"))
        out.addfile(tarfile.TarInfo(files.WHOLE))
    packed.seek(0)
    (tmp_path / "copy").mkdir()

    with tarfile.open(fileobj=packed, mode="r|") as held, pytest.raises(tarfile.OutsideDestinationError):
        files.unpack(held, tmp_path / "copy")

    assert not (tmp_path / "outside.blk").exists()


def test_the_listing_of_a_stream_names_every_file_but_the_state_file_with_its_size(tmp_path: Path) -> None:
    (tmp_path / "stream" / "msgs").mkdir(parents=True)
    (tmp_path / "stream" / "msgs" / "1.blk").write_bytes(b"12345")
    (tmp_path / "stream" / "msgs" / files.STATE_FILE).write_bytes(b"state")

    assert [(name, size) for name, size, _ in files.listing(tmp_path / "stream")] == [("msgs/1.blk", 5)]


def store(tmp_path: Path) -> Path:
    stream = tmp_path / "store" / "jetstream" / "ACME" / "streams" / "KV_kept"
    (stream / "msgs").mkdir(parents=True)
    (stream / "msgs" / "1.blk").write_bytes(b"records")
    return tmp_path / "store"


def test_the_streams_of_a_store_are_copied_whole_before_its_server_starts_and_a_half_copy_never_counts(
    tmp_path: Path,
) -> None:
    into, names = tmp_path / "before", [("ACME", "KV_kept"), ("ACME", "KV_none")]
    (into / f"20261227T035900Z{files.PART}" / "jetstream").mkdir(parents=True)

    whole = into / "20261227T040000Z"

    assert files.keep(store(tmp_path), into, names, "20261227T040000Z") == whole and files.kept(into) == [whole]
    assert (whole / "jetstream" / "ACME" / "streams" / "KV_kept" / "msgs" / "1.blk").read_bytes() == b"records"
    with pytest.raises(files.NoCopy, match="none of the streams"):
        files.keep(tmp_path / "empty", into, names, "20261227T040100Z")
    assert files.kept(into) == [whole]


def test_a_copy_before_the_start_is_left_out_when_its_folder_has_no_room_and_the_older_ones_stay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    into, names = tmp_path / "before", [("ACME", "KV_kept")]
    first = files.keep(store(tmp_path), into, names, "20261227T040000Z")
    monkeypatch.setattr(shutil, "disk_usage", lambda folder: SimpleNamespace(free=7))

    with pytest.raises(files.NoCopy, match="no room"):
        files.keep(tmp_path / "store", into, names, "20261227T040100Z")

    assert files.kept(into) == [first]


def test_only_the_newest_copy_from_before_a_start_stays_once_every_stream_leads(tmp_path: Path) -> None:
    into, names = tmp_path / "before", [("ACME", "KV_kept")]
    for stamp in ("20261227T040000Z", "20261227T040100Z", "20261227T040200Z"):
        files.keep(store(tmp_path) if stamp.endswith("0000Z") else tmp_path / "store", into, names, stamp)

    files.prune(into)

    assert files.kept(into) == [into / "20261227T040200Z"]


def settled(root: Path, name: str, meta: bytes) -> None:
    stream = root / "jetstream" / "ACME" / "streams" / name
    (stream / "msgs").mkdir(parents=True)
    (stream / "msgs" / "1.blk").write_bytes(b"records")
    (stream / "meta.inf").write_bytes(meta)


@pytest.mark.feature("copy-before-a-start-never-stops-the-server")
def test_with_no_stream_named_every_stream_that_asks_for_more_than_one_copy_is_copied_and_an_unread_one_too(
    tmp_path: Path,
) -> None:
    root, into = tmp_path / "store", tmp_path / "before"
    settled(root, "KV_three", b'{"name":"KV_three","num_replicas":3}')
    settled(root, "KV_one", b'{"name":"KV_one","num_replicas":1}')
    settled(root, "KV_torn", b'{"name":"KV_to')
    settled(root, "KV_endless", b'{"name":"KV_endless","num_replicas":Infinity}')
    settled(root, "KV_nested", b"[" * 100_000)

    whole = into / "20261228T080000Z"

    assert files.keep(root, into, [], "20261228T080000Z") == whole
    assert sorted(one.name for one in (whole / "jetstream" / "ACME" / "streams").iterdir()) == [
        "KV_endless",
        "KV_nested",
        "KV_three",
        "KV_torn",
    ]


@pytest.mark.feature("copy-before-a-start-never-stops-the-server")
def test_a_start_that_finds_three_copies_from_before_makes_no_new_one_and_removes_none(tmp_path: Path) -> None:
    into, names = tmp_path / "before", [("ACME", "KV_kept")]
    root = store(tmp_path)
    held = [files.keep(root, into, names, f"20261228T08000{second}Z") for second in range(3)]

    with pytest.raises(files.NoCopy, match="3 copies"):
        files.keep(root, into, names, "20261228T080100Z")

    assert files.kept(into) == held


@pytest.mark.feature("copy-before-a-start-never-stops-the-server")
@pytest.mark.parametrize(
    "fault", [OSError(28, "No space left on device"), KeyboardInterrupt()], ids=["full", "stopped"]
)
def test_a_copy_that_fails_in_its_middle_leaves_no_half_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: BaseException
) -> None:
    root, into, copy = tmp_path / "store", tmp_path / "before", shutil.copytree
    settled(root, "KV_first", b'{"name":"KV_first","num_replicas":3}')
    settled(root, "KV_second", b'{"name":"KV_second","num_replicas":3}')

    def torn(source: Path, target: Path, *how: Any, **named: Any) -> None:
        if Path(source).name == "KV_second":
            Path(target).mkdir(parents=True)
            raise fault
        copy(source, target, *how, **named)

    monkeypatch.setattr(shutil, "copytree", torn)

    with pytest.raises(type(fault)):
        files.keep(root, into, [], "20261228T080000Z")

    assert list(into.iterdir()) == []


@pytest.mark.feature("copy-before-a-start-never-stops-the-server")
def test_a_copy_whose_name_is_taken_leaves_no_half_behind(tmp_path: Path) -> None:
    into = tmp_path / "before"
    (into / "20261228T080000Z" / "jetstream").mkdir(parents=True)

    with pytest.raises(OSError):
        files.keep(store(tmp_path), into, [("ACME", "KV_kept")], "20261228T080000Z")

    assert [one.name for one in into.iterdir()] == ["20261228T080000Z"]


@pytest.mark.feature("copy-before-a-start-never-stops-the-server")
def test_a_link_inside_the_folder_of_a_stream_is_copied_as_a_link(tmp_path: Path) -> None:
    root, into = store(tmp_path), tmp_path / "before"
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "secret").write_text("not of the store")
    (root / "jetstream" / "ACME" / "streams" / "KV_kept" / "away").symlink_to(tmp_path / "outside")

    whole = files.keep(root, into, [("ACME", "KV_kept")], "20261228T080000Z")

    assert (whole / "jetstream" / "ACME" / "streams" / "KV_kept" / "away").is_symlink()


@pytest.mark.feature("copy-before-a-start-never-stops-the-server")
def test_the_step_says_why_it_made_no_copy_and_ends_well_on_a_command_line_cut_short(tmp_path: Path) -> None:
    step = [sys.executable, "-m", "scripts.stream_keeper.files", "keep", str(tmp_path / "empty")]

    none = subprocess.run([*step, str(tmp_path / "before")], capture_output=True, text=True, cwd=REPO, timeout=60)
    short = subprocess.run(step, capture_output=True, text=True, cwd=REPO, timeout=60)

    assert (none.returncode, none.stdout.strip()) == (0, "no copy: NoCopy: the store holds none of the streams")
    assert short.returncode == 0 and short.stdout.startswith("no copy: IndexError")


@pytest.mark.feature("copy-before-a-start-never-stops-the-server")
def test_the_step_before_a_server_s_start_ends_well_whether_it_copied_or_could_not(tmp_path: Path) -> None:
    root, taken = tmp_path / "store", tmp_path / "taken"
    settled(root, "KV_three", b'{"name":"KV_three","num_replicas":3}')
    taken.write_text("a file where the folder of the copies should be")
    step = [sys.executable, "-m", "scripts.stream_keeper.files", "keep", str(root)]

    copied = subprocess.run([*step, str(tmp_path / "before")], capture_output=True, text=True, cwd=REPO, timeout=60)
    refused = subprocess.run([*step, str(taken)], capture_output=True, text=True, cwd=REPO, timeout=60)

    assert (copied.returncode, [one.name for one in files.kept(tmp_path / "before")]) == (
        0,
        [Path(copied.stdout.strip()).name],
    )
    assert refused.returncode == 0 and refused.stdout.startswith("no copy: ") and "taken" in refused.stdout


@pytest.mark.parametrize(
    ("token", "account", "stream", "status"),
    [
        ("another token", "ACME", "KV_kept", 401),
        ("the token", "ACME", "KV_gone", 404),
        ("the token", "..", "secret", 404),
        ("the token", "ACME", "../../../secret", 404),
        ("the token", "ACME/streams", "KV_kept", 404),
    ],
)
def test_a_request_without_the_token_or_with_a_path_for_a_name_gets_nothing(
    served: str, tmp_path: Path, token: str, account: str, stream: str, status: int
) -> None:
    with pytest.raises(urllib.error.HTTPError) as refused:
        files.fetch(served, token, account, stream, tmp_path / "copy")

    assert refused.value.code == status


def test_only_plain_names_of_streams_that_are_there_have_a_folder(tmp_path: Path) -> None:
    (tmp_path / "jetstream" / "$G" / "streams" / "KV_swarm-records").mkdir(parents=True)

    assert (
        files.folder(tmp_path, "$G", "KV_swarm-records")
        == tmp_path / "jetstream" / "$G" / "streams" / "KV_swarm-records"
    )
    assert [
        files.folder(tmp_path, account, stream)
        for account, stream in (("$G", ""), ("", "KV_x"), ("$G", "a/b"), (".", "x"))
    ] == [None] * 4
