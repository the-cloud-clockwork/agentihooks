"""Which live processes of this host run agentihooks, and who holds a Redis connection, for a move of the records.

One JSON line for each process whose Python installation holds agentihooks, and for each other one that is connected to
Redis: its release and its Redis connections. A process older than the installation runs an earlier release, shown as
"before" that one. It sees this host's processes only, so it runs once on every host and in every pod. --server adds
the connections the swarm's Redis has, from every host. It prints no argument, and it cannot say whether a process has
the records switched on: that is in its environment, which holds logins and is not read. With --older-than it prints
only what stands in the way of a move that needs that release, and ends with 1 when there is any.
"""

import argparse
import json
import os
import socket
from collections import Counter
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from packaging.version import Version

from scripts.hive import placement

PROC = Path("/proc")
ESTABLISHED = "01"
PACKAGES = "/site-packages/"


def _started(process: Path) -> float:
    ticks = int((process / "stat").read_text().rpartition(")")[2].split()[19])
    booted = next(line for line in (PROC / "stat").read_text().splitlines() if line.startswith("btime"))
    return int(booted.split()[1]) + ticks / os.sysconf("SC_CLK_TCK")


def _installed(process: Path, program: str) -> Path | None:
    """The agentihooks installation of the Python a process runs, by its program or by a library it loaded."""
    root = f"{process}/root"
    folders: list[Path] = []
    if "/" in program:
        folders += Path(f"{root}{program}").parent.parent.glob("lib/python*/site-packages")
    loaded = (line.split(maxsplit=5)[-1] for line in (process / "maps").read_text().splitlines() if PACKAGES in line)
    folders += [Path(f"{root}{path.partition(PACKAGES)[0]}{PACKAGES}") for path in dict.fromkeys(loaded)]
    return next((found for folder in folders for found in folder.glob("agentihooks-*.dist-info")), None)


def _release(installed: Path, started: float) -> str:
    held = installed.name.removeprefix("agentihooks-").removesuffix(".dist-info")
    return held if started >= installed.stat().st_mtime else f"before {held}"


def _peer(address: str) -> tuple[str, int]:
    host, port = address.split(":")
    raw = b"".join(bytes.fromhex(host[at : at + 8])[::-1] for at in range(0, len(host), 8))
    return socket.inet_ntop(socket.AF_INET if len(raw) == 4 else socket.AF_INET6, raw), int(port, 16)


def _connections(process: Path, ports: set[int]) -> list[str]:
    held = {os.readlink(link) for link in (process / "fd").iterdir() if link.is_symlink()}
    found: list[str] = []
    for table in ("tcp", "tcp6"):
        path = process / "net" / table
        if not path.exists():
            continue
        for line in path.read_text().splitlines()[1:]:
            row = line.split()
            host, port = _peer(row[2])
            if row[3] == ESTABLISHED and port in ports and f"socket:[{row[9]}]" in held:
                found.append(f"{host}:{port}")
    return sorted(found)


def _runs(arguments: list[str], python: bool) -> str:
    """The module or the file a process runs, never another argument."""
    given = iter(arguments[1:] if python else arguments[:0])
    for argument in given:
        if argument == "-m":
            return next(given, "")
        if argument == "-c" or not argument.startswith("-"):
            return Path(argument).name
    return Path(arguments[0]).name


def _row(process: Path, ports: set[int]) -> dict[str, Any] | None:
    arguments = (process / "cmdline").read_bytes().decode(errors="replace").split("\0")[:-1]
    if not arguments:
        return None
    connections = _connections(process, ports)
    python = "python" in Path(os.readlink(process / "exe")).name
    installed = _installed(process, arguments[0]) if python else None
    if not (installed or connections):
        return None
    release = _release(installed, _started(process)) if installed else ""
    runs = _runs(arguments, python)
    return {"pid": int(process.name), "runs": runs, "release": release, "redis connections": connections}


def rows(ports: set[int]) -> Iterator[dict[str, Any]]:
    """The processes of this host, and last how many of them another user runs, so that nobody can tell."""
    hidden = 0
    for process in sorted(PROC.glob("[0-9]*"), key=lambda found: int(found.name)):
        try:
            found = _row(process, ports)
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            hidden += 1
            continue
        if found:
            yield found
    if hidden:
        yield {"processes not readable": hidden}


def on_the_server(client: Any) -> list[dict[str, Any]]:
    """The connections a Redis has, this one left out, counted by user, host and library."""
    own = str(client.client_id())
    found = Counter(
        (held["user"], held["addr"].rpartition(":")[0], f"{held.get('lib-name', '')} {held.get('lib-ver', '')}".strip())
        for held in client.client_list()
        if held["id"] != own
    )
    return [
        {"redis user": user, "from": host, "library": library, "connections": count}
        for (user, host, library), count in sorted(found.items())
    ]


def in_the_way(row: dict[str, Any], oldest: Version) -> bool:
    """Whether a row holds a Redis connection or proves no release from oldest on; a development build never does."""
    if "release" not in row or row["redis connections"]:
        return True
    held = placement.release(row["release"])
    return held is None or held < oldest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.inbox.live_processes", description=__doc__)
    parser.add_argument("--older-than", type=Version, help="the oldest release that is fine")
    parser.add_argument("--port", type=int, action="append", default=[], help="another port a Redis listens on")
    parser.add_argument("--server", action="store_true", help="ask the swarm's Redis for its connections as well")
    args = parser.parse_args(argv)
    store: Any = import_module("scripts.swarm.store")
    url: str = store.redis_url(os.environ)
    found = [*rows({6379, urlsplit(url).port or 6379, *args.port})]
    if args.server:
        client: Any = store.redis_client()
        found += on_the_server(getattr(client, "base", client))
    if args.older_than:
        found = [row for row in found if in_the_way(row, args.older_than)]
    for row in found:
        print(json.dumps(row))
    return 1 if args.older_than and found else 0


if __name__ == "__main__":
    raise SystemExit(main())
