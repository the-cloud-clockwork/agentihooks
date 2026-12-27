"""Reads from the monitor pages of the message servers what each holds of every stream.

A stream without a leader answers no request, but every server still says on its own page what it holds itself and
what its raft group does. Only pages are read here: nothing is asked of a stream and nothing is changed.
"""

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))
PAGE_S = 5.0


@dataclass(frozen=True)
class Copy:
    """What one server holds of a stream. A copy that is `waiting` paused its raft group to fetch records from a
    leader: it never stands for election, though it still votes."""

    server: str
    messages: int
    first: int
    last: int
    paused: bool = False
    applied: int = 0
    committed: int = 0

    @property
    def waiting(self) -> bool:
        return self.paused and self.applied < self.committed


@dataclass(frozen=True)
class Stream:
    name: str
    account: str
    group: str
    wanted: int
    copies: tuple[Copy, ...]
    leader: str = ""
    late: tuple[str, ...] = ()

    @property
    def holders(self) -> tuple[str, ...]:
        return tuple(sorted(one.server for one in self.copies))


@dataclass(frozen=True)
class View:
    """One reading of every server: the streams by name, the server that leads the metadata, and the servers whose
    page did not answer."""

    streams: Mapping[str, Stream] = field(default_factory=dict)
    meta_leader: str = ""
    silent: tuple[str, ...] = ()


def page(monitor: str, path: str) -> Any:
    with DIRECT.open(f"{monitor}{path}", timeout=PAGE_S) as answer:
        return json.load(answer)


def of_server(monitor: str) -> tuple[str, dict[tuple[str, str], dict[str, Any]], dict[str, dict[str, Any]]]:
    """The metadata leader a server names, what it holds of each stream by account and name, and its raft groups."""
    held = page(monitor, "/jsz?accounts=true&streams=true&config=true")
    streams = {
        (account["name"], one["name"]): one
        for account in held.get("account_details") or []
        for one in account.get("stream_detail") or []
    }
    groups = dict[str, dict[str, Any]]()
    for account in {account for account, _ in streams}:
        found = page(monitor, f"/raftz?acc={urllib.parse.quote(account)}")
        groups |= found.get(account) or {}
    return (held.get("meta_cluster") or {}).get("leader", ""), streams, groups


def copy_of(server: str, held: dict[str, Any], groups: dict[str, dict[str, Any]]) -> Copy:
    state, group = held["state"], groups.get((held.get("cluster") or {}).get("raft_group", ""), {})
    return Copy(
        server,
        state["messages"],
        state["first_seq"],
        state["last_seq"],
        bool(group.get("paused")),
        int(group.get("applied", 0)),
        int(group.get("committed", 0)),
    )


def joined(
    readings: Mapping[str, tuple[str, dict[tuple[str, str], dict[str, Any]], dict[str, dict[str, Any]]]],
) -> View:
    """One view of what every answering server said. A stream is led when the server it names as leader says so
    itself; a copy is late when the leader says it is not current."""
    copies, said = dict[tuple[str, str], list[Copy]](), dict[tuple[str, str], dict[str, dict[str, Any]]]()
    for server, (_, streams, groups) in readings.items():
        for key, held in streams.items():
            copies.setdefault(key, []).append(copy_of(server, held, groups))
            said.setdefault(key, {})[server] = held
    found = dict[str, Stream]()
    for (account, name), holders in copies.items():
        by_server = said[(account, name)]
        leader = next(
            (server for server, held in by_server.items() if (held.get("cluster") or {}).get("leader") == server), ""
        )
        first = next(iter(by_server.values()))
        others = (by_server[leader].get("cluster") or {}).get("replicas") or [] if leader else []
        found[name] = Stream(
            name,
            account,
            (first.get("cluster") or {}).get("raft_group", ""),
            int((first.get("config") or {}).get("num_replicas", len(holders))),
            tuple(sorted(holders, key=lambda one: one.server)),
            leader,
            tuple(sorted(one["name"] for one in others if not one.get("current") or one.get("offline"))),
        )
    leaders = {leader for leader, _, _ in readings.values() if leader}
    return View(found, leaders.pop() if len(leaders) == 1 else "")


def read(monitors: Mapping[str, str]) -> View:
    """Read every server's pages; a server that does not answer is named silent and left out."""
    readings, silent = {}, []
    for server, monitor in monitors.items():
        try:
            readings[server] = of_server(monitor)
        except (OSError, ValueError, KeyError, urllib.error.URLError):
            silent.append(server)
    view = joined(readings)
    return View(view.streams, view.meta_leader, tuple(silent))
