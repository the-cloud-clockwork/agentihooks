"""The launch check: within a minute of launch every agent has joined the ledger in its seat, runs its assigned
profile, hooks, model and effort, sits on its package base role and carries a parsed swarm name."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from hooks.context import profile_chain
from scripts.hive import join_report
from scripts.swarm import agent_reads, hash_pages, live_binding, naming
from scripts.swarm.execution import TERMINAL_STATES
from scripts.swarm.health.findings import Finding
from scripts.swarm.store import AgentRecord, RedisStore

DEADLINE_MS = 60 * 1000
REPORT_KEEP_MS = 24 * 60 * 60_000
REPORT_BATCH = 100
_SHOWN = ContextVar[Sequence[AgentRecord] | None]("launch-report-agents", default=None)
STAMP = ".agentihooks-render.json"
HOST_OVERLAYS = "host_overlays"
HUB = "hub"
SETTINGS = ("hooks", "model", "effort")
WORDS = {
    "joined": "joining the ledger and holding its seat",
    "late": "joining the ledger within a minute of its session start",
    "observation": "an available process observation",
    "profile": "its profile",
    "settings": "its hooks, model and effort",
    "base": "its role on the package base role",
    "overlay": "every overlay its profile declares",
    "name": "its name",
    "canary": "its mounted profile canary",
}
REPORT_ONLY = frozenset({"late", *(f"hive_{name}" for name in join_report.OPTIONAL)})
SPARED_AT_WORK = REPORT_ONLY | {f"hive_{name}" for name in join_report.STORE_CHECKS}
OUTCOMES = {
    "relaunch": "It is being retired and relaunched once.",
    "spent": "Its one automatic relaunch is spent; operator action is required.",
    "report": "This is reported only; the master keeps running.",
    "retired": "The failed hive agent was retired.",
}


@dataclass(frozen=True)
class Miss:
    agent: AgentRecord
    found: dict
    relaunch: bool


def begin(store: RedisStore, slug: str, agent: AgentRecord, at: int, relaunch: bool = True, owner: str = "") -> None:
    entry = {"task": agent.task, "at": at, "relaunch": relaunch, **({"owner": owner} if owner else {})}
    store.redis.hset(store.key(slug, "launch-checks"), agent.name, json.dumps(entry))


def pending(store: RedisStore, slug: str) -> dict[str, dict]:
    return {
        name: json.loads(raw) for name, raw in hash_pages.fields(store.redis, store.key(slug, "launch-checks")).items()
    }


def forget(store: RedisStore, slug: str, name: str) -> None:
    store.redis.hdel(store.key(slug, "launch-checks"), name)


def chain(home) -> list[str]:
    try:
        stamp = json.loads((Path(home) / STAMP).read_text())
        rendered = stamp["render"] if "render" in stamp else stamp
        return [str(name) for name in rendered["chain"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def bundled(profile: str) -> bool:
    roots = profile_chain.bundle_roots(profile_chain.read_state())
    return bool(profile and any((root / "profiles" / profile).is_dir() for _kind, root in roots))


def declared(profile: str, overlays: Sequence[str] = ()) -> list[str]:
    from scripts.profiles import render

    return list(dict.fromkeys([*render.declared(profile), *overlays]))


def expected(agent: AgentRecord) -> list[str]:
    host = agent.profile_decision.get(HOST_OVERLAYS)
    return declared(agent.profile, agent.overlays) if host is None else list(host)


def joined_at(agent: AgentRecord, doc: dict) -> int | None:
    meta = doc.get("_meta", {})
    current = meta.get("members", {}).get(agent.name, {}).get("joined_at")
    recorded = [e["at"] for e in meta.get("events", []) if e.get("kind") == "joined" and e.get("by") == agent.name]
    recorded.extend(meta.get("join_history", {}).get(agent.name, []))
    if current is not None:
        recorded.append(current)
    return min((at for at in recorded if at >= launched_at(agent)), default=None)


def launched_at(agent: AgentRecord) -> int:
    return agent.launched_at or agent.started_at


def session_started_at(agent: AgentRecord) -> int:
    return max(launched_at(agent), agent.launch_timings.get("harness_at", launched_at(agent)))


def _joined(store, agent, doc, started_at):
    joined = joined_at(agent, doc)
    seated = bool(agent.seat) and store.seats.seat_of(agent.name) == agent.seat
    if joined is not None and joined - started_at <= DEADLINE_MS and seated:
        return {}
    actual = {
        "joined_after_ms": None if joined is None else joined - started_at,
        "seat": store.seats.seat_of(agent.name),
    }
    field = "late" if joined is not None and seated else "joined"
    return {field: {"expected": {"joined_within_ms": DEADLINE_MS, "seat": agent.seat}, "actual": actual}}


def _process(agent, facts):
    differences = live_binding.compare(agent, facts)
    found = {}
    if "profile" in differences:
        found["profile"] = {"expected": agent.profile, "actual": facts.get("profile")}
    if any(key in differences for key in SETTINGS):
        expected = {**live_binding.assignment(agent), "hooks": True}
        found["settings"] = {
            "expected": {key: expected[key] for key in SETTINGS},
            "actual": {key: facts.get(key) for key in SETTINGS},
        }
    return found


def _base(agent, facts, on_bundle):
    rendered = facts.get("overlays") or []
    found = [name for name in facts.get("chain") or [] if name not in rendered]
    ends = bool(found) and found[-1] == agent.profile
    if ends and (not on_bundle or any(name.startswith(profile_chain.PACKAGE_PREFIX) for name in found[:-1])):
        return {}
    base = f"{profile_chain.PACKAGE_PREFIX}<role>, " if on_bundle else ""
    return {"base": {"expected": f"{base}{agent.profile}", "actual": found}}


def _overlays(facts, declared):
    rendered = facts.get("overlays") or []
    if all(name in rendered for name in declared):
        return {}
    return {"overlay": {"expected": declared, "actual": rendered}}


def _name(store, slug, agent):
    parsed = naming.parse(agent.name)
    code = store.config(slug).code
    if parsed and parsed.lane == agent.lane and parsed.code == code:
        return {}
    return {"name": {"expected": f"{naming.TYPES[agent.lane]}@{code}-<number>", "actual": agent.name}}


def hive_misses(store: RedisStore, agent: AgentRecord) -> dict:
    """The misses a hive agent's session join report names, or a missing report when the hive sent none."""
    report = join_report.read(store.redis, agent)
    if not report:
        return {"hive_join": {"expected": "session join report", "actual": "missing"}}
    return {
        f"hive_{name}": {
            "expected": "available",
            "actual": "missing",
            **({"reason": miss["reason"]} if "reason" in miss else {}),
        }
        for name, miss in join_report.graded(report)["misses"].items()
    }


def misses(
    store: RedisStore, slug: str, agent: AgentRecord, facts: dict, doc: dict, on_bundle: bool, declared: list[str]
) -> dict:
    from scripts.hive import reports
    from scripts.swarm.commands import hive_id

    if agent.hive and agent.hive != hive_id() or reports.host(agent):
        return hive_misses(store, agent)
    found = _joined(store, agent, doc, session_started_at(agent))
    if not facts or facts.get("process", True) is not True:
        found["observation"] = {"expected": "available process observation", "actual": "unavailable"}
    else:
        found.update({**_process(agent, facts), **_base(agent, facts, on_bundle), **_overlays(facts, declared)})
    return {**found, **_name(store, slug, agent)}


def canary(store: RedisStore, slug: str, agent: AgentRecord) -> tuple[AgentRecord, dict]:
    from scripts.profiles import binding

    validation = agent.profile_decision.get("validation", {})
    if validation.get("state") != "pending":
        return agent, {}
    try:
        result = binding.confirm(Path(validation["report"]), agent.profile, agent.harness, validation["account"])
    except (OSError, ValueError, KeyError) as exc:
        return agent, {"canary": {"expected": "validated", "actual": str(exc)}}
    if not result:
        return agent, {"canary": {"expected": "validated", "actual": "pending"}}
    confirmed = replace(
        agent,
        account=agent.account or result["account"],
        launch_timings={"harness_at": int(result["validated_at"] * 1000), **agent.launch_timings},
        profile_decision={**agent.profile_decision, "validation": result},
    )
    store.put_agent(slug, confirmed)
    return confirmed, {}


def due(agent: AgentRecord, found: dict, now_ms: int) -> bool:
    from scripts.init_agent import CANARY_TIMEOUT_S

    deadline = DEADLINE_MS
    if found.get("canary", {}).get("actual") == "pending":
        waited = agent.profile_decision.get("validation", {}).get("deadline_ms", DEADLINE_MS)
        deadline = max(int(CANARY_TIMEOUT_S[agent.harness] * 1000), waited)
    return now_ms - session_started_at(agent) >= deadline


def record(
    store: RedisStore,
    slug: str,
    agent: AgentRecord,
    found: dict[str, Any],
    at: int,
    elapsed_ms: int,
    held: bool = False,
) -> dict[str, Any]:
    report = {
        "agent": agent.name,
        "task": agent.task,
        "at": at,
        "elapsed_ms": elapsed_ms,
        "state": "passed" if not found else "reported" if set(found) <= REPORT_ONLY else "failed",
        "misses": found,
        "held": held,
    }
    pipe = store.redis.pipeline()
    pipe.hset(store.key(slug, "launch-check-reports"), agent.task, json.dumps(report))
    unbound = store.key(slug, "launch-check-unbound")
    if store.agents_named(slug, [agent.name]):
        pipe.srem(unbound, agent.task)
    else:
        pipe.sadd(unbound, agent.task)
    pipe.execute()
    return report


def report(store: RedisStore, slug: str, task: str) -> dict[str, Any]:
    raw = store.redis.hget(store.key(slug, "launch-check-reports"), task)
    return json.loads(raw) if raw else {}


def cleanup(store: RedisStore, slug: str, at: int) -> list[str]:
    key = store.key(slug, "launch-check-reports")
    progress = store.key(slug, "launch-check-reports-cursor")
    scan = getattr(store.redis, "hash_page", store.redis.hscan)
    cursor, rows = scan(key, int(store.redis.get(progress) or 0), count=REPORT_BATCH)
    live = {agent.task for agent in store.agents(slug) if agent.state not in TERMINAL_STATES}
    gone = {}
    for task, raw in rows.items():
        found = json.loads(raw)
        expired = not found.get("held") and at - found["at"] >= REPORT_KEEP_MS
        if found["task"] not in live or expired:
            gone[task] = raw

    def remove(pipe: Any) -> int:
        current = pipe.hmget(key, list(gone))
        names = [name for name, raw in zip(gone, current, strict=True) if raw == gone[name]]
        pipe.multi()
        if names:
            pipe.hdel(key, *names)
            pipe.srem(store.key(slug, "launch-check-unbound"), *names)
        return len(names)

    removed = store.redis.transaction(remove, key, value_from_callable=True) if gone else 0
    store.redis.set(progress, cursor)
    return [f"collected {removed} launch check reports"] if removed else []


@contextmanager
def showing(agents: Sequence[AgentRecord]) -> Iterator[None]:
    token = _SHOWN.set(agents)
    try:
        yield
    finally:
        _SHOWN.reset(token)


def reports(store: RedisStore, slug: str, agents: Sequence[AgentRecord] | None = None) -> list[dict[str, Any]]:
    tasks = None if agents is None else sorted({agent.task for agent in agents})
    if tasks is not None:
        registered = {agent.task for agent in store.agents(slug)}
        unbound = set(store.redis.smembers(store.key(slug, "launch-check-unbound"))) - registered
        tasks = sorted(set(tasks) | unbound)

    def read() -> list[dict[str, Any]]:
        key = store.key(slug, "launch-check-reports")
        held = hash_pages.fields(store.redis, key) if tasks is None else hash_pages.picked(store.redis, key, tasks)
        return [json.loads(raw) for raw in held.values()]

    kind = "launch-check-reports" if tasks is None else f"launch-check-reports:{json.dumps(tasks)}"
    return agent_reads.shared(store.redis, slug, read, kind)


def judged(store: RedisStore, slug: str, agents: Sequence[AgentRecord]) -> set[str]:
    tasks = [agent.task for agent in agents]
    held = hash_pages.picked(store.redis, store.key(slug, "launch-check-reports"), tasks).values()
    reports = (json.loads(raw) for raw in held)
    return set(pending(store, slug)) | {found["agent"] for found in reports if found.get("held")}


def relaunched(store: RedisStore, slug: str, task: str) -> bool:
    return bool(store.redis.sismember(store.key(slug, "launch-check-relaunched"), task))


def mark_relaunched(store: RedisStore, slug: str, task: str) -> None:
    store.redis.sadd(store.key(slug, "launch-check-relaunched"), task)


def clear_relaunched(store: RedisStore, slug: str, task: str) -> None:
    store.redis.srem(store.key(slug, "launch-check-relaunched"), task)


def told(found: dict, outcome: str) -> str:
    fields = ", ".join(WORDS.get(field, field.removeprefix("hive_").replace("_", " ")) for field in found)
    return f"The master failed its launch check within a minute on {fields}. {OUTCOMES[outcome]}"


def findings(store: RedisStore, slug: str, agents: Sequence[AgentRecord] | None = None) -> list[Finding]:
    groups: dict[str, dict] = {}
    selected = _SHOWN.get()
    for found in sorted(
        reports(store, slug, agents if selected is None else selected), key=lambda report: report["at"], reverse=True
    ):
        for field, values in found["misses"].items():
            if field in REPORT_ONLY:
                continue
            observed = _observed(values)
            error_key = [
                re.sub(r"\d+", "#", observed.replace(found["agent"], "")),
                values.get("reason", {}).get("status"),
            ]
            hour = time.strftime("%Y%m%dT%H", time.gmtime(found["at"] / 1000))
            subject = f"{field}/{hour}-{hashlib.sha256(json.dumps(error_key).encode()).hexdigest()[:8]}"
            group = groups.setdefault(subject, {"field": field, "observed": observed, "agents": []})
            group["agents"].append(found["agent"])
    return [
        Finding(
            "launch check",
            subject,
            f"{', '.join(sorted(group['agents']))} failed the launch check on {group['field']}",
            (f"agents {', '.join(sorted(group['agents']))}", group["observed"]),
            "a launch must pass within sixty seconds",
            1,
        )
        for subject, group in groups.items()
    ]


def _observed(values: dict) -> str:
    observed = f"expected {values['expected']}; observed {values['actual']}"
    if reason := values.get("reason"):
        return f"{observed} ({' '.join(str(reason[key]) for key in ('error', 'status', 'message') if reason[key])})"
    return observed
