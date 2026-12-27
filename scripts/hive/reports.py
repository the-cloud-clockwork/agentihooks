"""Each hive's report of the executions it runs, published every heartbeat and read by the controller for workers on
other hives; a hive that stopped beating has no report."""

import json
from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast

from scripts.hive import parts, pod_identity, registry
from scripts.hive.auth import HiveError
from scripts.swarm import agent_reads

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient
    from scripts.swarm.store import AgentRecord, RedisStore

LOST_MS = 10 * 60_000
STARTUP_MS = 6 * 60_000
GONE = ("finished", "ended", "awaiting-decision", "fenced")
HARNESS_UNKNOWN = "harness unknown"
JUDGED = ("names", "panes", "pane_ids", "process_namespace", "observed_at", "started_at")


def key(hive: str) -> str:
    return f"{registry.key(hive)}:executions"


def host(agent: "AgentRecord") -> str:
    from scripts.swarm.commands import hive_id

    target = agent.runtime_target.get("host_id") if agent.runtime_backend == "local" else ""
    return target if target and target != hive_id() else ""


def admitted(agent: "AgentRecord") -> str:
    """The hive hub admission named for an agent no hive has given a host target, or '' when that hive is this one."""
    from scripts.swarm.commands import hive_id

    hive = "" if agent.runtime_target else agent.hive
    return hive if hive and hive != hive_id() else ""


def workspace_host(agent: "AgentRecord") -> str:
    """The hive that publishes an agent's work folder: its host target, else the hive on its record, which a hub
    admission and a session a hive started itself carry; '' when that hive is this one."""
    from scripts.swarm.commands import hive_id

    hive = agent.runtime_target.get("host_id") or agent.hive
    return hive if hive and hive != hive_id() else ""


def census(
    readings: Mapping[str, Mapping[str, Any] | None], agents: "Iterable[AgentRecord]"
) -> dict[str, dict[str, int]]:
    """How many agents each hive has, by harness: every open session its headroom reading names, in a swarm or not, and
    each triggered agent no reading names yet, under HARNESS_UNKNOWN while its record holds no harness. A hive with no
    fresh reading has its triggered agents only. One entry per hive of ``readings``, and per other hive an agent runs
    on."""
    from scripts.swarm.commands import hive_id

    found: dict[str, dict[str, list[str]]] = {hive: (read or {}).get("sessions", {}) for hive, read in readings.items()}
    counted = {hive: {harness: len(names) for harness, names in open_.items()} for hive, open_ in found.items()}
    named = {name for open_ in found.values() for names in open_.values() for name in names}
    for agent in agents:
        if agent.state in GONE or agent.name in named:
            continue
        counts = counted.setdefault(agent.hive or host(agent) or hive_id(), {})
        kind = agent.harness or HARNESS_UNKNOWN
        counts[kind] = counts.get(kind, 0) + 1
    return counted


def sessions_on(store: "RedisStore", hive: str, reading: Mapping[str, Any] | None) -> int:
    """Every agent on ``hive``, a swarm with no readable list counted by the open sessions the reading names."""
    from scripts.swarm import agent_lists

    return sessions_among(agent_lists.everywhere(store.slugs(), store.agents).agents, hive, reading)


def sessions_among(agents: "Iterable[AgentRecord]", hive: str, reading: Mapping[str, Any] | None) -> int:
    placed = [agent if agent.hive or agent.runtime_target else replace(agent, hive=hive) for agent in agents]
    return sum(census({hive: reading}, placed)[hive].values())


def slot_sessions(redis: "StoreClient", hive: str) -> dict[str, Any] | None:
    """The sessions ``hive`` reports for each account slot, None when its report cannot be read."""
    from scripts.swarm import agent_lists

    report, readable = agent_lists.processes(redis, hive)
    return (report or {}) if readable else None


def pane_key(agent: "AgentRecord") -> str:
    remote = host(agent)
    place = f"{remote}/{agent.member}" if agent.member and pod_identity.enabled() else remote
    return f"{place}/{agent.pane_id}" if remote else agent.pane_id


def joined(found: Mapping[str, parts.Part | None]) -> parts.Part:
    """The report of a hive from the parts of its live pods, None for one that reported nothing yet. What tells whether
    an agent is gone stays apart per pod under ``pods``; an execution two pods report is read from the newer part."""
    told = {pod: part for pod, part in found.items() if part is not None}
    ordered = sorted(told.values(), key=lambda part: part["observed_at"])
    whole: parts.Part = {"names": sorted({name for part in ordered for name in part["names"]})}
    for field in ("panes", "executions", "admitted"):
        whole[field] = {name: row for part in ordered for name, row in part.get(field, {}).items()}
    for field in ("observed_at", "started_at"):
        whole[field] = min(part[field] for part in ordered)
    if all(isinstance(part.get("pane_ids"), list) for part in ordered):
        whole["pane_ids"] = sorted({pane for part in ordered for pane in part["pane_ids"]})
    whole["pods"] = {pod: {field: part[field] for field in JUDGED if field in part} for pod, part in told.items()}
    whole["silent"] = sorted(found.keys() - told.keys())
    return whole


def pods(report: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Each pod's own part of a joined report; none in the report of a hive with one pod or while the switch is off."""
    return (report or {}).get("pods", {}) if pod_identity.enabled() else {}


def judged(report: dict[str, Any] | None, agent: "AgentRecord") -> dict[str, Any] | None:
    """The report ``agent`` is judged by: the part of the pod its record names. None while that pod is live and has
    reported nothing, an empty part once its own lapsed. An agent that names no pod is judged by all of them, and by
    none while a live one is silent. A report that tells no pods apart comes from a pod with the switch off, which knows
    nothing of an agent of another pod."""
    told = pods(report)
    if report is None or not told:
        other = report and pod_identity.enabled() and agent.member and agent.name not in report.get("names", [])
        return None if other else report
    if not agent.member:
        return None if report["silent"] and agent.name not in report["names"] else report
    if agent.member in told:
        return {**report, **told[agent.member]}
    if agent.member in report["silent"]:
        return None
    at = report["observed_at"]
    return {"names": [], "panes": {}, "pane_ids": [], "executions": {}, "observed_at": at, "started_at": at}


def unlisted(report: dict[str, Any], agent: "AgentRecord", launched: int) -> bool:
    """True when ``report`` no longer names ``agent`` while it names others or its pod started after ``launched``."""
    found: object = report.get("names")
    if not isinstance(found, list):
        return False
    names = cast("list[object]", found)
    return agent.name not in names and (bool(names) or report.get("started_at", 0) > launched)


class Reports:
    def __init__(self, redis: "StoreClient") -> None:
        self.redis = redis

    def read(self, hive: str) -> dict[str, Any] | None:
        raw = agent_reads.get(self.redis, key(hive))
        return json.loads(raw) if raw else None

    def live(self) -> dict[str, dict]:
        return {hive: report for hive in registry.hive_state.index(self.redis) if (report := self.read(hive))}

    def execution(self, agent: "AgentRecord") -> dict | None:
        report = self.read(host(agent))
        if report is None:
            return None
        found = report["executions"].get(agent.execution_id, {})
        return found if found.get("generation") == agent.generation else {}

    def admitted_pane(self, agent: "AgentRecord") -> dict[str, Any]:
        """The pane the hive that runs hub admitted ``agent`` reports for its execution and generation, else empty."""
        report = self.read(admitted(agent)) or {}
        found: dict[str, Any] = report.get("admitted", {}).get(agent.execution_id, {})
        return found["pane"] if found.get("generation") == agent.generation else {}

    def admitted_binding(self, agent: "AgentRecord") -> dict[str, Any] | None:
        """The binding the hive that runs hub admitted ``agent`` reports for its execution and generation, else None."""
        report = self.read(admitted(agent)) or {}
        found: dict[str, Any] = report.get("admitted", {}).get(agent.execution_id, {})
        return found.get("binding") if found.get("generation") == agent.generation else None

    def gone(self, agent: "AgentRecord") -> bool:
        report = judged(self.read(host(agent)), agent)
        if report is None:
            return False
        launched = agent.launched_at or agent.started_at
        observed = report.get("observed_at", 0)
        if observed < launched:
            return False
        if report.get("started_at", 0) > launched:
            return True
        names = report.get("names")
        if isinstance(names, list) and names and agent.name not in names and observed - launched >= STARTUP_MS:
            return True
        panes = report.get("pane_ids")
        if not isinstance(panes, list):
            return False
        namespace = report.get("process_namespace")
        recorded = agent.runtime_target.get("process_namespace")
        if namespace and recorded and namespace != recorded:
            return True
        return bool(agent.pane_id) and agent.pane_id not in panes

    def leaves_out(self, agent: "AgentRecord", after: int) -> bool:
        """True when the hive ``agent`` names reported at or past ``after`` and names others but not it."""
        report = judged(self.read(agent.runtime_target.get("host_id") or agent.hive), agent)
        if report is None or report["observed_at"] < after:
            return False
        return bool(report["names"]) and agent.name not in report["names"]

    def vanished(self, agent: "AgentRecord", now_ms: int) -> bool:
        """True past startup when the beating hive that admitted ``agent`` no longer lists it, while it lists others
        or its pod started after the launch, or when that hive left the hive index without a live heartbeat."""
        raw = agent_reads.get(self.redis, key(agent.hive)) if agent.hive else None
        launched = agent.launched_at or agent.started_at
        if not agent.hive or not launched or now_ms - launched < STARTUP_MS:
            return False
        if not raw:
            return self._unlisted(agent.hive, now_ms)
        report = judged(json.loads(cast(str, raw)), agent)
        return report is not None and unlisted(report, agent, launched)

    def _unlisted(self, hive: str, now_ms: int) -> bool:
        """True when ``hive`` is out of the hive index and its record is gone or no longer beating."""
        if hive in registry.hive_state.index(self.redis):  # pyright: ignore[reportUnknownMemberType]
            return False
        try:
            record = registry.show(self.redis, hive)
        except HiveError:
            return False
        return record is None or not registry.live(record, now_ms)

    def lost(self, agent: "AgentRecord", now_ms: int, after_ms: int) -> bool:
        hive = host(agent)
        if not hive or self.read(hive) is not None:
            return False
        try:
            record = registry.show(self.redis, hive)
        except HiveError:
            return False
        return record is not None and 0 < record["heartbeat_at"] < now_ms - after_ms

    def removed(self, agent: "AgentRecord", now_ms: int) -> bool:
        hive = host(agent)
        if agent.state != "finished" or not hive:
            return False
        since_key = f"{registry.key(hive)}:removed-since:{agent.execution_id}:{agent.generation}"
        try:
            record = registry.show(self.redis, hive)
        except HiveError:
            self.redis.delete(since_key)
            return False
        if (
            hive in registry.hive_state.index(self.redis)
            or self.read(hive) is not None
            or (record is not None and registry.live(record, now_ms))
        ):
            self.redis.delete(since_key)
            return False
        self.redis.set(since_key, str(now_ms), nx=True)
        return now_ms - int(self.redis.get(since_key)) >= registry.LIVE_MS

    def names(self) -> set[str]:
        return {name for report in self.live().values() for name in report["names"]}

    def holder(self, name: str) -> str:
        return next((hive for hive, report in self.live().items() if name in report["names"]), "")

    def executions_of(self, hive: str, name: str) -> list[str]:
        """Each execution the hive reports under the name, as its execution id and generation, sorted."""
        raw = self.redis.get(key(hive))
        if not raw:
            return []
        executions: dict[str, dict[str, object]] = json.loads(raw)["executions"]
        return sorted(
            f"{execution}:{entry['generation']}" for execution, entry in executions.items() if entry["name"] == name
        )

    def conversations(self) -> dict[str, str]:
        """Each reported conversation by its hive and pane, and by its pod between them where the pods report apart."""
        return {
            f"{place}/{pane}": conversation
            for hive, report in self.live().items()
            for place, part in ((hive, report), *((f"{hive}/{pod}", part) for pod, part in pods(report).items()))
            for pane, conversation in part["panes"].items()
        }
