import json
from collections.abc import Callable
from copy import copy
from dataclasses import asdict, replace
from typing import TYPE_CHECKING, Any, cast

from scripts.events.bus import Bus
from scripts.events.envelope import Envelope
from scripts.hive.launch import release as release_slot
from scripts.hive.orders import DONE, RESUME_DEADLINE_MS, RESUME_HELD_MS, CommandOrder, Orders
from scripts.hub import exit_holds
from scripts.hub.registry import Reactor
from scripts.inbox.record_step import step
from scripts.swarm import dead_resume, deliberate_exit
from scripts.swarm.dead_resume import FRESH_NOTICE, RESUME_TEXT
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.resume import RECOVERY_ATTEMPTS
from scripts.swarm.store import AgentRecord, RedisStore, SwarmError, connect

if TYPE_CHECKING:
    from scripts.inbox.record_client import StorePipeline
    from scripts.inbox.record_store import Commands

UNANSWERED = "resume order unanswered"
FOLLOWS = "follows_resume"


def release_claim(client: Any, key: str, holder: str) -> Any:
    """Drop a claim while holder still holds it; on a pipeline the answer comes from its execute."""

    def body(commands: "Commands") -> int:
        return commands.delete(key) if commands.get(key) == holder else 0

    return step(client, body, (key,))


class Lifecycle:
    def __init__(
        self,
        bus: Bus,
        store: RedisStore | None = None,
        ledger: LedgerClient | None = None,
        release: Callable[[RedisStore, str, AgentRecord], None] = release_slot,
    ):
        self.bus = bus
        self.store = store
        self.ledger = ledger or LedgerClient(service=True)
        self.release = release

    def reactor(self) -> Reactor:
        return Reactor("lifecycle", "swarm.*.execution.exited", self.handle, singleton=True)

    def handle(self, event: Envelope) -> None:
        if event.type != "execution.exited" or event.entity != "execution":
            return
        claims = self.bus.for_swarm(event.swarm).state("spoke-work")
        key = event.data.get("claim_key")
        if not key:
            return
        entry = claims.get(key)
        if entry is None:
            return
        value = json.loads(entry.value)
        if value.get("claim_revision", entry.revision) != event.data["claim_revision"]:
            return
        if value["state"] not in {"launching", "started", "exiting"}:
            return
        self.store = self.store or connect()
        try:
            agent = self.store.execution_registry.get(event.swarm, event.key)
        except SwarmError:
            return
        if (agent.execution_id, agent.generation, agent.task, agent.name) != (
            event.key,
            event.version,
            event.data["task"],
            event.data["name"],
        ) or self._record_hold(event, agent, claims, key, value, entry.revision):
            return
        revision = entry.revision
        if value["state"] != "exiting":
            value = {
                **value,
                "state": "exiting",
                "claim_revision": event.data["claim_revision"],
                "execution": event.key,
                "generation": event.version,
                "returned": False,
            }
            revision = claims.update(key, json.dumps(value).encode(), revision)
        if (value["execution"], value["generation"]) != (event.key, event.version):
            return
        if not value["returned"]:
            self._refund(event.swarm, agent)
            if not self.store.drop_agent(
                event.swarm, agent.name, expected=agent, before=lambda pipe: self._return(pipe, event, agent)
            ):
                return
            value = {**value, "returned": True}
            revision = claims.update(key, json.dumps(value).encode(), revision)
        self._settle(event, agent)
        claims.update(key, json.dumps({**value, "state": "exited"}).encode(), revision)

    def follow(self, start: Envelope, agent: AgentRecord, now: int) -> None:
        """Handle at ``now`` the exit of the execution ``start`` began while its resume order still names the launch
        and pane ``agent`` records. Such an exit only reads that order's answer and deadline, it never orders a resume
        itself; an agent its hive has moved to a new pane is left as it is."""
        entry = self.bus.for_swarm(start.swarm).state("spoke-work").get(start.data["claim_key"])
        pending = json.loads(entry.value).get("resume") if entry else None
        if not pending or (pending["launched_at"], pending["pane_id"]) != (agent.launched_at, agent.pane_id):
            return
        data = {**start.data, FOLLOWS: True}
        self.handle(
            replace(start, id=f"exited:{start.id}", type="execution.exited", time=now, cause=start.id, data=data)
        )

    def _record_hold(
        self, event: Envelope, agent: AgentRecord, claims: Any, key: Any, value: dict[str, Any], revision: int
    ) -> bool:
        """Record the check holding ``agent``'s exit in the swarm's exit holds and return whether one holds it: the held
        checks first, then a started claim's resume, each asked once."""
        from scripts.hub import lease

        check = self._held(event.swarm, agent, value) or (
            self._resumed(event, agent, claims, key, value, revision) if value["state"] == "started" else ""
        )
        exit_holds.note(self.store, event.swarm, agent, check, lease.wall_ms())
        return bool(check)

    def _held(self, slug: str, agent: AgentRecord, value: dict[str, Any]) -> str:
        """The check holding ``agent`` before its slot returned: a pending outage resume, or an outage the tick shared,
        named with its kinds; empty while neither holds it.

        A shared outage never holds a finished agent, one whose task is done or one whose exit was deliberate.
        """
        from scripts.hub import lease
        from scripts.swarm import deliberate_exit, outage, resume

        store = cast(RedisStore, self.store)
        if value.get("returned"):
            return ""
        if resume.recovery_pending(store, slug, agent):
            return "outage resume pending"
        shared = [] if agent.state == "finished" else outage.shared_open(store, slug, lease.wall_ms())
        if not shared:
            return ""
        row: dict[str, Any] = cast(Any, self.ledger).task(slug, agent.task) or {}
        if row.get("done") or row.get("state") == "done" or deliberate_exit.recorded(store, slug, agent.name):
            return ""
        return f"open {', '.join(sorted(record['kind'] for record in shared))} outage"

    def _resumed(self, event: Envelope, agent: AgentRecord, claims: Any, key: Any, value: Any, revision: int) -> str:
        """Order the agent's hive to reopen its own conversation in its seat, at most RECOVERY_ATTEMPTS times per
        execution and only while it holds its claim, claim generation and seat; the check holding the exit while that
        resume is ordered and unanswered, answered done or newer than the exit, empty when the exit goes on to drop the
        agent and reopen its task."""
        record: Any = agent
        envelope: Any = event
        held: Any = self.store
        target: dict[str, Any] = record.runtime_target
        data: dict[str, Any] = envelope.data
        store: RedisStore = held
        hive: str = agent.hive or target.get("host_id") or ""
        if not hive or data.get("reason"):
            return ""
        if deliberate_exit.recorded(store, event.swarm, agent.name):
            return ""
        orders, pending = Orders(held.redis), value.get("resume")
        if pending and (pending["launched_at"], pending["pane_id"]) == (agent.launched_at, agent.pane_id):
            sent = CommandOrder(**pending["order"])
            ack, waited = orders.command(hive, sent), event.time - pending["ordered_at"]
            if ack is None and waited >= RESUME_DEADLINE_MS:
                ack = orders.abandoned(hive, sent.id, forced=waited >= RESUME_DEADLINE_MS + RESUME_HELD_MS)
            if ack is None:
                return UNANSWERED
            if ack.status == DONE:
                return "resume order done"
            ledger: Any = self.ledger
            ledger.notify(event.swarm, FRESH_NOTICE.format(name=agent.name, reason=f"resume failed: {ack.failure}"))
            return ""
        if pending and (event.time < agent.launched_at or data.get(FOLLOWS)):
            return "exit predates its resume"
        attempts: int = value.get("resumes", 0)
        if attempts >= RECOVERY_ATTEMPTS or not self._owned(event, agent):
            return ""
        order = CommandOrder(
            f"resume:{agent.execution_id}:{agent.generation}:{attempts + 1}",
            "resume",
            event.swarm,
            agent.name,
            agent.execution_id,
            agent.generation,
            RESUME_TEXT,
            agent.launched_at,
            agent.pane_id,
        )
        resume = {
            "order": asdict(order),
            "launched_at": agent.launched_at,
            "pane_id": agent.pane_id,
            "ordered_at": event.time,
        }
        claims.update(key, json.dumps({**value, "resumes": attempts + 1, "resume": resume}).encode(), revision)
        orders.command(hive, order)
        return UNANSWERED

    def _owned(self, event: Envelope, agent: AgentRecord) -> bool:
        """Whether the dead agent may reopen: the swarm runs, its task row still names it at the exit's claim
        generation and the legacy dead resume gate holds."""
        held: Any = self.store
        store: RedisStore = held
        ledger: Any = self.ledger
        envelope: Any = event
        data: dict[str, Any] = envelope.data
        row: dict[str, Any] = ledger.task(event.swarm, agent.task) or {}
        return (
            store.config(event.swarm).state not in {"stopped", "stopping"}
            and row.get("claim_generation", 0) == data["task_generation"]
            and dead_resume.resumable(store, event.swarm, agent, ledger)
        )

    def _refund(self, slug: str, agent: AgentRecord) -> None:
        from scripts.swarm import tick

        row = self.ledger.task(slug, agent.task) or {}
        rows = {dep: self.ledger.task(slug, dep) or {} for dep in row.get("parked_on") or []}
        tick._refund_parked(slug, self.store, {**rows, agent.task: row}, agent)

    def _return(self, pipe: "StorePipeline", event: Envelope, agent: AgentRecord) -> None:
        store = copy(cast(RedisStore, self.store))
        store.redis = pipe
        deliberate_exit.take(store, event.swarm, agent.name)
        self.release(store, event.swarm, agent)
        if not self.store.authority_held(event.swarm, agent.task):
            release_claim(pipe, store.key(event.swarm, "claim", agent.task), agent.name)

    def _settle(self, event: Envelope, agent: AgentRecord) -> None:
        row = self.ledger.task(event.swarm, agent.task)
        if not row or row["state"] not in {"claimed", "pr"} or row.get("claimed_by") != agent.name:
            return
        if row.get("awaiting") == "merge" or row.get("claim_generation", 0) != event.data["task_generation"]:
            return
        fields = {"state": "done"} if row.get("done") else {"state": "open", "claimed_by": ""}
        ledger: Any = self.ledger
        live: dict[str, Any] = (
            ledger.update_task(
                event.swarm,
                agent.task,
                fields,
                if_state=("claimed", "pr"),
                if_match={"claimed_by": agent.name, "claim_generation": event.data["task_generation"]},
            )
            or {}
        )
        if live.get("state") == "open" and agent.seat:
            held: Any = self.store
            store: RedisStore = held
            store.keep_seat(event.swarm, agent.task, agent.seat)
