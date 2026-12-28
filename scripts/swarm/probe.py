import json
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from scripts.swarm.store import SwarmError

if TYPE_CHECKING:
    from scripts.swarm.ledger_client import LedgerClient
    from scripts.swarm.store import RedisStore

HOUR_MS = 3_600_000
MINUTE_MS = 60_000
LEDGER_CHECKS = ("ledger_join", "ledger_write")
COUNTED = ("started", "failed")
UNKNOWN = "unknown"
WORKSTATION = "workstation"
ROOT = "root"
RELEASE = ["api", "repos/{owner}/{repo}/releases/latest"]


@dataclass(frozen=True)
class Thresholds:
    launch_window_ms: int = 6 * HOUR_MS
    launch_success_min: float = 0.9
    task_list_samples: int = 3
    task_list_reads_min: float = 12.0
    merge_stall_ms: int = HOUR_MS
    release_age_max_ms: int = 24 * HOUR_MS


THRESHOLDS = Thresholds()


@dataclass(frozen=True)
class Probe:
    name: str
    passed: bool
    measured: str

    def line(self) -> str:
        return f"{'pass' if self.passed else 'fail'}\t{self.name}\t{self.measured}"


def _named(names: list[str]) -> str:
    return f": {', '.join(names)}" if names else ""


def hives(records: list[dict[str, Any]], now_ms: int, inside: Mapping[str, str] | None = None) -> Probe:
    """One hive per server: a masters member counts in its hive, and a lost one fails the probe under its hive."""
    from scripts.hive import registry

    owner = inside or {}
    whole = [record for record in records if record["id"] not in owner]
    stale = [record["id"] for record in whole if not registry.live(record, now_ms)]
    lost = [
        f", lost masters member {record['name']} of hive {owner[record['id']]}"
        for record in records
        if record["id"] in owner and not registry.live(record, now_ms)
    ]
    return Probe(
        "every hive live",
        bool(whole) and not stale and not lost,
        f"{len(whole) - len(stale)} of {len(whole)} live{_named(stale)}{''.join(lost)}",
    )


def hive_joins(reports: dict[str, dict]) -> Probe:
    failed = [
        agent
        for agent, report in reports.items()
        if not all(report.get("checks", {}).get(check) is True for check in LEDGER_CHECKS)
    ]
    passed = len(reports) - len(failed)
    return Probe(
        "every hive agent joins and writes the ledger", not failed, f"{passed} of {len(reports)} passed{_named(failed)}"
    )


def placements(agents: list[dict[str, Any]], inside: Mapping[str, str] | None = None) -> dict[str, tuple[str, str]]:
    """The hive and harness of each agent, one on a masters member counted on its hive."""
    owner = inside or {}
    placed: dict[str, tuple[str, str]] = {}
    for agent in agents:
        where = agent.get("hive") or agent.get("runtime_target", {}).get("host_id") or WORKSTATION
        placed[agent["name"]] = (owner.get(where, where), agent.get("harness") or UNKNOWN)
    return placed


def launches(rows: list[dict], placed: dict, now_ms: int, limits: Thresholds) -> list[Probe]:
    started, total = Counter(), Counter()
    for row in rows:
        if row["state"] in COUNTED and now_ms - row["at"] <= limits.launch_window_ms:
            where = placed.get(row["agent"], (UNKNOWN, UNKNOWN))
            total[where] += 1
            started[where] += row["state"] == "started"
    hours = f"{limits.launch_window_ms / HOUR_MS:g}"
    if not total:
        return [Probe("launch success", True, f"no launches in the last {hours} hours")]
    return [
        Probe(
            f"launch success hive {hive} harness {harness}",
            started[(hive, harness)] / total[(hive, harness)] >= limits.launch_success_min,
            f"{started[(hive, harness)] / total[(hive, harness)]:.0%}, {started[(hive, harness)]} of "
            f"{total[(hive, harness)]} started in the last {hours} hours",
        )
        for hive, harness in sorted(total)
    ]


def task_list_reads(read: Callable[[], object], limits: Thresholds, clock: Callable[[], float]) -> Probe:
    started = clock()
    for _ in range(limits.task_list_samples):
        read()
    rate = limits.task_list_samples * 60 / (clock() - started)
    return Probe(
        "full task list reads per minute",
        rate >= limits.task_list_reads_min,
        f"{rate:.1f} per minute over {limits.task_list_samples} reads",
    )


def root_ceiling(redis: Any, now_ms: int, local: int) -> int:
    """The root hive's agent ceiling, or the swarm local limit when it has neither a cap nor a reading."""
    from scripts.hive import ceiling, headroom, registry

    record: Any = registry.show(redis, ROOT)
    top = ceiling.shown(record["max_agents"], headroom.read(redis, ROOT, now_ms))
    return local if top is None else top


def workstation(running: int, cap: int, local: int) -> Probe:
    return Probe(
        "workstation agents at or under the root cap",
        running <= cap,
        f"{running} running, root cap {cap}, swarm local limit {local}",
    )


def merge_queue(observed: dict, limits: Thresholds) -> Probe:
    if not observed["queue"]:
        return Probe("merge queue groups moving", True, "queue empty")
    if not observed["merged"]:
        return Probe("merge queue groups moving", False, f"{observed['queue']} queued, no merge observed")
    idle = observed["at"] - observed["merged"]
    return Probe(
        "merge queue groups moving",
        idle < limits.merge_stall_ms,
        f"{observed['queue']} queued, last merge {idle // MINUTE_MS} minutes ago",
    )


def release(published_ms: int, now_ms: int, limits: Thresholds) -> Probe:
    age = now_ms - published_ms
    return Probe("release age", age <= limits.release_age_max_ms, f"{age / HOUR_MS:.1f} hours")


def guarded(name: str, read: Callable[[], list[Probe]]) -> list[Probe]:
    try:
        return read()
    except Exception as exc:
        return [Probe(name, False, f"unread: {type(exc).__name__}: {exc}")]


def run(
    store: "RedisStore", slug: str, ledger: "LedgerClient", now_ms: int, limits: Thresholds = THRESHOLDS
) -> list[Probe]:
    from scripts.hive import fold, join_report, registry
    from scripts.swarm import local_slots
    from scripts.swarm.commands import hive_id
    from scripts.swarm.health import merge_stall
    from scripts.swarm.publish import local_repository

    config = store.config(slug)

    def repo():
        return local_repository(config.repo, config.repo)

    def registered() -> list[Probe]:
        records = registry.hives(store.redis)
        return [hives(records, now_ms, fold.owners(store.redis, records))]

    def joined() -> list[Probe]:
        placed = [
            agent
            for agent in store.agents(slug)
            if agent.hive not in ("", ROOT) and agent.state not in (*join_report.ENDED, local_slots.STARTING)
        ]
        return [hive_joins({agent.name: join_report.read(store.redis, agent) for agent in placed})]

    def launched() -> list[Probe]:
        history = [json.loads(raw) for raw in store.redis.lrange(store.key(slug, "history"), 0, -1)]
        agents = [*history, *(asdict(agent) for agent in store.agents(slug))]
        inside = fold.owners(store.redis, registry.hives(store.redis))
        return launches(store.launches(slug), placements(agents, inside), now_ms, limits)

    def room() -> list[Probe]:
        here = hive_id()
        if here != ROOT:
            raise SwarmError(f"counted only on the {ROOT} hive, this host is {here}")
        cap = root_ceiling(store.redis, now_ms, config.local_max_agents)
        return [workstation(local_slots.occupancy(store, ROOT)[0], cap, config.local_max_agents)]

    def released() -> list[Probe]:
        latest = merge_stall.request(str(repo()), RELEASE)
        return [release(merge_stall.timestamp(latest["published_at"]), now_ms, limits)]

    readers = (
        ("every hive live", registered),
        ("every hive agent joins and writes the ledger", joined),
        ("launch success", launched),
        (
            "full task list reads per minute",
            lambda: [task_list_reads(lambda: ledger.tasks(slug), limits, time.monotonic)],
        ),
        ("workstation agents at or under the root cap", room),
        ("merge queue groups moving", lambda: [merge_queue(merge_stall.observe(str(repo()), now_ms), limits)]),
        ("release age", released),
    )
    return [probe for name, read in readers for probe in guarded(name, read)]
