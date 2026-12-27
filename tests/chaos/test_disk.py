import os
import platform
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.chaos import disk

WRITES = """
import os, sys, threading, time
folder = sys.argv[1]
synced = os.open(f"{folder}/synced", os.O_WRONLY | os.O_CREAT)
os.write(synced, b"a" * 100)
os.fsync(synced)
os.write(synced, b"b" * 50)
never = os.open(f"{folder}/never", os.O_WRONLY | os.O_CREAT)
os.write(never, b"c" * 70)
whole = os.open(f"{folder}/whole.tmp", os.O_WRONLY | os.O_CREAT | os.O_SYNC)
os.write(whole, b"d" * 30)
os.rename(f"{folder}/whole.tmp", f"{folder}/whole")
data = os.open(f"{folder}/data", os.O_WRONLY | os.O_CREAT)
os.write(data, b"e" * 10)
os.fdatasync(data)
os.write(data, b"f")


def beside():
    other = os.open(f"{folder}/thread", os.O_WRONLY | os.O_CREAT)
    os.write(other, b"g" * 20)
    os.fsync(other)
    os.write(other, b"h" * 5)


thread = threading.Thread(target=beside)
thread.start()
thread.join()
os.mkdir(f"{folder}/written")
time.sleep(60)
"""


def watched(tmp_path: Path, source: str) -> tuple[subprocess.Popen[bytes], Path, Path]:
    folder, journal = tmp_path / "disk", tmp_path / "journal"
    folder.mkdir(parents=True)
    argv = [sys.executable, "-m", "tests.chaos.disk", str(journal), sys.executable, "-c", source, str(folder)]
    return subprocess.Popen(argv), folder, journal


def wait_for(path: Path, process: subprocess.Popen[bytes]) -> None:
    stop = time.monotonic() + 20
    while not path.exists():
        assert process.poll() is None, f"the watched program ended with {process.returncode}"
        assert time.monotonic() < stop, f"{path} was not written"
        time.sleep(0.02)


def sizes(folder: Path) -> dict[str, int]:
    return {path.name: path.stat().st_size for path in folder.iterdir() if path.is_file()}


def test_a_power_cut_keeps_of_each_file_only_what_the_program_synced(tmp_path: Path) -> None:
    process, folder, journal = watched(tmp_path, WRITES)
    wait_for(folder / "written", process)
    assert sizes(folder) == {"synced": 150, "never": 70, "whole": 30, "data": 11, "thread": 25}

    os.kill(disk.synced(journal)[0], signal.SIGKILL)
    assert process.wait(20) == 128 + signal.SIGKILL
    lost = disk.cut(folder, journal)

    assert sizes(folder) == {"synced": 100, "never": 0, "whole": 30, "data": 10, "thread": 20}
    assert lost == {"synced": 50, "never": 70, "data": 1, "thread": 5}


def test_a_file_the_kernel_had_written_back_keeps_what_it_held_then(tmp_path: Path) -> None:
    process, folder, journal = watched(tmp_path, WRITES)
    wait_for(folder / "written", process)
    disk.settle(folder, journal)
    with (folder / "never").open("ab") as more:
        more.write(b"i" * 9)

    os.kill(disk.synced(journal)[0], signal.SIGKILL)
    process.wait(20)

    assert disk.cut(folder, journal) == {"never": 9}
    assert sizes(folder) == {"synced": 150, "never": 70, "whole": 30, "data": 11, "thread": 25}


def test_the_watch_ends_as_its_program_ends_and_hands_it_a_signal(tmp_path: Path) -> None:
    left, _, _ = watched(tmp_path / "left", "import sys; sys.exit(3)")
    assert left.wait(20) == 3

    told, folder, _ = watched(
        tmp_path / "told", "import os, sys, time; os.mkdir(sys.argv[1] + '/written'); time.sleep(60)"
    )
    wait_for(folder / "written", told)
    told.terminate()
    assert told.wait(20) == 128 + signal.SIGTERM


SPARES = """
import fcntl, os, sys
folder = sys.argv[1]
pipe, _ = os.pipe()
try:
    os.fsync(pipe)
    os.fdatasync(pipe)
    said = "no sync reached the kernel"
except OSError as error:
    said = f"a sync reached the kernel: {error}"
whole = os.open(f"{folder}/whole", os.O_WRONLY | os.O_CREAT | os.O_SYNC)
os.write(whole, b"d" * 30)
with open(f"{folder}/said", "w") as out:
    out.write(f"{said}, synchronous flags {fcntl.fcntl(whole, fcntl.F_GETFL) & os.O_SYNC}")
os.mkdir(f"{folder}/written")
import time
time.sleep(60)
"""


@pytest.mark.skipif(platform.machine() != "x86_64", reason="the watch spares the drive on the machines it names")
def test_no_sync_and_no_synchronous_write_reaches_the_drive_and_the_cut_keeps_what_they_made_safe(
    tmp_path: Path,
) -> None:
    """The kernel refuses to sync a pipe, so a sync that passes never reached it."""
    process, folder, journal = watched(tmp_path, SPARES)
    wait_for(folder / "written", process)

    assert (folder / "said").read_text() == "no sync reached the kernel, synchronous flags 0"
    os.kill(disk.synced(journal)[0], signal.SIGKILL)
    process.wait(20)
    disk.cut(folder, journal)
    assert sizes(folder) == {"whole": 30, "said": 0}


REUSES = """
import os, sys, time
folder = sys.argv[1]
for number in range(200):
    whole = os.open(f"{folder}/whole", os.O_WRONLY | os.O_CREAT | os.O_SYNC)
    os.write(whole, b"a" * 10)
    os.close(whole)
    os.unlink(f"{folder}/whole")
    loose = os.open(f"{folder}/loose{number}", os.O_WRONLY | os.O_CREAT)
    os.write(loose, b"b" * 10)
    os.close(loose)
os.mkdir(f"{folder}/written")
time.sleep(60)
"""


def test_a_new_file_never_passes_for_a_deleted_one_that_was_synced(tmp_path: Path) -> None:
    process, folder, journal = watched(tmp_path, REUSES)
    wait_for(folder / "written", process)

    os.kill(disk.synced(journal)[0], signal.SIGKILL)
    process.wait(20)
    disk.cut(folder, journal)

    assert set(sizes(folder).values()) == {0}
    assert len(sizes(folder)) == 200


def test_a_file_its_program_deleted_while_the_folder_was_read_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "kept.blk").write_bytes(b"12345")
    listed = [tmp_path / "gone.blk", tmp_path / "kept.blk"]
    monkeypatch.setattr(Path, "rglob", lambda self, pattern: iter(listed))

    assert [(path.name, size) for path, _, size in disk.files(tmp_path)] == [("kept.blk", 5)]


def test_a_file_written_synchronously_stays_whole_though_it_was_half_written_or_renamed_since(tmp_path: Path) -> None:
    folder, journal = tmp_path / "disk", tmp_path / "journal"
    folder.mkdir()
    for name in ("snap.1.9", "index.db", "loose.blk"):
        (folder / name).write_bytes(b"s" * 100)
    names = {path.name: name for path, name, _ in disk.files(folder)}
    journal.write_text(
        f"pid 1\n{names['snap.1.9']} {disk.WHOLE}\n{names['snap.1.9']} 40 {folder / 'snap.1.9'}\n"
        f"{names['index.db']} {disk.WHOLE}\n{names['index.db']} 100 {folder / 'index.db.tmp'}\n"
        f"{names['loose.blk']} 40 {folder / 'loose.blk'}\n"
    )

    lost = disk.cut(folder, journal)

    assert lost == {"loose.blk": 60}
    assert [(folder / name).stat().st_size for name in ("snap.1.9", "index.db", "loose.blk")] == [100, 100, 40]
