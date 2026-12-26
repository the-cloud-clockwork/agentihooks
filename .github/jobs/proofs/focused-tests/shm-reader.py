import os
import signal
import stat
import time
from pathlib import Path

STOP: list[int] = []


def held() -> int:
    """Bytes of Chrome's shared memory files open at this moment, each file once."""
    seen: dict[tuple[int, int], int] = {}
    for link in Path("/proc").glob("[0-9]*/fd/*"):
        try:
            if ".org.chromium.Chromium" not in os.readlink(link):
                continue
            found = link.stat()
        except OSError:
            continue
        if stat.S_ISREG(found.st_mode):
            seen[found.st_dev, found.st_ino] = max(found.st_size, found.st_blocks * 512)
    return sum(seen.values())


def main() -> None:
    signal.signal(signal.SIGTERM, lambda *_: STOP.append(1))
    chrome = shm = 0
    while not STOP:
        chrome = max(chrome, held())
        room = os.statvfs("/dev/shm")
        shm = max(shm, (room.f_blocks - room.f_bfree) * room.f_frsize)
        time.sleep(0.5)
    room = os.statvfs("/dev/shm")
    peak = int(Path("/sys/fs/cgroup/memory.peak").read_text())
    print(f"SHMREAD size of /dev/shm {room.f_blocks * room.f_frsize / 1048576:.0f} MiB, most used {shm / 1048576:.1f} MiB")
    print(f"SHMREAD most Chrome shared memory open at once {chrome / 1048576:.1f} MiB")
    print(f"SHMREAD pod memory peak {peak / 1048576:.0f} MiB")
    print(Path("/sys/fs/cgroup/memory.events").read_text())


main()
