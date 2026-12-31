import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from scripts import seat_priority as p
from scripts.hive import account_slots, headroom
from scripts.hive import admission as hive_admission
from scripts.inbox.store import DuplicateItem, InboxStore
from scripts.swarm import idle, preempt
from scripts.swarm.execution import TERMINAL_STATES
from scripts.swarm.store import AgentRecord, RedisStore

REF = "seat-priority-handover"


@dataclass(frozen=True)
class Candidate:
    slug: str
    agent: AgentRecord
    since: int

    @property
    def rank(self) -> int:
        return p.Request(self.agent.name, self.agent.lane, self.agent.profile).rank


def _matches(resource: str, wait: p.Wait, candidate: Candidate) -> bool:
    agent = candidate.agent
    machine = agent.hive or "root"
    if wait.request.hive and wait.request.hive != machine:
        return False
    if resource.startswith(("hive:", "slots:")):
        return resource.split(":", 1)[1] == machine
    if resource.startswith("swarm:"):
        return resource == f"swarm:{candidate.slug}"
    return resource == f"account:{account_slots.key(agent.harness, agent.account)}"


def _full(
    store: RedisStore,
    resource: str,
    wait: p.Wait,
    candidate: Candidate,
    rows: dict[str, list[AgentRecord]],
    bucket: Callable[[], Any],
    now: int,
) -> bool:
    kind, target = resource.split(":", 1)
    agents = [agent for group in rows.values() for agent in group if agent.state not in TERMINAL_STATES]
    if kind == "hive":
        reading = cast(Any, headroom).read(store.redis, target, now)
        room = hive_admission.physical_room(store.redis, target, rows, reading)
        if room is not None:
            return room < 1
    if kind in ("hive", "slots"):
        agents = [agent for agent in agents if (agent.hive or "root") == target]
        if kind == "slots":
            agents = [agent for agent in agents if p.of_agent(agent.lane, agent.profile) not in ("master", "slave")]
        return wait.limit is not None and len(agents) >= wait.limit
    if kind == "swarm":
        cap = store.config(target).max_agents
        return bool(cap) and len([agent for agent in rows[target] if agent.state not in TERMINAL_STATES]) >= cap
    if kind == "account":
        entry = bucket().get(target)
        if entry is None:
            return False
        value = json.loads(entry.value)
        caps = [row["cap"] for row in value.get("hives", {}).values() if row["expires_ms"] > now]
        if not caps or min(caps) <= 0:
            return False
        slot = {"harness": candidate.agent.harness, "account": candidate.agent.account, "cap": min(caps)}
        return not account_slots.seat_free(value, slot, now)
    return False


def _candidates(store: RedisStore, rows: dict[str, list[AgentRecord]], now: int) -> list[Candidate]:
    found: list[Candidate] = []
    for slug, agents in rows.items():
        if store.config(slug).state != "running":
            continue
        names = [agent.name for agent in agents]
        waits = idle.waits(store.redis, slug, names)
        since = store.redis.hgetall(store.key(slug, "state-since"))
        asked = store.redis.hgetall(store.key(slug, preempt.VICTIMS))
        for agent in agents:
            if agent.state in TERMINAL_STATES or not agent.execution_id or agent.name in asked:
                continue
            wait = waits[agent.name]
            if wait is not None and wait["at"] <= now < wait["until"]:
                found.append(Candidate(slug, agent, int(wait["at"])))
            elif agent.idle_ticks or agent.state == "idle":
                found.append(Candidate(slug, agent, int(since.get(agent.name) or agent.started_at)))
    return sorted(found, key=lambda row: (-row.rank, row.since, row.agent.name))


def _ask(store: RedisStore, slug: str, wait: p.Wait, candidate: Candidate) -> None:
    agent = candidate.agent
    identity = hashlib.sha256(
        f"{wait.request.identity}:{wait.since}:{agent.execution_id}:{agent.generation}".encode()
    ).hexdigest()[:12]
    store.redis.hset(store.key(candidate.slug, preempt.VICTIMS), agent.name, wait.request.member)
    kind = p.of_agent(wait.request.lane, wait.request.profile)
    text = (
        f"A {kind} is waiting for your place. Push your branch, write a Handoff v2 with the handoff skill, "
        f"then run agentihooks swarm {candidate.slug} handoff <doc> --reason operator and stop. "
        "Keep your work and running processes intact until the pushed handoff is accepted."
    )
    try:
        InboxStore(store.redis).send(
            "swarm",
            agent.name,
            text,
            ref=f"{REF}:{wait.request.identity}",
            task=agent.task,
            item_id=identity,
        )
    except DuplicateItem:
        pass
    store.redis.hset(store.key(slug, "seat-priority-handover"), wait.request.identity, agent.execution_id)


@dataclass(frozen=True)
class Selection:
    store: RedisStore
    rows: dict[str, list[AgentRecord]]
    bucket: Callable[[], Any]
    now: int
    safe: Callable[[str, AgentRecord], bool]
    guard: Callable[[], bool]

    def choose(self, resource: str, wait: p.Wait, candidates: list[Candidate], used: set[str]) -> Candidate | None:
        for candidate in candidates:
            if candidate.rank <= wait.request.rank or candidate.agent.execution_id in used:
                continue
            if not _matches(resource, wait, candidate) or not _full(
                self.store, resource, wait, candidate, self.rows, self.bucket, self.now
            ):
                continue
            if not self.safe(candidate.slug, candidate.agent) or not self.guard():
                continue
            current = next(
                (agent for agent in self.store.agents(candidate.slug) if agent.name == candidate.agent.name), None
            )
            if current == candidate.agent:
                return candidate
        return None


def recover(
    store: RedisStore,
    slugs: list[str],
    pending: list[tuple[str, p.Wait]],
    now: int,
    bucket: Callable[[], Any],
    guard: Callable[[], bool],
    safe: Callable[[str, AgentRecord], bool],
) -> None:
    high = [(resource, wait) for resource, wait in pending if wait.request.rank < 2]
    if not high:
        for slug in slugs:
            key = store.key(slug, "seat-priority-handover")
            if store.redis.exists(key):
                store.redis.delete(key)
        return
    rows = {slug: store.agents(slug) for slug in slugs}
    occupied = {
        identity
        for slug, agents in rows.items()
        for agent in agents
        if agent.state not in TERMINAL_STATES
        for identity in (f"{slug}/{agent.task}", f"{slug}/{agent.execution_id}")
    }
    candidates = _candidates(store, rows, now)
    active = {agent.execution_id for agents in rows.values() for agent in agents if agent.state not in TERMINAL_STATES}
    asked = {slug: store.redis.hgetall(store.key(slug, "seat-priority-handover")) for slug in slugs}
    for slug in slugs:
        wanted = {wait.request.identity for _, wait in high if wait.request.member.startswith(f"{slug}/")}
        for owner in set(asked[slug]) - wanted:
            store.redis.hdel(store.key(slug, "seat-priority-handover"), owner)
    selection = Selection(store, rows, bucket, now, safe, guard)
    used: set[str] = set()
    for resource, wait in sorted(high, key=lambda row: (row[1].request.rank, row[1].since, row[0])):
        slug = wait.request.member.split("/", 1)[0]
        if slug not in rows or store.config(slug).state != "running" or not guard():
            continue
        if {wait.request.identity, wait.request.member} & occupied or asked[slug].get(wait.request.identity) in active:
            continue
        candidate = selection.choose(resource, wait, candidates, used)
        if candidate is not None:
            _ask(store, slug, wait, candidate)
            asked[slug][wait.request.identity] = candidate.agent.execution_id
            used.add(candidate.agent.execution_id)
