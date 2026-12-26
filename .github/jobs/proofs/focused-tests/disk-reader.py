import collections
import os
import re
import signal
import stat
import subprocess
import time
from pathlib import Path

BOOT = int(Path("/proc/stat").read_text().split("btime ")[1].split()[0])
SINCE = BOOT + int(Path("/proc/1/stat").read_text().rsplit(")", 1)[1].split()[19]) // 100 - 2
FIND = ["nice", "-n", "15", "find", "/", "/home/runner/_work", "/tmp", "-xdev", "-newerct", f"@{SINCE}"]
FIND += ["-type", "f", "-printf", "%D:%i %b %p\\n"]

Files = dict[str, tuple[int, str]]
Programs = dict[str, tuple[str, str, str, int, int, float]]


def drive() -> int:
    return max([0, *map(int, re.findall(r"wbytes=(\d+)", Path("/sys/fs/cgroup/io.stat").read_text()))])


def folder(path: str) -> str:
    parts = re.sub(r"[0-9a-f]{8}-[0-9a-f-]{27}|\d+", "N", path).split("/")[1:-1]
    return "/" + "/".join(parts[: 6 if parts[:3] == ["home", "runner", "_work"] else 4])


def read_programs(seen: Programs) -> None:
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            io = dict(x.split(": ") for x in Path(f"/proc/{pid}/io").read_text().splitlines())
            head, tail = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)
        except OSError:
            continue
        rest, name = tail.split(), head.split("(", 1)[1]
        row = (pid, rest[1], name, int(io["write_bytes"]), int(io["cancelled_write_bytes"]), time.time())
        seen[f"{pid}/{rest[19]}"] = row


def read_files(files: Files) -> None:
    found = subprocess.run(FIND, capture_output=True, text=True, errors="replace")
    for line in found.stdout.splitlines():
        parts = line.split(" ", 2)
        if len(parts) == 3 and parts[1].isdigit() and not parts[2].startswith(("/proc", "/sys", "/dev")):
            key, held = f"{parts[0]} {parts[2]}", int(parts[1]) * 512
            files[key] = max(files.get(key, (0, "")), (held, parts[2]))


def read_unlinked(gone: dict[str, tuple[int, str, str]]) -> None:
    for link in Path("/proc").glob("[0-9]*/fd/*"):
        try:
            held, path = link.stat(), os.readlink(link)
            if held.st_nlink or not stat.S_ISREG(held.st_mode) or path.startswith(("/memfd", "/dev")):
                continue
            name = (link.parent.parent / "comm").read_text().strip()
        except OSError:
            continue
        key = f"{held.st_dev}:{held.st_ino}"
        kind = re.sub(r"[A-Za-z0-9]{6}$", "X", path.removesuffix(" (deleted)"))
        size, _, owner = gone.get(key, (0, "", name))
        gone[key] = (max(size, held.st_blocks * 512), kind, owner)


def report_unlinked(gone: dict[str, tuple[int, str, str]]) -> None:
    size: collections.Counter[tuple[str, str]] = collections.Counter()
    count: collections.Counter[tuple[str, str]] = collections.Counter()
    for held, kind, name in gone.values():
        size[name, kind] += held
        count[name, kind] += 1
    print(f"DISKREAD unlinked {sum(size.values()) / 1e6:.0f} MB in {len(gone)} files seen open after deletion")
    for (name, kind), held in size.most_common(15):
        print(f"DISKREAD unlinked {held / 1e6:9.1f} MB {count[name, kind]:6d} files {name} {kind}")


def programs(seen: Programs) -> collections.Counter[str]:
    ended: collections.Counter[str] = collections.Counter()
    now = max(row[5] for row in seen.values())
    for _, parent, _, written, _, live in seen.values():
        ended[parent] += written if live < now - 2 else 0
    total: collections.Counter[str] = collections.Counter()
    for pid, _, name, written, _, _ in seen.values():
        total[name] += max(0, written - ended[pid])
    return total


def report(files: Files, seen: Programs, start: int, cost: float) -> None:
    size: collections.Counter[str] = collections.Counter()
    count: collections.Counter[str] = collections.Counter()
    for held, path in files.values():
        size[folder(path)] += held
        count[folder(path)] += 1
    dropped = sum(row[4] for row in seen.values() if row[0] == "1")
    print(f"DISKREAD io.stat at start {start / 1e6:.0f} MB, at end {drive() / 1e6:.0f} MB, at {time.time():.0f}")
    print(
        f"DISKREAD files {sum(size.values()) / 1e6:.0f} MB in {len(files)}, dropped {dropped / 1e6:.0f} MB, find {cost:.0f} s"
    )
    for name, held in programs(seen).most_common(22):
        print(f"DISKREAD program {held / 1e6:9.1f} MB {name}")
    for name, held in size.most_common(45):
        print(f"DISKREAD folder {held / 1e6:9.1f} MB {count[name]:6d} files {name}")
    for held, path in sorted(files.values(), reverse=True)[:25]:
        print(f"DISKREAD file {held / 1e6:9.1f} MB {path}")


def main() -> None:
    files: Files = {}
    seen: Programs = {}
    stop: list[int] = []
    gone: dict[str, tuple[int, str, str]] = {}
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    start, last, took, cost, done = drive(), 0.0, 0.0, 0.0, False
    while not done:
        done = bool(stop)
        read_programs(seen)
        read_unlinked(gone)
        if done or time.time() - last > max(6, 4 * took):
            began = time.time()
            read_files(files)
            last = time.time()
            took = last - began
            cost += took
        time.sleep(0 if done else 1)
    report(files, seen, start, cost)
    report_unlinked(gone)


main()
