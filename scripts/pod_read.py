import argparse
import json
import re
import sys
from typing import Any

from scripts import pod_code

IDENTIFIER = re.compile(r"[1-9][0-9]{0,9}")
PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}")
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+!-]{0,199}")
MAX_THREADS = 256
MAX_BYTES = 262144


def _read(namespace: str, pod: str, container: str, command: list[str]) -> str:
    done = pod_code.run(["kubectl", "exec", pod, "-n", namespace, "-c", container, "--", *command], max_bytes=MAX_BYTES)
    if done.returncode:
        requirement = "; cgroup v2 CPU files are required" if "/sys/fs/cgroup/cpu.max" in command else ""
        raise ValueError(f"native read failed; a file may have disappeared or access was refused{requirement}")
    if len(done.stdout) > MAX_BYTES:
        raise ValueError("native answer exceeds the read limit")
    return done.stdout.decode("utf-8")


def _versions(read: str) -> dict[str, list[str]]:
    rows = read.rstrip("\n").split("\n")
    if not read or len(rows) % 2:
        raise ValueError("invalid distribution metadata")
    versions: dict[str, list[str]] = {}
    for name_row, version_row in zip(rows[::2], rows[1::2], strict=True):
        name = name_row.removeprefix("Name: ")
        version = version_row.removeprefix("Version: ")
        if not PACKAGE.fullmatch(name) or not VERSION.fullmatch(version):
            raise ValueError("invalid distribution metadata")
        held = versions.setdefault(name, [])
        if version not in held:
            held.append(version)
    return {name: sorted(values) for name, values in versions.items()}


def _numbers(row: str, count: int) -> list[int]:
    fields = row.split()
    if len(fields) != count or any(not re.fullmatch(r"[0-9]{1,30}", field) for field in fields):
        raise ValueError("invalid process counters")
    return [int(field) for field in fields]


def _threads(read: str, tids: list[str], pid: str) -> dict[str, Any]:
    rows = read.rstrip("\n").split("\n")
    if len(rows) < len(tids) + 3:
        raise ValueError("incomplete process counters")
    process, closed, counters = rows[0].rpartition(")")
    fields = counters.split()
    if not closed or not process.startswith(f"{pid} (") or len(fields) < 13:
        raise ValueError("invalid process counters")
    ticks = sum(_numbers(" ".join(fields[11:13]), 2))
    threads = {}
    for tid, row in zip(tids, rows[1 : len(tids) + 1], strict=True):
        ran, wait, slices = _numbers(row, 3)
        threads[tid] = {"ran_ns": ran, "runnable_wait_ns": wait, "timeslices": slices}
    maximum = rows[len(tids) + 1].split()
    if (
        len(maximum) != 2
        or (maximum[0] != "max" and not re.fullmatch(r"[0-9]{1,30}", maximum[0]))
        or not re.fullmatch(r"[0-9]{1,30}", maximum[1])
    ):
        raise ValueError("invalid cgroup CPU limit")
    stats: dict[str, int] = {}
    for row in rows[len(tids) + 2 :]:
        key, separator, value = row.partition(" ")
        if not separator or not re.fullmatch(r"[a-z_.]{1,50}", key) or key in stats:
            raise ValueError("invalid cgroup CPU counters")
        stats[key] = _numbers(value, 1)[0]
    if not stats:
        raise ValueError("missing cgroup CPU counters")
    return {
        "pid": int(pid),
        "process_cpu_ticks": ticks,
        "threads": threads,
        "cgroup": {"cpu.max": " ".join(maximum), "cpu.stat": stats},
    }


def _snapshot(namespace: str, pod: str, container: str, mode: str, pid: str) -> dict[str, Any]:
    if mode == "versions":
        command = [
            "find",
            pod_code.PACKAGES,
            "-maxdepth",
            "2",
            "-type",
            "f",
            "-path",
            "*.dist-info/METADATA",
            "-exec",
            "grep",
            "-m2",
            "-h",
            "-E",
            "^(Name|Version):",
            "{}",
            "+",
        ]
        return {"versions": _versions(_read(namespace, pod, container, command))}
    tids = _read(namespace, pod, container, ["ls", "-1", f"/proc/{pid}/task"]).rstrip("\n").split("\n")
    if (
        not tids
        or len(tids) > MAX_THREADS
        or len(set(tids)) != len(tids)
        or any(not IDENTIFIER.fullmatch(tid) for tid in tids)
    ):
        raise ValueError("invalid or oversized thread list")
    tids.sort(key=int)
    paths = [f"/proc/{pid}/stat", *(f"/proc/{pid}/task/{tid}/schedstat" for tid in tids)]
    paths.extend(["/sys/fs/cgroup/cpu.max", "/sys/fs/cgroup/cpu.stat"])
    return _threads(_read(namespace, pod, container, ["cat", *paths]), tids, pid)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agentihooks pod-read", description="Bounded native reads from service containers"
    )
    parser.add_argument("mode", choices=("versions", "threads"))
    parser.add_argument("--namespace", type=pod_code.matching(pod_code.NAME), default=pod_code.NAMESPACE)
    parser.add_argument("--pod", type=pod_code.matching(pod_code.NAME))
    parser.add_argument("--pid", type=pod_code.matching(IDENTIFIER.pattern), default="1")
    args = parser.parse_args(argv)
    try:
        containers = pod_code.containers(args.namespace, args.pod)
    except (ValueError, KeyError, TypeError):
        print("pod-read: unread: could not list service containers", file=sys.stderr)
        return 2
    if not containers:
        print("pod-read: no running container of an agentihooks image matched", file=sys.stderr)
        return 2
    unread = False
    for pod, container in containers:
        try:
            data = _snapshot(args.namespace, pod, container, args.mode, args.pid)
        except ValueError as error:
            print(f"pod-read: unread {pod}/{container}: {error}", file=sys.stderr)
            unread = True
            continue
        print(json.dumps({"pod": pod, "container": container, **data}, sort_keys=True))
    return 2 if unread else 0
