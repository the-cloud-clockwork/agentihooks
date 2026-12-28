"""Reads from the monitor pages of the message servers what each holds of every stream.

A stream without a leader answers no request, but every server still says on its own page what it holds itself and
what its raft group does. Only pages are read here: nothing is asked of a stream and nothing is changed.
"""

import json
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))
PAGE_S = 5.0

Said = dict[str, Any]
Reading = tuple[str, dict[tuple[str, str], Said], dict[str, Said]]


@dataclass(frozen=True)
class Copy:
    """What one server holds of a stream. A copy that is `waiting` paused its raft group to fetch records from a
    leader: it never stands for election, though it still votes. `peers` are the other servers its group counts."""

    server: str
    messages: int
    first: int
    last: int
    paused: bool = False
    applied: int = 0
    committed: int = 0
    peers: tuple[str, ...] = ()

    @property
    def waiting(self) -> bool:
        return self.paused and self.applied < self.committed


@dataclass(frozen=True)
class Stream:
    name: str
    account: str
    wanted: int
    copies: tuple[Copy, ...]
    leader: str = ""
    late: tuple[str, ...] = ()
    history: bool = False
    settings: Mapping[str, Any] = field(default_factory=dict[str, Any], compare=False, repr=False)

    @property
    def holders(self) -> tuple[str, ...]:
        return tuple(sorted(one.server for one in self.copies))


@dataclass(frozen=True)
class View:
    """One reading of every server: the streams by name, the server that leads the metadata, the servers whose
    page did not answer, and the names that two accounts hold, which are no stream of the view."""

    streams: Mapping[str, Stream] = field(default_factory=dict[str, Stream])
    meta_leader: str = ""
    silent: tuple[str, ...] = ()
    twice: tuple[str, ...] = ()


def page(monitor: str, path: str) -> Said:
    with DIRECT.open(f"{monitor}{path}", timeout=PAGE_S) as answer:
        found: Said = json.load(answer)
    return found


def group_of(held: Said) -> Said:
    found: Said = held.get("cluster") or {}
    return found


def of_server(monitor: str) -> Reading:
    """The metadata leader a server names, what it holds of each stream by account and name, and its raft groups."""
    held = page(monitor, "/jsz?accounts=true&streams=true&config=true")
    accounts: list[Said] = held.get("account_details") or []
    streams = dict[tuple[str, str], Said]()
    for account in accounts:
        details: list[Said] = account.get("stream_detail") or []
        for one in details:
            streams[(str(account["name"]), str(one["name"]))] = one
    groups = dict[str, Said]()
    for name in sorted({account for account, _ in streams}):
        found: dict[str, Said] = page(monitor, f"/raftz?acc={urllib.parse.quote(name)}").get(name) or {}
        groups |= found
    meta: Said = held.get("meta_cluster") or {}
    return str(meta.get("leader", "")), streams, groups


def copy_of(server: str, held: Said, groups: Mapping[str, Said]) -> Copy:
    state: Said = held["state"]
    group = groups.get(str(group_of(held).get("raft_group", "")), {})
    peers: Mapping[str, Said] = group.get("peers") or {}
    return Copy(
        server,
        int(state["messages"]),
        int(state["first_seq"]),
        int(state["last_seq"]),
        bool(group.get("paused")),
        int(group.get("applied", 0)),
        int(group.get("committed", 0)),
        tuple(sorted(str(one.get("name", "")) for one in peers.values())),
    )


def stream_of(account: str, name: str, holders: list[Copy], said: Mapping[str, Said]) -> Stream:
    """One stream as the servers that hold it describe it. It is led when the server it names as leader says so
    itself; a copy is late when the leader says it is not current."""
    leader = next((server for server, held in said.items() if group_of(held).get("leader") == server), "")
    first = next(iter(said.values()))
    others: list[Said] = (group_of(said[leader]).get("replicas") or []) if leader else []
    config: Said = first.get("config") or {}
    return Stream(
        name,
        account,
        int(config.get("num_replicas", len(holders))),
        tuple(sorted(holders, key=lambda one: one.server)),
        leader,
        tuple(sorted(str(one["name"]) for one in others if not one.get("current") or one.get("offline"))),
        config.get("max_msgs_per_subject") != 1,
        config,
    )


def joined(readings: Mapping[str, Reading]) -> View:
    """One view of what every answering server said."""
    copies, said = dict[tuple[str, str], list[Copy]](), dict[tuple[str, str], dict[str, Said]]()
    for server, (_, streams, groups) in readings.items():
        for key, held in streams.items():
            copies.setdefault(key, []).append(copy_of(server, held, groups))
            said.setdefault(key, {})[server] = held
    accounts = Counter(name for _, name in copies)
    found = {
        name: stream_of(account, name, holders, said[(account, name)])
        for (account, name), holders in copies.items()
        if accounts[name] == 1
    }
    leaders = {leader for leader, _, _ in readings.values() if leader}
    twice = tuple(sorted(name for name, held in accounts.items() if held > 1))
    return View(found, leaders.pop() if len(leaders) == 1 else "", twice=twice)


def read(monitors: Mapping[str, str]) -> View:
    """Read every server's pages; a server that does not answer is named silent and left out."""
    readings, silent = dict[str, Reading](), list[str]()
    for server, monitor in monitors.items():
        try:
            readings[server] = of_server(monitor)
        except (OSError, ValueError, KeyError, urllib.error.URLError):
            silent.append(server)
    return replace(joined(readings), silent=tuple(silent))


def clocks(monitors: Mapping[str, str], here: Callable[[], datetime] = lambda: datetime.now(UTC)) -> dict[str, float]:
    """The seconds each server's clock stands ahead of this machine's, below zero when it is behind, read from the
    hour the server names on its own page; a server that does not answer or names no hour is left out."""
    found = dict[str, float]()
    for server, monitor in monitors.items():
        try:
            said = datetime.fromisoformat(str(page(monitor, "/varz")["now"]))
        except (OSError, ValueError, KeyError, urllib.error.URLError):
            continue
        found[server] = round((said - here()).total_seconds(), 1)
    return found
