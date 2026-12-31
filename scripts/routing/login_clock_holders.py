import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts import master_claude_login as login
from scripts import terminate_agent
from scripts.hive import machine, owned_machines, registry
from scripts.swarm import agent_lists, naming, seat_classes
from scripts.swarm import store as swarm_store


@dataclass(frozen=True)
class Snapshot:
    protected: dict[int, str]
    readers: dict[int, tuple[str, ...]]
    slugs: tuple[str, ...]


def _local(named: dict[int, str]) -> tuple[dict[int, str], dict[int, tuple[str, ...]]]:
    protected: dict[int, str] = {}
    readers: dict[int, tuple[str, ...]] = {}
    for number in named:
        owners = login.holders(login.root(number))
        if masters := [owner for owner in owners if naming.master_lane(owner) or naming.lane_of(owner) == "master"]:
            protected[number] = ", ".join(sorted(masters))
    used = login.readers()
    homes = {str(login.home(number)): number for number in named}
    for session in terminate_agent.sessions():
        if session.target != "claude":
            continue
        environ = terminate_agent.read_environ(
            session.process.pid, (*login.SELECTORS, "AGENTIHOOKS_AGENT_NAME", "AGENTIHOOKS_PROFILE")
        )
        if environ is None:
            protected.update(dict.fromkeys(named, "local session environment unreadable"))
            continue
        config, store, actor, profile = environ
        home = config or store
        if home not in homes:
            continue
        number = homes[home]
        if naming.master_lane(session.name) or naming.master_lane(actor) or profile in ("master", "slave"):
            protected[number] = session.name
        paths = list((Path(home) / "projects").glob(f"*/{session.session_id}.jsonl")) if session.session_id else []
        transcript = str(paths[0]) if len(paths) == 1 else ""
        readers[number] = (*readers.get(number, ()), transcript)
    for number in used:
        if number in named and number not in readers:
            readers[number] = ("",)
    return protected, readers


def _agents(store: Any, named: dict[int, str], slugs: tuple[str, ...]) -> dict[int, str]:
    protected: dict[int, str] = {}
    for slug in slugs:
        for agent in store.agents(slug):
            if agent.state in agent_lists.ENDED:
                continue
            if not seat_classes.on_login(store, slug, agent):
                continue
            if agent.route_kind != "master-login" and agent.harness != "claude":
                continue
            for number, account in named.items():
                if not agent.account or account == agent.account:
                    protected[number] = f"{agent.name} on {agent.hive or 'local machine'}"
    return protected


def _machines(redis: Any, named: dict[int, str], readers: dict[int, tuple[str, ...]]) -> dict[int, str]:
    protected: dict[int, str] = {}
    known: set[str] = set()
    now = int(time.time() * 1000)
    for hive in registry.hives(redis):
        identity = str(hive["id"])
        known.update(str(hive[key]) for key in ("id", "name", "machine", "hostname") if hive.get(key))
        report, readable = agent_lists.processes(redis, identity)
        if not registry.live(hive, now) or not readable or report is None:
            protected.update(dict.fromkeys(named, f"machine {identity} unreadable"))
            continue
        for number, account in named.items():
            if report.get(f"claude:{account}", 0) or report.get(f"interactive:claude:{account}", 0):
                readers[number] = (*readers.get(number, ()), "")
    if owned_machines.names(redis) - set(machine.removed(redis)) - known:
        protected.update(dict.fromkeys(named, "machine inventory unreadable"))
    return protected


def snapshot() -> Snapshot:
    named = login.logins()
    if not named:
        return Snapshot({}, {}, ())
    protected: dict[int, str] = {}
    readers: dict[int, tuple[str, ...]] = {}
    slugs: tuple[str, ...] = ()
    try:
        protected, readers = _local(named)
        store = swarm_store.connect(os.environ)
        slugs = tuple(store.slugs())
        protected.update(_agents(store, named, slugs))
        protected.update(_machines(store.redis, named, readers))
    except owned_machines.HubOlder as exc:
        protected.update(dict.fromkeys(named, str(exc)))
    except Exception:
        protected.update(dict.fromkeys(named, "machine or agent list unreadable"))
    return Snapshot(protected, readers, slugs)
