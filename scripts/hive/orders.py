import hashlib
import json
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING, Any

from scripts import mcp_daemon, serena_router_daemon
from scripts.hive import dispatch, launch_steps, parts, placement, pod_identity, pod_owner, pod_room, registry
from scripts.scheduler.process_interval import Interval
from scripts.swarm import expert_lineage, launch_check, lease, model_pick, overlays, prompt, reaper
from scripts.swarm.execution import relaunched_at
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm_ledger import ledger_workspace
from scripts.swarm_v2.runtime.base import Outcome, Recovery, SpawnRequest, Status
from scripts.swarm_v2.runtime.process import launch_target, reopened_process

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient
    from scripts.swarm.tick import Placed
    from scripts.swarm_v2.runtime.local import LocalHerdrRuntime

RECEIPT_SECONDS = 86400
RESUME_RUN_SECONDS = 120
RESUME_RENEW_SECONDS = 30
RESUME_RUNS = 3
RESUME_DEADLINE_MS = 300_000
RESUME_HELD_MS = RESUME_RUNS * RESUME_RUN_SECONDS * 1000
ABANDONED = "its hive never answered"


@dataclass(frozen=True)
class Start:
    """A start the controller places on a hive, which claims it from the hub."""

    slug: str
    execution_id: str
    generation: int
    profile: str
    lane: str
    task: str
    slot: str
    harness: str
    route_kind: str
    prompt_ref: str
    epoch: int
    expires_at: int
    hive: str = ""


@dataclass(frozen=True)
class Ack:
    status: str
    target: dict
    failure: str = ""
    execution: dict[str, Any] = field(default_factory=dict)
    work_state: dict[str, Any] = field(default_factory=dict)

    def encode(self) -> str:
        fields = asdict(self)
        if not self.execution:
            del fields["execution"]
        if not self.work_state:
            del fields["work_state"]
        return json.dumps(fields)


@dataclass(frozen=True)
class CommandOrder:
    id: str
    action: str
    slug: str = ""
    name: str = ""
    execution_id: str = ""
    generation: int = 0
    text: str = ""
    launched_at: int = 0
    pane_id: str = ""

    def encode(self) -> str:
        """The order as JSON, leaving out the judged launch and pane while unset so a hive on an older release still
        parses every order that carries neither."""
        fields = asdict(self)
        for name in ("launched_at", "pane_id"):
            if not fields[name]:
                del fields[name]
        return json.dumps(fields)


def answer(redis: Any, receipt: str, ack: "Ack") -> None:
    """Store a command order's acknowledgement unless one is already stored, so a late answer never overwrites it."""
    redis.hsetnx(receipt, "ack", ack.encode())
    redis.expire(receipt, RECEIPT_SECONDS)


DONE, FAILED = "done", "failed"
REFUSED = Ack(FAILED, {}, "refused")
FOREIGN = Ack(FAILED, {}, "identity")
UNKNOWN_ACTION = Ack(FAILED, {}, "unknown_action")
COMMAND_BATCH = 32
COMMAND_LIVE_MS = registry.LIVE_MS
EXPIRED = Ack(FAILED, {}, "expired")
RECORDED = Ack(FAILED, {}, "recorded")
SENT = {"sent": "1"}
OPENING, DIGEST, SEEDS = prompt.CARRIED, "hive_opening_digest", "hive_seeds"
ORIGIN = "hive_origin"
RESTARTED = "restarted"
STALE_EPOCH = "stale_epoch"
POD = uuid.uuid4().hex
POD_SECONDS = 45
ACK_MARGIN_MS = 30000


def build_opening(request: SpawnRequest) -> str:
    """Built where the ledger is, naming the work folder below whichever home the hive runs it in."""
    config, task = request.config, {"harness": "claude", **request.task}
    if task.get("workspace"):
        task["workspace"] = ledger_workspace.portable(config.slug, task["id"])
    role = config.lanes.get(request.lane, {}).get("role")
    return prompt.build(config.slug, config.repo, request.lane, request.name, task, role=role, autonomy=config.autonomy)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def carried(slug: str, task: dict, text: str) -> dict:
    sent = ledger_workspace.seeds(slug, task["id"]) if task.get("workspace") else {}
    return {**task, OPENING: text, DIGEST: digest(text), SEEDS: sent}


class Orders:
    def __init__(self, redis: "StoreClient") -> None:
        self.store = RedisStore(redis)
        self.redis = redis

    def receipt(self, order: Start) -> str:
        return self.launch_receipt(order.hive, order.slug, order.execution_id, order.generation)

    def launch_receipt(self, hive: str, slug: str, execution_id: str, generation: int) -> str:
        return f"{registry.key(hive)}:launch-orders:{slug}:{execution_id}:{generation}"

    def pod(self, hive: str, pod: str) -> str:
        return f"{registry.key(hive)}:pod:{pod}"

    def ack(self, order: Start) -> Ack | None:
        raw = self.redis.hget(self.receipt(order), "ack")
        return Ack(**json.loads(raw)) if raw else None

    def left(self, order: Start, now: int) -> bool:
        """Whether this pod leaves a launch nobody began to a sibling pod that can take it, up to its answer margin."""
        if order.expires_at - ACK_MARGIN_MS <= now or self.redis.hget(self.receipt(order), "started") is not None:
            return False
        return pod_room.sibling_takes(self.redis, order.hive, order)

    def finish(self, start: Start, ack: Ack) -> None:
        redis: Any = self.redis
        redis.hsetnx(self.receipt(start), "ack", ack.encode())

    def commands(self, hive: str) -> str:
        return f"{registry.key(hive)}:commands"

    def command_receipt(self, hive: str, order_id: str) -> str:
        return f"{registry.key(hive)}:command:{order_id}"

    def command_ack(self, hive: str, order_id: str) -> Ack | None:
        """The hive's answer to a command order, None until it answers."""
        raw = self.redis.hget(self.command_receipt(hive, order_id), "ack")
        return Ack(**json.loads(raw)) if raw else None

    def command(self, hive: str, order: CommandOrder) -> Ack | None:
        from scripts.storage.errors import Changed

        receipt = self.command_receipt(hive, order.id)
        raw = self.redis.hget(receipt, "ack")
        if raw:
            return Ack(**json.loads(raw))
        with self.redis.pipeline() as pipe:
            try:
                pipe.watch(receipt)
                if pipe.hexists(receipt, "sent"):
                    return None
                pipe.multi()
                pipe.hset(receipt, mapping=SENT)
                pipe.expire(receipt, RECEIPT_SECONDS)
                pipe.xadd(self.commands(hive), {"order": order.encode()})
                pipe.execute()
            except Changed:
                return None
        return None

    def abandoned(self, hive: str, order_id: str, forced: bool = False) -> Ack | None:
        """Close an unanswered resume order for the hub and return its stored answer, the hive's own when one landed
        first. None while a process of the hive runs the order, unless ``forced``: the hub takes the order's running
        marker, so no process of the hive is recording a reopened pane and none starts, before the task goes to a
        fresh agent."""
        receipt = self.command_receipt(hive, order_id)
        redis: Any = self.redis
        running = f"{receipt}:running"
        if forced:
            redis.set(running, ABANDONED, ex=RESUME_RUN_SECONDS)
        elif not redis.set(running, ABANDONED, nx=True, ex=RESUME_RUN_SECONDS) and redis.get(running) != ABANDONED:
            return None
        answer(redis, receipt, Ack(FAILED, {}, ABANDONED))
        return self.command_ack(hive, order_id)

    def forget(self, hive: str, order_id: str) -> None:
        self.redis.delete(self.command_receipt(hive, order_id))


def resolved_master_login(order: Start, account: str, placement: str, decision: dict) -> bool:
    """Whether a start ordered on a claude ai login landed on a stored one its hive resolved itself, as a master and a
    class on a login slot do. A slave stays on the login its order names."""
    validation = decision.get("validation", {})
    return (
        order.route_kind == "master-login"
        and order.lane != SLAVE
        and order.harness == "claude"
        and bool(account)
        and placement in (("forced", "fallback") if order.lane == MASTER else ("forced",))
        and isinstance(validation, dict)
        and validation.get("account") == account
    )


class Consumer:
    def __init__(self, redis: "StoreClient", hive: str, runtime: "LocalHerdrRuntime", pod: str = POD) -> None:
        self.store = RedisStore(redis)
        self.orders = Orders(redis)
        self.hive, self.runtime, self.pod = hive, runtime, pod
        self.offbeat: Callable[[CommandOrder], None] = self._spawn_resume

    @classmethod
    def local(cls, redis: "StoreClient", hive: str) -> "Consumer":
        from scripts.swarm.runtime import worker_runtime
        from scripts.swarm_v2.runtime.local import LocalHerdrRuntime

        return cls(redis, hive, LocalHerdrRuntime(worker_runtime()))

    def poll_commands(self) -> int:
        stream = self.orders.commands(self.hive)
        entries = self.store.redis.xrange(stream, count=None if pod_identity.enabled() else COMMAND_BATCH)
        for item, fields in entries:
            try:
                order = CommandOrder(**json.loads(fields["order"]))
            except (KeyError, TypeError, ValueError):
                self.store.redis.xdel(stream, item)
                continue
            if self._siblings(order, int(item.partition("-")[0])):
                continue
            receipt = self.orders.command_receipt(self.hive, order.id)
            redis: Any = self.orders.redis
            if order.action == "resume" and not redis.hexists(receipt, "ack"):
                self._start_resume(order, receipt)
                continue
            with self.store.redis.pipeline() as pipe:
                if not self.store.redis.hexists(receipt, "ack"):
                    try:
                        ack = self.command(order, int(item.partition("-")[0]))
                    except Exception as exc:
                        ack = Ack(FAILED, {}, f"error: {type(exc).__name__}")
                    pipe.hset(receipt, "ack", ack.encode())
                    pipe.expire(receipt, RECEIPT_SECONDS)
                pipe.xdel(stream, item)
                pipe.execute()
        return len(entries)

    def _siblings(self, order: CommandOrder, sent_at: int) -> bool:
        """Whether an order stays on the stream for a live sibling pod that owns the agent it names. An agent no record
        places belongs to the pod that finds it, and to any pod once the order is past its live window; an order for an
        execution no record knows is answered by the first pod that reads it."""
        if not pod_identity.enabled():
            return False
        store: Any = self.store
        slug, targets, pod = order.slug or store.names.slug_of(order.name), _targets(order), ""
        if targets:
            execution = targets[-1].partition(":")[0]
            agent = store.execution_or_none(slug, execution) if slug else None
            if agent is None:
                return False
            launch = self.orders.launch_receipt(self.hive, slug, execution, agent.generation)
            raw = store.redis.hget(launch, "ack")
            pod = agent.member or (pod_identity.named(json.loads(raw).get("execution", {})) if raw else "")
        if not pod and self._expired(sent_at):
            return False
        return pod_owner.elsewhere(store.redis, self.hive, pod, self.runtime, order.name)

    def _start_resume(self, order: CommandOrder, receipt: str) -> None:
        """Start a process for an unanswered resume order unless one holds its running marker; after RESUME_RUNS
        starts that never answered, or when its process cannot start, answer it failed so the hub hands the task to a
        fresh agent."""
        redis: Any = self.orders.redis
        if not redis.set(f"{receipt}:running", "1", nx=True, ex=RESUME_RUN_SECONDS):
            return
        if redis.hincrby(receipt, "runs") > RESUME_RUNS:
            answer(redis, receipt, Ack(FAILED, {"host_id": self.hive}, "resume never answered"))
            return
        redis.expire(receipt, RECEIPT_SECONDS)
        try:
            self.offbeat(order)
        except Exception as exc:
            answer(redis, receipt, Ack(FAILED, {"host_id": self.hive}, f"error: {type(exc).__name__}"))

    def sync_workspaces(self, ttl: int) -> None:
        """Publishes the work folder of each worker task whose latest execution runs here: the hive its host target
        names, else the hive on its record, which a hub admission and a session the hive started itself both carry. A pod
        publishes only the folders of its own agents, so an older copy in its home never replaces its sibling's."""
        redis: Any = self.store.redis

        def runs(agent: AgentRecord) -> bool:
            return pod_owner.runs(redis, self.hive, agent.member, lambda: pod_owner.here(self.runtime, agent.name))

        everyone: dict[str, list[AgentRecord]] = {slug: self.store.agents(slug) for slug in self.store.slugs()}
        mine = {
            slug: [
                agent
                for agent in agents
                if agent.execution_id
                and agent.lane != MASTER
                and (agent.runtime_target.get("host_id") or agent.hive) == self.hive
                and runs(agent)
            ]
            for slug, agents in everyone.items()
        }
        hosted = [
            (slug, task)
            for slug, agents in everyone.items()
            for task, agent in ledger_workspace.latest(agents).items()
            if agent in mine[slug]
        ]

        def shared(key: str, copy: parts.Part) -> parts.Part:
            return parts.joined(redis, self.hive, key, copy, ledger_workspace.lines)

        ledger_workspace.sync(redis, self.hive, hosted, ttl, shared)
        for slug, agents in mine.items():
            live = [agent for agent in agents if agent.state not in ledger_workspace.ENDED]
            self._bring_flags(slug, {agent.name: agent.task for agent in live})
            self._clean_gates(slug)

    def _bring_flags(self, slug: str, tasks: dict[str, str]) -> None:
        """Copy the quiet flags of the agents this machine runs to its own gate files; a store or a home that refuses
        costs the flags, never the beat."""
        from scripts.gates import quiet
        from scripts.storage.errors import StoreError

        try:
            quiet.deliver(self.store.redis, slug, tasks, int(time.time() * 1000))
        except (OSError, StoreError) as exc:
            print(f"hive quiet flags of {slug} not kept ({exc}); retrying next beat", file=sys.stderr)

    def _clean_gates(self, slug: str) -> None:
        """Remove the counting gates' files nobody reads again from this machine; a ledger or a home that refuses costs
        the pass, never the beat."""
        from scripts.gates import spent_files
        from scripts.swarm_ledger.ledger import Unauthenticated

        try:
            spent_files.clean(slug, time.time())
        except (OSError, SwarmError, Unauthenticated) as exc:
            print(f"gate files of {slug} not cleaned ({exc}); retrying in five minutes", file=sys.stderr)

    def _expired(self, sent_at: int | None) -> bool:
        if sent_at is None:
            return False
        seconds, micros = self.store.redis.time()
        return seconds * 1000 + micros // 1000 - sent_at > COMMAND_LIVE_MS

    def _reap_name(self, order: CommandOrder, sent_at: int | None) -> Ack:
        from scripts.swarm.execution import TERMINAL_STATES

        name = order.name
        if targets := _targets(order):
            return self._reap_targets(order, targets, sent_at)
        with self.store.redis.pipeline(transaction=False) as pipe:
            for slug in self.store.slugs():
                pipe.hget(self.store.key(slug, "agents"), name)
            rows = pipe.execute()
        if self._expired(sent_at):
            return EXPIRED
        if any(raw and json.loads(raw).get("state") not in TERMINAL_STATES for raw in rows):
            return RECORDED
        return _done(self.runtime.herdr.reap_name(name))

    def _reap_targets(self, order: CommandOrder, identities: list[str], sent_at: int | None) -> Ack:
        from scripts.swarm.execution import TERMINAL_STATES

        slug = order.slug or self.store.names.slug_of(order.name)
        if not slug:
            return FOREIGN
        targets: list[AgentRecord] = []
        for identity in identities:
            execution, separator, generation = identity.partition(":")
            agent = self.store.execution_or_none(slug, execution)
            if agent is None or agent.name != order.name or (separator and generation != str(agent.generation)):
                return FOREIGN
            if (agent.runtime_target.get("host_id") or agent.hive) != self.hive:
                return FOREIGN
            targets.append(agent)
        recorded = {
            current.execution_id
            for current in self.store.execution_registry.agents(slug)
            if current.name == order.name and current.state not in TERMINAL_STATES
        }
        if any(agent.execution_id in recorded for agent in targets):
            return RECORDED
        for agent in targets:
            if self._expired(sent_at):
                return EXPIRED
            target = replace(order, slug=slug, execution_id=agent.execution_id, generation=agent.generation)
            self._fence_launch(target)
            ack = self.reap_execution(target, agent)
            if ack.status != DONE:
                return ack
        return Ack(DONE, {})

    def _fence_launch(self, order: CommandOrder) -> None:
        receipt = self.orders.launch_receipt(self.hive, order.slug, order.execution_id, order.generation)
        with self.store.redis.pipeline() as pipe:
            pipe.hset(receipt, "retired", "1")
            pipe.expire(receipt, RECEIPT_SECONDS)
            pipe.execute()

    def _retire(self, order: CommandOrder, agent: AgentRecord, sent_at: int | None) -> Ack:
        if order.name and order.name != agent.name:
            return FOREIGN
        if self._expired(sent_at):
            return EXPIRED
        if sent_at is not None and agent.launched_at > sent_at:
            return RECORDED
        if order.execution_id:
            self._fence_launch(order)
        homes = tuple(reaper.scratch_homes(order.slug, agent.task))
        outcome = self.runtime.terminate(agent, homes)
        if outcome.ok and (left := reopened_process(agent)) is not None:
            named = {**agent.runtime_target, **launch_target(left.pid, self.runtime.namespace(), {left.pid: left})}
            outcome = self.runtime.terminate(replace(agent, runtime_target=named), homes)
            if outcome.ok and reopened_process(agent) is not None:
                return Ack(FAILED, agent.runtime_target, f"process {left.pid} of {agent.name} still runs")
        if outcome.ok:
            return Ack(DONE, agent.runtime_target)
        return Ack(FAILED, agent.runtime_target, outcome.detail or outcome.status.value)

    def _listed_retire(self, order: CommandOrder, sent_at: int | None) -> Ack:
        if not (order.launched_at or order.pane_id):
            return FOREIGN
        for agent in self.store.execution_registry.agents(order.slug):
            if agent.name != order.name or agent.execution_id:
                continue
            if (agent.launched_at or agent.started_at, agent.pane_id) != (order.launched_at, order.pane_id):
                return FOREIGN
            if self._hosts(order, agent):
                return self._retire(order, agent, sent_at)
        return FOREIGN

    def _hosts(self, order: CommandOrder, agent: AgentRecord) -> bool:
        from scripts.hive.reports import Reports

        host = agent.runtime_target.get("host_id") if agent.runtime_target else agent.hive
        if host or order.action != "retire":
            return host == self.hive
        report = Reports(self.store.redis).read(self.hive)
        return bool(report and agent.name in report["names"])

    def command(self, order: CommandOrder, sent_at: int | None = None) -> Ack:
        if order.action in ("reap", "retire", "work_state") and self._expired(sent_at):
            return EXPIRED
        if order.action == "reap":
            return self._reap_name(order, sent_at)
        if order.action == "retire" and not order.execution_id:
            return self._listed_retire(order, sent_at)
        try:
            agent = self.store.execution_registry.get(order.slug, order.execution_id)
        except SwarmError:
            return FOREIGN
        if order.action == "reap_execution":
            return self.reap_execution(order, agent)
        if order.action == "resume":
            return self.resume(order)
        if agent.generation != order.generation or not self._hosts(order, agent):
            return FOREIGN
        if order.action == "work_state":
            return self._work_state(order, agent)
        if order.action == "name":
            return _done(self.runtime.herdr.name_pane(agent))
        if order.action == "retire":
            return self._retire(order, agent, sent_at)
        if order.action != "nudge":
            return UNKNOWN_ACTION
        return self._nudge(order, agent)


    def _work_state(self, order: CommandOrder, agent: AgentRecord) -> Ack:
        from scripts.hive import work_state

        if order.name != agent.name:
            return FOREIGN
        return Ack(DONE, {}, work_state=work_state.read(agent, lease.now_ms(self.store)))

    def _nudge(self, order: CommandOrder, agent: AgentRecord) -> Ack:
        outcome = self.runtime.command(agent, order.text)
        if outcome.ok:
            return Ack(DONE, agent.runtime_target)
        return Ack(FAILED, agent.runtime_target, outcome.detail or outcome.status.value)

    def resume(self, order: CommandOrder) -> Ack:
        """Reopen a dead agent's own conversation in its seat while its execution still carries the launch and pane the
        hub judged and it still holds its task claim, or a master its seat, then record the new pane; the hub checked
        the ledger claim, generation and seat first. The pods of a pair have a home each, so an agent of a pod that is
        gone is answered failed and the hub hands its task to a fresh agent; only the new pod of a one pod hive has the
        home of the old one."""
        held = self._holding(order)
        if held is None:
            return FOREIGN
        if pod_owner.named_other(held.member) and not pod_owner.took_over(self.store.redis, self.hive):
            return Ack(FAILED, {"host_id": self.hive}, f"pod {held.member} holds its conversation and is gone")
        return self._resume_master(order, held) if held.lane == MASTER else self._reopen(order, held)

    def _resume_master(self, order: CommandOrder, held: AgentRecord) -> Ack:
        """Reopen a master whose process ran on here after its pane was gone, once this hive ended that process under
        the launch lock of the swarm; it judges the pane and the open tool calls itself, as nobody else can."""
        from scripts.swarm import lost_pane, master_lock

        store, slug, homes = self.store, order.slug, reaper.scratch_homes(order.slug, held.task)
        with master_lock.held(store, slug, lost_pane.STARTER) as locked:
            if self._holding(order) is None:
                return FOREIGN
            kept = locked and lost_pane.KEPT
            refused = kept or lost_pane.cleared(store, slug, held, self.runtime.herdr, homes, lease.now_ms(store))
            return Ack(FAILED, {"host_id": self.hive}, refused) if refused else self._reopen(order, held)

    def _reopen(self, order: CommandOrder, held: AgentRecord) -> Ack:
        """Reopen the conversation of ``held`` in a new pane once no process carries its name, and record that pane and
        the process started in it."""
        runtime: Any = self.runtime
        store: Any = self.store
        reopened = expert_lineage.resumed(store, order.slug, held)
        reaped = runtime.reap(held.name)
        if not reaped.ok:
            return Ack(FAILED, {"host_id": self.hive}, reaped.detail or reaped.status.value)
        config = store.config(order.slug)
        if config.repo_origin:
            config = replace(config, repo=config.repo_origin)
        outcome = runtime.recover(reopened, Recovery.RESUME, config, order.text)
        if not outcome.ok:
            return Ack(FAILED, {"host_id": self.hive}, outcome.detail or outcome.status.value)
        placed = outcome.value
        try:
            live = replace(held, pane_id=placed.pane_id, runtime_target=self._resumed_target(held, placed))
        except SwarmError:
            ended = runtime.terminate(replace(held, pane_id=placed.pane_id, runtime_target={"host_id": self.hive}))
            failure = "ambiguous" if ended.ok else f"ambiguous: {ended.detail or ended.status.value}"
            return Ack(FAILED, {"host_id": self.hive}, failure)
        current: Any = self._holding(order)
        if current is None:
            runtime.terminate(live)
            return FOREIGN
        launched = relaunched_at(current, placed.launched_at or lease.now_ms(store))
        try:
            from scripts.swarm import dead_resume, spawn_counts

            spawn_counts.record(store, order.slug, current.harness, current.name, launched)
            moved: dict[str, Any] = {
                "pane_id": placed.pane_id,
                "runtime_target": live.runtime_target,
                "launched_at": launched,
                "idle_ticks": 0,
                **pod_identity.own(),
            }
            relaunched = dead_resume.relaunched(current, placed, launched) if current.lane == MASTER else current
            store.put_agent(order.slug, replace(relaunched, **moved))
        except Exception:
            runtime.terminate(live)
            raise
        return Ack(DONE, {"host_id": self.hive})

    def _resumed_target(self, held: AgentRecord, placed: "Placed") -> dict[str, Any]:
        from scripts.swarm_v2.runtime.process import record_launch

        if not held.runtime_target.get("pid"):
            return held.runtime_target
        pid = placed.profile_decision.get("validation", {}).get("pid")
        return record_launch(held, pid, self.runtime.namespace(), self.runtime.table()).runtime_target

    def run_resume(self, order: CommandOrder) -> None:
        """Answer one resume order off the hive heartbeat, renewing its running marker while it works so no second
        process starts it, and store the first acknowledgement only, before a renewal that hangs can raise."""
        receipt = self.orders.command_receipt(self.hive, order.id)
        renewal = Interval(lambda: self._renew_running(order, receipt), every=RESUME_RENEW_SECONDS)
        renewal.start()
        try:
            try:
                ack = self.command(order)
            except Exception as exc:
                ack = Ack(FAILED, {}, f"error: {type(exc).__name__}")
            answer(self.orders.redis, receipt, ack)
        finally:
            renewal.close()

    def _renew_running(self, order: CommandOrder, receipt: str) -> None:
        """Keep the running marker of a resume order; a store error is logged by its type, since its message can hold a
        login, and the next renewal tries again."""
        redis: Any = self.orders.redis
        try:
            redis.expire(f"{receipt}:running", RESUME_RUN_SECONDS)
        except Exception as exc:
            print(f"hive resume {order.id}: marker not renewed ({type(exc).__name__}); trying again", file=sys.stderr)

    def _spawn_resume(self, order: CommandOrder) -> None:
        """Run a resume order in its own process so a slow herdr resume never holds the heartbeat, and keep that
        process so a restart on a moved checkout waits for it."""
        dispatch.track(
            subprocess.Popen(
                [sys.executable, "-m", "scripts.hive.resume_order", self.hive, order.encode()],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
            )
        )

    def _holding(self, order: CommandOrder) -> AgentRecord | None:
        """The order's execution record while it runs on this hive with the generation, launch and pane the hub judged
        and its agent still holds its task claim, or its seat for a master, which claims no task; else None."""
        try:
            current = self.store.execution_registry.get(order.slug, order.execution_id)
        except SwarmError:
            return None
        store: Any = self.store
        record: Any = current
        target: dict[str, Any] = record.runtime_target
        judged = (order.name, order.generation, order.launched_at, order.pane_id, self.hive)
        host = target.get("host_id") or current.hive
        found = (current.name, current.generation, current.launched_at, current.pane_id, host)
        if current.lane == MASTER:
            owner = store.seats.occupant(current.seat).occupant
        else:
            owner = store.claimant(order.slug, current.task)
        return current if found == judged and owner == order.name else None

    def reap_execution(self, order: CommandOrder, agent: AgentRecord) -> Ack:
        from scripts.swarm_v2.runtime.process import resolve

        receipt = self.orders.launch_receipt(self.hive, order.slug, order.execution_id, order.generation)
        raw = self.store.redis.hget(receipt, "ack")
        ack = Ack(**json.loads(raw)) if raw is not None else None
        current = agent.runtime_target
        if (
            agent.generation == order.generation
            and (current.get("host_id") or agent.hive) == self.hive
            and all(current.get(field) for field in ("process_namespace", "pid", "pid_start"))
        ):
            live = agent
        elif ack is not None and ack.status == "live" and ack.target.get("host_id") == self.hive:
            live = replace(
                agent, generation=order.generation, runtime_target=ack.target, pane_id=ack.execution["pane_id"]
            )
        elif order.action == "reap" and (ack is None or ack.failure in ("expired", "restarted", "retired")):
            return Ack(FAILED, {}, "no process found; nothing ended")
        else:
            return FOREIGN
        found = resolve(live, self.runtime.namespace(), self.runtime.table())
        if found is None:
            return Ack(FAILED, live.runtime_target, "no process found; nothing ended")
        outcome = self.runtime.terminate(live)
        remaining = self.runtime.table()
        left = remaining.get(found) if isinstance(found, int) else None
        if (
            outcome.ok
            and left is not None
            and left.state != "Z"
            and resolve(live, self.runtime.namespace(), remaining) == found
        ):
            return Ack(FAILED, live.runtime_target, f"process {found} still runs; nothing ended")
        return Ack(DONE if outcome.ok else FAILED, live.runtime_target, "" if outcome.ok else outcome.detail)

    def begin(self, start: Start) -> None:
        """Launch a claimed start and keep its first answer; one still under way or left to clean up gets none yet."""
        ack = self.orders.ack(start) or self.apply(start)
        if ack is not None:
            self.orders.finish(start, ack)

    def apply(self, order: Start) -> Ack | None:
        cleanup = self.store.redis.hget(self.orders.receipt(order), "cleanup")
        if cleanup is not None:
            return None if self._sibling_launched(order) else self._cleanup_failed_launch(json.loads(cleanup))
        now = lease.now_ms(self.store)
        started = self.store.redis.hget(self.orders.receipt(order), "started")
        if started is not None:
            return self.resumed(order, int(started), now)
        with self.store.redis.pipeline() as pipe:
            pipe.hsetnx(self.orders.receipt(order), "started", str(now))
            pipe.hsetnx(self.orders.receipt(order), "pod", self.pod)
            if not pipe.execute()[0]:
                return None
        if order.expires_at - ACK_MARGIN_MS <= now:
            return Ack("failed", {}, "expired")
        try:
            lease.require_epoch(self.store, order.slug, order.epoch)
        except SwarmError:
            return Ack("failed", {}, STALE_EPOCH)
        from scripts.storage.errors import NotPermitted

        try:
            agent = self.store.execution_registry.get(order.slug, order.execution_id)
            self.identity(order, agent)
        except (SwarmError, NotPermitted):
            return Ack("failed", {}, "identity")
        raw = self.store.redis.get(order.prompt_ref)
        if raw is None:
            return Ack("failed", {}, "prompt")
        try:
            task = json.loads(raw)
        except ValueError:
            return Ack("failed", {}, "prompt")
        if not isinstance(task, dict) or task.get("id") != order.task:
            return Ack("failed", {}, "prompt")
        if not isinstance(task.get(OPENING), str) or task.get(DIGEST) != digest(task[OPENING]):
            return Ack("failed", {}, "prompt")
        try:
            return self.launch(order, agent, task)
        except SwarmError:
            return Ack("failed", {}, "refused")

    def resumed(self, order: Start, started: int, now: int) -> Ack | None:
        if order.expires_at <= now:
            return Ack("failed", {}, "expired")
        if self.orphaned(order):
            return Ack("failed", {}, RESTARTED)
        return Ack("failed", {}, "ambiguous") if now - started >= 300000 else None

    def _sibling_launched(self, order: Start) -> bool:
        """Whether a sibling pod that still runs started this launch, so the pane it left is that pod's to close."""
        owner = self.store.redis.hget(self.orders.receipt(order), "pod")
        return pod_identity.enabled() and owner not in (None, self.pod) and not self.orphaned(order)

    def orphaned(self, order: Start) -> bool:
        owner = self.store.redis.hget(self.orders.receipt(order), "pod")
        return owner not in (None, self.pod) and not self.store.redis.exists(self.orders.pod(self.hive, owner))

    def identity(self, order: Start, agent: AgentRecord) -> None:
        if (
            agent.generation != order.generation
            or agent.lane != order.lane
            or agent.task != order.task
            or agent.harness != order.harness
            or agent.profile != order.profile
            or agent.account != order.slot
            or agent.route_kind != order.route_kind
            or agent.runtime_backend != "local"
            or agent.runtime_target != {"host_id": self.hive}
            or agent.state != "launching"
        ):
            raise SwarmError("start does not match the admitted execution")
        current = self.store.execution_registry.occupants(order.slug).get(agent.seat)
        if current is None or current.execution_id != agent.execution_id:
            raise SwarmError("start names a replaced execution")

    def slot_account(self, order: Start) -> str:
        """The hive's own advertised name for the order's account, which the agent launcher looks up."""
        key = placement.account_key(order.slot)
        hive: dict[str, list[dict[str, str]]] = registry.show(self.orders.redis, self.hive) or {}  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        for slot in hive.get("slots", []):
            if slot["harness"] == order.harness and placement.account_key(slot["account"]) == key:
                return slot["account"]
        return order.slot

    def launch(self, order: Start, agent: AgentRecord, task: dict[str, Any]) -> Ack | None:
        launch_steps.mark("read")
        config = self.store.config(order.slug)
        chosen = {**config.lanes.get(order.lane, {}), "agent": order.harness, "role": order.profile}
        config = replace(config, repo=task.get(ORIGIN) or config.repo, lanes={**config.lanes, order.lane: chosen})
        task = {
            **task,
            "route_kind": order.route_kind,
            "controller_epoch": order.epoch,
            "admitted_execution_id": agent.execution_id,
            "launch_until_ms": int(time.time() * 1000) + order.expires_at - ACK_MARGIN_MS - lease.now_ms(self.store),
        }
        try:
            worn = overlays.chosen(order.profile, task, config.overlays, ())
        except ValueError as exc:
            return Ack("failed", {}, f"overlays: {exc}")
        task["launch_assignment"] = {
            "profile": order.profile,
            "harness": order.harness,
            "account": self.slot_account(order),
            "model": _launch_model(order, agent, config),
            "effort": agent.effort or config.effort_min,
            "overlays": list(worn),
        }
        lease.require_epoch(self.store, order.slug, order.epoch)
        launch_steps.mark("config")
        if task.get("workspace"):
            task["workspace"] = str(ledger_workspace.materialize(order.slug, order.task, task.get(SEEDS) or {}))
        launch_steps.mark("workspace")
        if not serena_router_daemon.ensure():
            return Ack("failed", {}, "serena")
        launch_steps.mark("serena")
        mcp_daemon.ensure()
        launch_steps.mark("mcp")
        if self.store.redis.hexists(self.orders.receipt(order), "retired"):
            return Ack("failed", {}, "retired")
        launch_steps.mark("order")
        request = SpawnRequest(config, order.lane, agent.name, task)
        outcome, timed = launch_steps.spawn(self.runtime, request, self.hive)
        if not outcome.ok:
            return self._failed_spawn(order, agent, outcome)
        placed = outcome.value
        pid = placed.profile_decision.get("validation", {}).get("pid")
        try:
            target = {"host_id": self.hive, **launch_target(pid, self.runtime.namespace(), self.runtime.table())}
        except SwarmError:
            return Ack("failed", {"host_id": self.hive}, "ambiguous")
        live = replace(agent, runtime_target=target, pane_id=placed.pane_id)
        if self.store.redis.hexists(self.orders.receipt(order), "retired"):
            return self._stop(live, "retired")
        if order.expires_at <= lease.now_ms(self.store):
            return self._stop(live, "expired")
        resolved = resolved_master_login(order, placed.account, placed.placement, placed.profile_decision)
        if (placed.harness, placed.profile) != (order.harness, order.profile) or (
            placement.account_key(placed.account) != placement.account_key(order.slot) and not resolved
        ):
            return self._stop(live, "identity")
        try:
            lease.require_epoch(self.store, order.slug, order.epoch)
        except SwarmError:
            return self._stop(live, "refused")
        execution = {
            **({"account": placed.account, "placement": placed.placement} if resolved else {}),
            "pane_id": placed.pane_id,
            "model": placed.model,
            "effort": placed.effort,
            "profile_decision": {
                **placed.profile_decision,
                launch_check.HOST_OVERLAYS: launch_check.declared(order.profile, placed.overlays),
            },
            "launched_at": placed.launched_at,
            "launch_timings": {**placed.launch_timings, **timed},
            "overlays": list(placed.overlays),
            **({"remote_control": placed.remote_control} if placed.remote_control else {}),
            **pod_identity.own(),
        }
        return Ack("live", target, "", execution)

    def _failed_spawn(self, order: Start, agent: AgentRecord, outcome: Outcome) -> Ack | None:
        pane = (outcome.value or {}).get("pane_id")
        if not pane:
            return Ack("failed", {}, _failure(outcome))
        failed = replace(agent, pane_id=pane)
        cleanup = {"agent": failed.row(), "failure": _failure(outcome)}
        self.store.redis.hset(self.orders.receipt(order), "cleanup", json.dumps(cleanup))
        return self._cleanup_failed_launch(cleanup)

    def _cleanup_failed_launch(self, cleanup: dict[str, Any]) -> Ack | None:
        agent = AgentRecord(**cleanup["agent"])
        try:
            if not self.runtime.terminate(agent).ok:
                return None
        except Exception:
            return None
        return Ack("failed", agent.runtime_target, cleanup["failure"], {"pane_id": agent.pane_id})

    def _stop(self, agent: AgentRecord, failure: str) -> Ack:
        outcome = self.runtime.terminate(agent)
        return Ack("failed", agent.runtime_target, failure if outcome.ok else "ambiguous")


def alive(redis: "StoreClient", hive: str, pod: str = POD) -> None:
    redis.set(Orders(redis).pod(hive, pod), "1", ex=POD_SECONDS)


def _targets(order: CommandOrder) -> list[str]:
    """The executions an order names, each with its generation; none for an order that names only an agent."""
    prefix = f"reap:{order.name}:"
    if order.id.startswith(prefix):
        return order.id[len(prefix) :].split(",")
    return [f"{order.execution_id}:{order.generation}"] if order.execution_id else []


def _done(ok: bool) -> Ack:
    return Ack(DONE, {}) if ok else REFUSED


def _launch_model(order: Start, agent: AgentRecord, config: SwarmConfig) -> str:
    """The order's launch model on its harness; a Claude master falls back to the master model, never a worker's."""
    fallback = getattr(config, f"{order.harness}_model")
    chosen = model_pick.suited(
        order.harness, agent.model or config.lanes[order.lane].get("model") or fallback, fallback
    )
    return model_pick.on_master_model(order.lane, model_pick.ModelPick(chosen, ""), order.harness, config).model


def _failure(outcome: Outcome) -> str:
    if outcome.status is Status.AMBIGUOUS or not outcome.detail:
        return outcome.status.value
    return f"{outcome.status.value}: {outcome.detail}"
