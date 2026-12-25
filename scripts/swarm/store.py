"""Swarm runtime state in Redis: config, exclusive task claims with a lease, the agent registry and its seats."""

import contextlib
import json
import os
import time
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import asdict, dataclass, field, replace
from functools import lru_cache
from itertools import batched, compress
from typing import TYPE_CHECKING, Any, cast

from scripts.events.config import on_records
from scripts.inbox.record_step import Script, step
from scripts.inbox.seats import SCAN_PAGE, SeatMemory, SeatRegistry, SwarmCulture
from scripts.inbox.store import ENDING, REOPENED_EXITS, InboxStore
from scripts.swarm import default_models, effort_range, hook_process, restore_parts, timing
from scripts.swarm.autoscale import MAX_AGENTS
from scripts.swarm.execution import ExecutionRegistry, _finished_life, occupants_of, records_of, with_launch
from scripts.swarm.keyspace import ROOT
from scripts.swarm.naming import NameRegistry
from scripts.swarm.store_steps import retire_row

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands
    from scripts.swarm_v2.runtime.operations import OperationJournal

PREFIX = f"{ROOT}:swarm"
STATES = ("running", "paused", "stopping", "stopped", "drained")
DEFAULT_URL = "redis://127.0.0.1:6379/0"
MASTER = "master"
SLAVE = "slave"
PROJECTION_ATTEMPTS = 5
PROJECTION_CONTENTION = "agent registry kept changing; the agent was not shown"
LEGACY_PROJECTION_CONTENTION = "agent registry kept changing; update was not committed"
RETIRED_PARTS = (
    "agents",
    "hosts",
    "desired-routes",
    "state-since",
    "retire-failures",
    "retired-process",
    "unbound-since",
)
HISTORY_KEPT = 2000
DUMP_KEYS = """
local read = {
  string = function(key) return redis.call('GET', key) end,
  hash = function(key) return redis.call('HGETALL', key) end,
  list = function(key) return redis.call('LRANGE', key, 0, -1) end,
  set = function(key) return redis.call('SMEMBERS', key) end,
  zset = function(key) return redis.call('ZRANGE', key, 0, -1, 'WITHSCORES') end,
}
local values = tonumber(ARGV[1])
local out, members, at = {}, {}, 2
for index = 1, values do
  local key = KEYS[index]
  local kind = redis.call('TYPE', key)['ok']
  local value = false
  if read[kind] then value = read[kind](key) end
  out[index] = {kind, value, redis.call('PTTL', key)}
end
for index = values + 1, #KEYS do
  local count, found = tonumber(ARGV[at]), {}
  for offset = 1, count do
    if redis.call('SISMEMBER', KEYS[index], ARGV[at + offset]) == 1 then found[#found + 1] = ARGV[at + offset] end
  end
  members[#members + 1] = found
  at = at + count + 1
end
return {out, members}
"""
DUMP_BATCH = 1000
DUMP_READERS = 16
DISPATCH = "dispatch"
AUTONOMY = ("manual", "assist", "delegate", "full")
MANUAL, ASSIST, DELEGATE, FULL = AUTONOMY
SCALING = ("auto", "manual", "quota")
AUTO_SCALING, MANUAL_SCALING, QUOTA_SCALING = SCALING
AUTOMATIC = (AUTO_SCALING, QUOTA_SCALING)
CAP_HOLDS = {
    "max_eng": "caps_pinned",
    "max_ci": "caps_pinned",
    "max_plan": "plan_cap_held",
    "max_review": "review_cap_held",
}
DEFAULT_LOAD_HIGH, DEFAULT_LOAD_LOW = 1.5, 1.0
DEFAULT_MEMORY_PER_AGENT_MB = 700
DEFAULT_SWAP_FULL_SHARE = 0.9
DEFAULT_SWAP_FLOOR_MB = 4096
DEFAULT_MASTERS_STEP = 12
DEFAULT_MASTER_MOVE_GRACE = 300
DEFAULT_LOCAL_MAX_AGENTS = 15
DEFAULT_REVIEW_SHARE = 20
DEFAULT_FOCUS_PUSH_MINUTES = 60
MIN_FOCUS_PUSH_MINUTES = 30
DEFAULT_MERGE_GROUPS = 2
EVENTS_ENGINE = "events"
MAX_LOAD = 10.0
CODEX_TRANSPORTS = ("legacy", "app_server")
SEQUENTIAL_TICK = "sequential"
TICK_MODES = (SEQUENTIAL_TICK, "parallel")
LEGACY_TRANSPORT, APP_SERVER_TRANSPORT = CODEX_TRANSPORTS
PLACEMENT_MODES = ("anton-first", "round-robin")
ANTON_FIRST, ROUND_ROBIN = PLACEMENT_MODES


class SwarmError(RuntimeError):
    pass


OPERATOR = "operator"
ONLY_MASTER_CULTURE = "only the master or the operator changes the swarm culture"


class Unreachable(SwarmError):
    pass


class IdentityConflict(SwarmError):
    def step_fields(self) -> dict[str, str]:
        """The conflict message a failed tick step records as its detail."""
        return {"detail": str(self)}


@dataclass(frozen=True)
class SwarmConfig:
    slug: str
    repo: str
    max_eng: int
    max_ci: int
    state: str = "running"
    compact_limit: int = 0
    template: str = ""
    lanes: dict = field(default_factory=dict)
    links: list[Any] = field(default_factory=list)
    autonomy: str = DELEGATE
    snapshot_minutes: int | None = None
    code: str = ""
    max_plan: int = 1
    gates: dict = field(default_factory=dict)
    effort_min: str = effort_range.DEFAULT[0]
    effort_max: str = effort_range.DEFAULT[1]
    overlays: dict = field(default_factory=dict)
    scaling: str = AUTO_SCALING
    load_high: float = DEFAULT_LOAD_HIGH
    load_low: float = DEFAULT_LOAD_LOW
    memory_per_agent_mb: int = DEFAULT_MEMORY_PER_AGENT_MB
    api_url: str = ""
    claude_model: str = default_models.DEFAULTS["claude"]
    codex_model: str = default_models.DEFAULTS["codex"]
    scratch: bool = False
    codex_inbox_transport: str = LEGACY_TRANSPORT
    masters_step: int = 0
    caps_pinned: bool = False
    master_move_grace: int = DEFAULT_MASTER_MOVE_GRACE
    swap_full_share: float = DEFAULT_SWAP_FULL_SHARE
    swap_floor_mb: int = DEFAULT_SWAP_FLOOR_MB
    hive_placement: bool = False
    local_max_agents: int = DEFAULT_LOCAL_MAX_AGENTS
    engine: str = EVENTS_ENGINE
    window: dict = field(default_factory=dict)
    focus_weight: int = 50
    watchdog_address: str = ""
    placement_mode: str = ANTON_FIRST
    placement_nodes: int = 0
    repo_origin: str = ""
    tick_mode: str = SEQUENTIAL_TICK
    control_url: str = ""
    lab_url: str = ""
    max_review: int = 0
    review_share: int = DEFAULT_REVIEW_SHARE
    focus_push_minutes: int = DEFAULT_FOCUS_PUSH_MINUTES
    merge_groups: int = DEFAULT_MERGE_GROUPS
    master_hives: list[str] = field(default_factory=list)
    max_agents: int = MAX_AGENTS
    slave_effort: str = effort_range.SLAVE[1]
    slave_harness: str = ""
    plan_cap_held: bool = False
    review_cap_held: bool = False

    def __post_init__(self) -> None:
        if self.tick_mode not in TICK_MODES:
            raise SwarmError(f"tick mode must be one of {', '.join(TICK_MODES)}")
        if type(self.focus_weight) is not int or not 0 <= self.focus_weight <= 100:
            raise SwarmError("focus weight must be a whole number from 0 to 100")
        if type(self.review_share) is not int or self.review_share not in range(101):
            raise SwarmError("review share must be a whole number from 0 to 100")
        if type(self.focus_push_minutes) is not int or (
            self.focus_push_minutes != 0 and self.focus_push_minutes < MIN_FOCUS_PUSH_MINUTES
        ):
            raise SwarmError("focus push minutes must be 0 to turn the push off or a whole number of 30 or more")
        if self.placement_mode not in PLACEMENT_MODES:
            raise SwarmError(f"placement mode must be one of {', '.join(PLACEMENT_MODES)}")
        if type(self.placement_nodes) is not int or self.placement_nodes < 0:
            raise SwarmError("placement-nodes takes a whole number of hives, 0 for no limit")
        if self.engine != EVENTS_ENGINE:
            raise SwarmError("engine must be events")
        _check_master_hives(self.master_hives)


def scaling_refusal(config):
    if config.scaling not in SCALING:
        return f"scaling must be one of {', '.join(SCALING)}"
    if (
        type(config.load_low) not in (int, float)
        or type(config.load_high) not in (int, float)
        or not 0 < config.load_low <= config.load_high <= MAX_LOAD
    ):
        return f"load low must be above 0 and at most load high, and load high at most {MAX_LOAD:g}"
    if type(config.memory_per_agent_mb) is not int or config.memory_per_agent_mb <= 0:
        return "memory per agent must be a whole number of MB above 0"
    if type(config.swap_full_share) not in (int, float) or not 0 < config.swap_full_share <= 1:
        return "swap full share must be above 0 and at most 1"
    if type(config.swap_floor_mb) is not int or config.swap_floor_mb <= 0:
        return "swap floor must be a whole number of MB above 0"
    return ""


@dataclass(frozen=True)
class AgentRecord:
    name: str
    lane: str
    task: str
    pane_id: str = ""
    harness: str = ""
    account: str = ""
    started_at: int = 0
    state: str = "working"
    idle_ticks: int = 0
    model: str = ""
    effort: str = ""
    seat: str = ""
    conversation_id: str = ""
    placement: str = ""
    profile: str = ""
    model_source: str = ""
    model_confidence: float | None = None
    profile_decision: dict = field(default_factory=dict)
    input_prompt: str = ""
    input_ticks: int = 0
    choice: str = ""
    launched_at: int = 0
    overlays: list = field(default_factory=list)
    execution_id: str = ""
    generation: int = 0
    runtime_backend: str = "local"
    runtime_target: dict = field(default_factory=dict)
    launch_timings: dict = field(default_factory=dict)
    hive: str = ""
    route_kind: str = "subscription"
    transport: str = ""
    remote_control: dict = field(default_factory=dict)
    desired_route_kind: str = ""
    member: str = ""

    def row(self) -> dict[str, Any]:
        """The record as it is stored or sent. An empty ``member`` is left out, because a reader on a release that
        predates the field refuses a row that carries it."""
        row = asdict(self)
        if not self.member:
            del row["member"]
        return row


class RedisStore:
    def __init__(self, redis: Any) -> None:
        if redis is None:
            raise SwarmError("no Redis client; the swarm refuses to run without it")
        self.redis = redis
        self.seats = SeatRegistry(redis)
        self.memory = SeatMemory(redis)
        self.culture = SwarmCulture(redis, self.culture_writer)
        self.names = NameRegistry(redis)
        self.execution_registry = ExecutionRegistry(self)

    def key(self, slug: str, *parts: str) -> str:
        return ":".join((PREFIX, slug, *parts))

    def put_gate_lift(self, slug: str, scope: str, subject: str, gate: str, record: dict) -> None:
        self.redis.hset(self.key(slug, "gate-lifts", scope, subject), gate, json.dumps(record))

    def gate_lift(self, slug: str, scope: str, subject: str, gate: str) -> dict:
        raw = self.redis.hget(self.key(slug, "gate-lifts", scope, subject), gate)
        record = json.loads(raw) if raw else {}
        dropped = self.redis.hget(self.key(slug, "gate-lift-drops"), subject) if scope == "tasks" else None
        return {} if dropped and record.get("at", 0) <= float(dropped) else record

    def drop_task_lifts(self, slug: str, task: str) -> None:
        seconds, micros = self.redis.time()
        self.redis.hset(self.key(slug, "gate-lift-drops"), task, f"{seconds}.{micros:06d}")

    @property
    def operation_journal(self) -> "OperationJournal":
        from scripts.swarm_v2.runtime.operations import OperationJournal

        return OperationJournal(self)

    def slugs(self):
        return sorted(self.redis.smembers(f"{PREFIX}:index"))

    def masters(self, *crews: str) -> set[str]:
        """The names of the masters and slaves at work in the given swarms; a swarm the store does not hold has none."""
        known = self.slugs()
        seated = (agent for crew in crews if crew in known for agent in self.agents(crew))
        return {agent.name for agent in seated if agent.lane in (MASTER, SLAVE) and agent.state != "finished"}

    def culture_writer(self, slug: str, by: str) -> None:
        """Refuse a culture write whose named caller is not the operator, a master or a slave of the swarm, or a
        master or a slave of the Doctor crew that watches it. The name is the one the calling path checked."""
        from scripts.doctor.priming import TEMPLATE, doctor_slug

        if by == OPERATOR or by in self.masters(slug):
            return
        doctor = doctor_slug(slug)
        if by not in self.masters(doctor) or self.config(doctor).template != TEMPLATE:
            raise SwarmError(ONLY_MASTER_CULTURE)

    def refusal(self, config: SwarmConfig) -> str:
        """Why create would refuse CONFIG, empty when it takes it; callers ask before they mark a ledger."""
        from scripts.swarm import model_catalog

        changes = {
            field: default_models.model(config, harness)
            for harness, field in default_models.FIELDS.items()
            if default_models.model(config, harness) != default_models.DEFAULTS[harness]
        }
        if changes and (
            refused := default_models.refusal(changes, model_catalog.catalog(os.environ, self.redis, time.time()))
        ):
            return refused
        if models := default_models.lane_models(config.lanes, {}):
            if refused := default_models.lane_refusal(
                models, model_catalog.catalog(os.environ, self.redis, time.time())
            ):
                return refused
        refused = effort_range.refusal((config.effort_min, config.effort_max), config.lanes) or scaling_refusal(config)
        if refused:
            return refused
        if self.redis.exists(self.key(config.slug, "config")):
            return f"swarm {config.slug} already exists"
        return restore_parts.refusal(self, config.slug)

    def create(self, config: SwarmConfig) -> None:
        if refused := self.refusal(config):
            raise SwarmError(refused)
        if not self.redis.hsetnx(self.key(config.slug, "config"), "slug", config.slug):
            raise SwarmError(f"swarm {config.slug} already exists")
        config = replace(config, code=self.names.mint_code(config.slug, config.slug, config.repo))
        self.redis.hset(self.key(config.slug, "config"), mapping=_fields(config))
        self.redis.sadd(f"{PREFIX}:index", config.slug)

    def config(self, slug: str) -> SwarmConfig:
        raw = cast(dict[str, str], self.redis.hgetall(self.key(slug, "config")))
        if not raw:
            raise SwarmError(f"no swarm {slug}")
        return SwarmConfig(
            raw["slug"],
            raw["repo"],
            int(raw["max_eng"]),
            int(raw["max_ci"]),
            raw["state"],
            int(raw.get("compact_limit", 0)),
            raw.get("template", ""),
            effort_range.held_lanes(json.loads(raw.get("lanes") or "{}")),
            json.loads(raw.get("links") or "[]"),
            raw.get("autonomy") or DELEGATE,
            _whole(raw.get("snapshot_minutes")),
            raw.get("code", ""),
            int(raw.get("max_plan", 1)),
            json.loads(raw.get("gates") or "{}"),
            effort_range.held(raw.get("effort_min") or effort_range.DEFAULT[0]),
            effort_range.held(raw.get("effort_max") or effort_range.DEFAULT[1]),
            json.loads(raw.get("overlays") or "{}"),
            raw.get("scaling") or AUTO_SCALING,
            float(raw.get("load_high") or DEFAULT_LOAD_HIGH),
            float(raw.get("load_low") or DEFAULT_LOAD_LOW),
            int(raw.get("memory_per_agent_mb") or DEFAULT_MEMORY_PER_AGENT_MB),
            raw.get("api_url", ""),
            raw.get("claude_model") or default_models.DEFAULTS["claude"],
            raw.get("codex_model") or default_models.DEFAULTS["codex"],
            raw.get("scratch") == "True",
            raw.get("codex_inbox_transport") or LEGACY_TRANSPORT,
            int(raw.get("masters_step") or 0),
            raw.get("caps_pinned", "True") == "True",
            int(raw.get("master_move_grace") or DEFAULT_MASTER_MOVE_GRACE),
            float(raw.get("swap_full_share") or DEFAULT_SWAP_FULL_SHARE),
            int(raw.get("swap_floor_mb") or DEFAULT_SWAP_FLOOR_MB),
            raw.get("hive_placement") == "True",
            int(raw.get("local_max_agents") or DEFAULT_LOCAL_MAX_AGENTS),
            EVENTS_ENGINE,
            json.loads(raw.get("window") or "{}"),
            int(raw.get("focus_weight", 50)),
            raw.get("watchdog_address", ""),
            raw.get("placement_mode") or ANTON_FIRST,
            int(raw.get("placement_nodes") or 0),
            raw.get("repo_origin", ""),
            raw.get("tick_mode") or SEQUENTIAL_TICK,
            raw.get("control_url", ""),
            raw.get("lab_url", ""),
            int(raw.get("max_review", 0)),
            int(raw.get("review_share", DEFAULT_REVIEW_SHARE)),
            int(raw.get("focus_push_minutes", DEFAULT_FOCUS_PUSH_MINUTES)),
            int(raw.get("merge_groups", DEFAULT_MERGE_GROUPS)),
            json.loads(raw.get("master_hives") or "[]"),
            int(raw.get("max_agents") or MAX_AGENTS),
            raw.get("slave_effort") or effort_range.SLAVE[1],
            raw.get("slave_harness", ""),
            raw.get("plan_cap_held") == "True",
            raw.get("review_cap_held") == "True",
        )

    def update(self, slug: str, **changes: Any) -> SwarmConfig:
        return self.apply(slug, changes, {})

    def apply(self, slug: str, changes: dict[str, Any], defaults: dict[str, Any]) -> SwarmConfig:
        """Write the settings ``changes``, each lane cap with its hold, and the ``defaults`` no operator set, which
        leave a hold as it is."""
        from scripts.swarm import model_catalog

        changes = {**changes, **{CAP_HOLDS[cap]: True for cap in CAP_HOLDS.keys() & changes.keys()}, **defaults}
        if changes.get("state", STATES[0]) not in STATES:
            raise SwarmError(f"state must be one of {STATES}")
        if changes.get("autonomy", DELEGATE) not in AUTONOMY:
            raise SwarmError(f"autonomy must be one of {AUTONOMY}")
        if changes.get("codex_inbox_transport", LEGACY_TRANSPORT) not in CODEX_TRANSPORTS:
            raise SwarmError(f"codex inbox transport must be one of {', '.join(CODEX_TRANSPORTS)}")
        if set(default_models.FIELDS.values()) & changes.keys():
            if refused := default_models.refusal(changes, model_catalog.catalog(os.environ, self.redis, time.time())):
                raise SwarmError(refused)
        changes = _master_hive_changes(changes)
        previous = self.config(slug)
        if models := default_models.lane_models(changes.get("lanes", {}), previous.lanes):
            if refused := default_models.lane_refusal(
                models, model_catalog.catalog(os.environ, self.redis, time.time())
            ):
                raise SwarmError(refused)
        config = _ranged(replace(previous, **changes), changes)
        if refused := scaling_refusal(config):
            raise SwarmError(refused)
        if written := _written(config, changes):
            self.redis.hset(self.key(slug, "config"), mapping=written)
        return config

    def claim(self, slug: str, task: str, agent: str, lease_ms: int) -> bool:
        return self._if_holder(
            self.key(slug, "claim", task),
            None,
            lambda pipe, key: (pipe.set(key, agent, nx=True, px=lease_ms), pipe.incr(f"{key}:generation")),
            (slug, task),
        )

    def claimant(self, slug, task):
        return self.redis.get(self.key(slug, "claim", task))

    def project_claim(self, slug: str, task: str, holder: str | None, deadline_ms: int) -> None:
        if holder is None:
            self.redis.delete(self.key(slug, "claim", task))
        else:
            self.redis.set(self.key(slug, "claim", task), holder, pxat=deadline_ms)

    def claimed(self, slug: str, tasks: list[str]) -> set[str]:
        found = self.redis.mget([self.key(slug, "claim", task) for task in tasks]) if tasks else []
        return {task for task, claimant in zip(tasks, found) if claimant is not None}

    def claim_generation(self, slug: str, task: str) -> int:
        return int(self.redis.get(f"{self.key(slug, 'claim', task)}:generation") or 0)

    def release_ready(self, slug: str, task: str, agent: str, generation: int, expected_ready: str | None) -> bool:
        from scripts.storage.errors import Changed

        key, ready = self.key(slug, "claim", task), self.key(slug, "ready")
        with self.redis.pipeline() as pipe:
            try:
                pipe.watch(key, f"{key}:generation", ready)
                if (
                    pipe.get(key) not in (None, agent)
                    or int(pipe.get(f"{key}:generation") or 0) != generation
                    or pipe.hget(ready, task) != expected_ready
                    or self.authority_held(slug, task)
                ):
                    return False
                pipe.multi()
                pipe.delete(key)
                pipe.hdel(ready, task)
                pipe.execute()
                return True
            except Changed:
                return False

    def ensure_claim(self, slug: str, agent: AgentRecord, lease_ms: int) -> bool:
        from scripts.storage.errors import Changed
        from scripts.swarm import fencing

        key = self.key(slug, "claim", agent.task)
        with self.redis.pipeline() as pipe:
            try:
                fencing.watch(self, slug, pipe)
                pipe.watch(key, self.key(slug, "agents"))
                current = next((a for a in self.agents(slug) if a.name == agent.name), None)
                if current != agent or agent.state not in ("starting", "working", "awaiting-decision"):
                    return False
                holder = pipe.get(key)
                if holder not in (None, agent.name) or self.authority_held(slug, agent.task):
                    return False
                pipe.multi()
                pipe.set(key, agent.name, px=lease_ms)
                if holder is None:
                    pipe.incr(f"{key}:generation")
                return bool(pipe.execute()[0])
            except Changed:
                return False

    def refresh(self, slug: str, task: str, agent: str, lease_ms: int) -> bool:
        return self._if_holder(
            self.key(slug, "claim", task),
            agent,
            lambda pipe, key: pipe.pexpire(key, lease_ms),
            (slug, task),
        )

    def release(self, slug: str, task: str, agent: str) -> bool:
        return self._if_holder(
            self.key(slug, "claim", task),
            agent,
            lambda pipe, key: pipe.delete(key),
            (slug, task),
        )

    def _if_holder(self, key: str, agent: str, action: str, task: str) -> Any:
        from scripts.storage.errors import Changed

        with self.redis.pipeline() as pipe:
            try:
                pipe.watch(key)
                if self.authority_held(*task) or pipe.get(key) != agent:
                    return False
                pipe.multi()
                action(pipe, key)
                return bool(pipe.execute()[0])
            except Changed:
                return False

    def authority_held(self, slug: str, task: str) -> bool:
        from scripts.swarm import fencing

        return fencing.authority_held(self, slug, task)

    def put_handoff(self, slug, task, text, seat="", envelope=None):
        with self.redis.pipeline() as pipe:
            pipe.set(self.key(slug, "handoff", task), text)
            pipe.set(self.key(slug, "handoff-seat", task), seat)
            if envelope is None:
                pipe.delete(self.key(slug, "handoff-envelope", task))
            else:
                pipe.set(self.key(slug, "handoff-envelope", task), json.dumps(envelope))
            pipe.execute()

    def handoff_envelope(self, slug, task):
        raw = self.redis.get(self.key(slug, "handoff-envelope", task))
        return json.loads(raw) if raw else None

    def handoff_envelopes(self, slug: str, tasks: list[str]) -> dict[str, dict[str, Any] | None]:
        """The handoff envelope of each of tasks, None where it has none, all read in one request."""
        if not tasks:
            return {}
        values = self.redis.mget([self.key(slug, "handoff-envelope", task) for task in tasks])
        return {task: json.loads(raw) if raw else None for task, raw in zip(tasks, values, strict=True)}

    def handoff(self, slug, task):
        return self.redis.get(self.key(slug, "handoff", task)) or ""

    def handoff_tasks(self, slug: str, tasks: list[str]) -> set[str]:
        if not tasks:
            return set()
        values = self.redis.mget([self.key(slug, "handoff", task) for task in tasks])
        return {task for task, value in zip(tasks, values, strict=True) if value}

    def handoff_seat(self, slug, task):
        return self.redis.get(self.key(slug, "handoff-seat", task)) or ""

    def keep_seat(self, slug: str, task: str, seat: str) -> None:
        """Save the seat a reclaimed task's mail moved to, so the task's next life takes that seat."""
        self.redis.set(self.key(slug, "handoff-seat", task), seat)

    def clear_handoff(self, slug, task):
        self.redis.delete(
            self.key(slug, "handoff", task),
            self.key(slug, "handoff-seat", task),
            self.key(slug, "handoff-envelope", task),
        )

    def earlier_lives(self, slug: str, task: str) -> list[str]:
        """The task's earlier worker agents, last ended first, leaving out one retired while still starting with no
        pane: no hive ever ran it, so it pushed no branch to continue."""
        rows = [json.loads(raw) for raw in self.redis.lrange(self.key(slug, "history"), 0, -1)]
        mine = [row for row in rows if row.get("task") == task and row.get("lane") != MASTER]
        ran = [row for row in mine if row.get("pane_id") or row.get("state") != "starting"]
        return [row["name"] for row in sorted(ran, key=lambda row: row.get("ended_at") or 0, reverse=True)]

    def ensure_code(self, slug):
        config = self.config(slug)
        if config.code:
            self.names.adopt(slug, config.code, slug, config.repo)
            return config
        return self.update(slug, code=self.names.mint_code(slug, slug, config.repo))

    def next_name(self, slug, lane, at=0):
        self.ensure_code(slug)
        return self.names.next(slug, lane, at)

    def start_execution(self, slug: str, agent: AgentRecord, previous_execution_id: str = "") -> AgentRecord:
        return self.execution_registry.start(slug, agent, previous_execution_id)

    def execution(self, slug: str, execution_id: str) -> AgentRecord:
        return self.execution_registry.get(slug, execution_id)

    def execution_or_none(self, slug: str, execution_id: str) -> AgentRecord | None:
        return self.execution_registry.find(slug, execution_id)

    def executions(self, slug: str, seat: str) -> list[AgentRecord]:
        return [agent for agent in self.execution_registry.records(slug) if agent.seat == seat]

    def execution_occupants(self, slug: str) -> dict[str, AgentRecord]:
        return self.execution_registry.occupants(slug)

    def execution_identity_conflicts_total(self, slug: str) -> int:
        from scripts.swarm import fencing

        return fencing.count(self, slug, fencing.IDENTITY_CONFLICTS)

    def listed(self, slug: str) -> set[str]:
        return set(self.redis.hkeys(self.key(slug, "agents")))

    def projections(self, slug: str) -> tuple[dict[str, dict], dict[str, str]]:
        with self.redis.pipeline() as pipe:
            pipe.hgetall(self.key(slug, "agents"))
            pipe.hgetall(self.key(slug, "desired-routes"))
            rows, desired = pipe.execute()
        return {name: json.loads(raw) for name, raw in rows.items()}, desired

    def project_agent(
        self,
        slug: str,
        agent: AgentRecord,
        previous: AgentRecord | None = None,
        removed: str | None = None,
        latest: Callable[[], AgentRecord | None] | None = None,
    ) -> None:
        """Writes the agent's row of the list. ``latest``, asked inside the watch, names the record to write in place of
        ``agent``, or None to write nothing."""

        def write(pipe: Any) -> Any:
            shown = latest() if latest else agent
            if shown is None:
                return
            pipe.multi()
            self._project_row(pipe, slug, shown, previous)
            if removed:
                pipe.hdel(self.key(slug, "agents"), removed)
                pipe.hdel(self.key(slug, "hosts"), removed)
            timing.timed(pipe.execute)

        self._projection(slug, write, PROJECTION_CONTENTION)

    def forget_hosts(self, slug: str, *names: str) -> None:
        """Drop host projections so hive scope reads fall back to the execution registry."""
        self.redis.hdel(self.key(slug, "hosts"), *names)  # pyright: ignore[reportUnknownMemberType]

    def project_legacy(self, slug: str, agent: AgentRecord, managed: Callable[[], bool]) -> bool:
        def write(pipe: Any) -> bool:
            if managed():
                return False
            raw = pipe.hget(self.key(slug, "agents"), agent.name)
            row = json.loads(raw) if raw else None
            current = AgentRecord(**row) if row else None
            written = replace(agent, state="finished") if row and _finished_life(row, agent) else agent
            if current:
                written = with_launch(current, agent, written)
            pipe.multi()
            self._project_row(pipe, slug, written, current)
            timing.timed(pipe.execute)
            return True

        return self._projection(slug, write, LEGACY_PROJECTION_CONTENTION)

    def rename_row(self, slug: str, agent: AgentRecord, new: str) -> None:
        """Moves the agent's row, as the list holds it now, and its task claim to its new name; a row dropped since
        ``agent`` was read stays dropped."""

        def write(pipe: Any) -> None:
            key = self.key(slug, "agents")
            raw = pipe.hget(key, agent.name)
            claimed = agent.task != MASTER and self.claimant(slug, agent.task) == agent.name
            pipe.multi()
            if raw:
                pipe.hset(key, new, json.dumps({**agent.row(), **json.loads(raw), "name": new}))
                pipe.hdel(key, agent.name)
            if claimed:
                pipe.set(self.key(slug, "claim", agent.task), new, keepttl=True)
            pipe.execute()

        self._projection(slug, write, PROJECTION_CONTENTION)

    def _projection(self, slug: str, write: Callable, contention: str) -> Any:
        from scripts.storage.errors import Changed

        for _ in range(PROJECTION_ATTEMPTS):
            with self.redis.pipeline() as pipe:
                try:
                    pipe.watch(self.key(slug, "agents"))
                    return write(pipe)
                except Changed:
                    continue
        raise SwarmError(contention)

    def _project_row(self, pipe: Any, slug: str, agent: AgentRecord, previous: AgentRecord | None) -> None:
        from scripts.swarm.execution import PROJECTION_OMITTED
        from scripts.tick.steps.claims import agent_status

        row = {field: value for field, value in agent.row().items() if field not in PROJECTION_OMITTED}
        pipe.hset(self.key(slug, "agents"), agent.name, json.dumps(row))
        pipe.hset(self.key(slug, "hosts"), agent.name, agent.hive)
        if agent.desired_route_kind:
            pipe.hset(self.key(slug, "desired-routes"), agent.name, agent.desired_route_kind)
        else:
            pipe.hdel(self.key(slug, "desired-routes"), agent.name)
        if previous is None or agent_status(previous) != agent_status(agent):
            pipe.hset(self.key(slug, "state-since"), agent.name, int(time.time() * 1000))

    def publication(self, slug: str, seat: str) -> str:
        from scripts.codex_session.binding import PUBLISHING

        return self.redis.hget(self.key(slug, PUBLISHING), seat) or ""

    def hive_report(self, hive: str) -> dict | None:
        from scripts.hive import reports

        return reports.Reports(self.redis).read(hive)

    def put_agent(self, slug, agent):
        self.execution_registry.put(slug, agent)

    def revive_agent(self, slug: str, agent: "AgentRecord", *, taken_back: bool = False) -> None:
        self.execution_registry.revive(slug, agent, taken_back=taken_back)

    def agents(self, slug):
        return self.execution_registry.agents(slug)

    def drop_agent(
        self,
        slug: str,
        name: str,
        at: int | None = None,
        expected: "AgentRecord | None" = None,
        before: Callable[[Any], Any] | None = None,
    ) -> bool:
        """Retires the agent: ends its executions and removes its projection with one history row.

        A watched transaction runs first; when other registry writes keep aborting it, a compare and delete on the
        agent's own row commits instead, so only changes to this agent's row refuse the retirement. A drop carrying a
        `before` write never takes that fallback. A refused retirement leaves the agent's executions ended."""
        from scripts.storage.errors import Changed
        from scripts.swarm import fencing

        ended = int(time.time() * 1000) if at is None else at
        for _ in range(PROJECTION_ATTEMPTS):
            with self.redis.pipeline() as pipe:
                try:
                    pipe.watch(self.key(slug, "agents"))
                    previous = pipe.hget(self.key(slug, "agents"), name)
                    lives = self._end_named(slug, name, expected, previous)
                    if lives is None:
                        return False
                    fencing.watch(self, slug, pipe)
                    if not self._occupants_kept(slug, name, lives[0]):
                        return False
                    pipe.multi()
                    if before is not None:
                        before(pipe)
                    if previous:
                        pipe.rpush(self.key(slug, "history"), self._history_row(slug, name, previous, lives[1], ended))
                        pipe.ltrim(self.key(slug, "history"), -HISTORY_KEPT, -1)
                    for part in RETIRED_PARTS:
                        pipe.hdel(self.key(slug, part), name)
                    pipe.execute()
                    self._retired(slug, name, lives[0], ended)
                    return True
                except Changed:
                    continue
        for _ in range(0 if before is not None else PROJECTION_ATTEMPTS):
            previous = self.redis.hget(self.key(slug, "agents"), name)
            lives = self._end_named(slug, name, expected, previous)
            if lives is None or not self._occupants_kept(slug, name, lives[0]):
                return False
            row = self._history_row(slug, name, previous, lives[1], ended) if previous else ""
            parts, history = [self.key(slug, part) for part in RETIRED_PARTS], self.key(slug, "history")
            if retire_row(self.redis, parts, history, name, previous or "", row, HISTORY_KEPT):
                self._retired(slug, name, lives[0], ended)
                return True
        raise SwarmError("agent registry kept changing; retirement was not committed")

    def _retired(self, slug: str, name: str, executions: set[str], ended: int) -> None:
        """The retirement is committed: a transport row whose delete fails here is left to the tick's sweep."""
        from scripts.codex_session.binding import BindingStore
        from scripts.inbox.receipts import InboxContention
        from scripts.storage.errors import StoreError

        self.names.retire(name, ended)
        with contextlib.suppress(StoreError, InboxContention):
            BindingStore(self).forget_exited(slug, executions)

    def _end_named(
        self, slug: str, name: str, expected: "AgentRecord | None", previous: str | None
    ) -> tuple[set[str], list[AgentRecord]] | None:
        """Ends the named agent's current executions under the lease; None when the lease or an occupant refuses."""
        from scripts.swarm import fencing, lease

        doc = {"executions": fencing.read_executions(self, slug), "archive": {}}
        live = {a.execution_id for a in occupants_of(doc).values() if a.name == name}
        lives = records_of(doc) if previous else []
        started_at = json.loads(previous).get("started_at") if previous else None
        if previous and not any((a.name, a.started_at) == (name, started_at) for a in lives):
            lives = [AgentRecord(**row) for row in fencing.archived_lives(self, slug, name, started_at)]

        def end(doc: dict[str, Any]) -> Any:
            current = {a.execution_id for a in occupants_of(doc).values() if a.name == name}
            if current != live or (expected is not None and expected.execution_id not in current):
                return False
            for execution_id in live & set(doc["executions"]):
                if doc["executions"][execution_id]["state"] != "finished":
                    doc["executions"][execution_id] = {**doc["executions"][execution_id], "state": "ended"}
            return True

        return (live, lives) if lease.fenced(self, slug, lease.EPOCH.get(), end) else None

    def _occupants_kept(self, slug: str, name: str, live: set[str]) -> bool:
        from scripts.swarm import fencing

        observed = occupants_of({"executions": fencing.read_executions(self, slug)}).values()
        return {a.execution_id for a in observed if a.name == name} == live

    def _history_row(self, slug: str, name: str, previous: str, lives: list[AgentRecord], ended: int) -> str:
        row = json.loads(previous)
        reason = "finished" if row["state"] == "finished" else "retired"
        if self.handoff(slug, row["task"]):
            reason = "handed off"
        placement = {
            field: getattr(agent, field)
            for agent in lives
            if (agent.name, agent.started_at) == (name, row.get("started_at"))
            for field in ("execution_id", "hive", "runtime_backend")
        }
        return json.dumps({**row, **placement, "ended_at": ended, "reason": reason})

    def append_quota_sample(self, key: str, reading: Any, now: float) -> int:
        from scripts.swarm import quota_samples

        return quota_samples.append(self.redis, key, reading, now)

    def spawns(self, slug: str) -> dict[str, int]:
        from scripts.swarm import spawn_counts

        return spawn_counts.read(self, slug)

    def refund_held_claim(self, slug: str, task: str, agent: str, generation: int) -> bool:
        from scripts.storage.errors import Changed

        key, lives = self.key(slug, "claim", task), self.key(slug, "started-lives")
        pending = self.key(slug, "pending-lives")
        for _ in range(3):
            with self.redis.pipeline() as pipe:
                try:
                    pipe.watch(key, f"{key}:generation", f"{key}:refunded", lives, pending)
                    if (
                        pipe.get(key) != agent
                        or int(pipe.get(f"{key}:generation") or 0) != generation
                        or pipe.get(f"{key}:refunded") == str(generation)
                        or self.authority_held(slug, task)
                    ):
                        return False
                    waiting = pipe.hget(pending, task)
                    started = self._started_lives(slug, task)
                    if not waiting and int(pipe.hget(lives, task) or started) <= 0:
                        return False
                    pipe.multi()
                    pipe.set(f"{key}:refunded", generation)
                    if waiting:
                        self._cancel_pending(pipe, slug, task, waiting)
                    else:
                        pipe.hsetnx(lives, task, started)
                        pipe.hincrby(lives, task, -1)
                    pipe.execute()
                    return True
                except Changed:
                    continue
        return False

    def claims(self, slug, task):
        counted = self.redis.hget(self.key(slug, "started-lives"), task)
        if counted is not None:
            return int(counted)
        return self._started_lives(slug, task)

    def reset_claims(self, slug, task):
        self.cancel_pending_life(slug, task)
        self.redis.hset(self.key(slug, "started-lives"), task, 0)
        self.redis.hdel(self.key(slug, "launch-failures"), task)
        self.clear_failed_harness(slug, task)

    def pend_life(self, slug: str, task: str, execution: str) -> None:
        self.redis.hset(self.key(slug, "pending-lives"), task, execution)

    def cancel_pending_life(self, slug: str, task: str) -> None:
        if waiting := self.redis.hget(self.key(slug, "pending-lives"), task):
            self._cancel_pending(self.redis, slug, task, waiting)

    def _cancel_pending(self, client, slug: str, task: str, execution: str) -> None:
        client.hsetnx(self.key(slug, "counted-executions"), execution, task)
        client.hdel(self.key(slug, "pending-lives"), task)

    def note_launch_failure(self, slug, task, reason, harness=""):
        self.redis.hset(self.key(slug, "launch-failures"), task, reason)
        if harness:
            self.redis.hset(self.key(slug, "launch-failure-harness"), task, harness)

    def launch_failure(self, slug, task):
        return self.redis.hget(self.key(slug, "launch-failures"), task) or ""

    def launch_failures(self, slug: str) -> dict:
        return self.redis.hgetall(self.key(slug, "launch-failures"))

    def failed_harness(self, slug, task):
        return self.redis.hget(self.key(slug, "launch-failure-harness"), task) or ""

    def clear_failed_harness(self, slug, task):
        self.redis.hdel(self.key(slug, "launch-failure-harness"), task)

    def mark_restart(self, slug: str, task: str, cause: str) -> None:
        self.redis.hset(self.key(slug, "restart-causes"), task, cause)

    def note_launch_pane(self, slug: str, name: str, lines: list[str], reason: str = "") -> None:
        raw = self.redis.hget(self.key(slug, "launches"), name)
        if raw is None:
            return
        row = json.loads(raw)
        row = {**row, "error": row["error"] or reason, "pane_lines": lines}
        self.redis.hset(self.key(slug, "launches"), name, json.dumps(row))

    def launches(self, slug: str, task: str | None = None) -> list[dict]:
        """Every launch row; with ``task``, launch and history rows are decoded only when their raw record names it."""
        needle = "" if task is None else json.dumps(task)
        launched = self.redis.hgetall(self.key(slug, "launches"))
        rows = {name: json.loads(raw) for name, raw in launched.items() if needle in raw}
        history = [json.loads(raw) for raw in self.redis.lrange(self.key(slug, "history"), 0, -1) if needle in raw]
        for agent in [*history, *(asdict(a) for a in self.agents(slug))]:
            validated = agent.get("profile_decision", {}).get("validation", {}).get("state") == "validated"
            if validated and agent["name"] not in launched:
                rows.setdefault(
                    agent["name"],
                    {
                        "agent": agent["name"],
                        "task": agent["task"],
                        "at": agent["started_at"],
                        "state": "started",
                        "error": "",
                    },
                )
        return list(rows.values())

    def _started_lives(self, slug: str, task: str) -> int:
        return sum(row["task"] == task and row["state"] == "started" for row in self.launches(slug, task))

    def put_restored(self, slug, outcomes):
        self.redis.set(self.key(slug, "restored"), json.dumps(outcomes))

    def restored(self, slug):
        return json.loads(self.redis.get(self.key(slug, "restored")) or "[]")

    def set_peer(self, slug, peer):
        self.redis.set(self.key(slug, "peer"), peer)

    def peer(self, slug):
        return self.redis.get(self.key(slug, "peer")) or ""

    def clear_peer(self, slug):
        self.redis.delete(self.key(slug, "peer"))

    def remove(self, slug: str, live: Collection[str] = ()) -> None:
        """Delete a swarm with no agents left. One a restore left half written goes with its agent rows, unless live
        names one of them."""
        if not slug or set(slug) & set("*?[]\\"):
            raise SwarmError(f"refusing to remove swarm {slug!r}: an empty or pattern name would match other swarms")
        from scripts.inbox import exits
        from scripts.swarm import fencing
        from scripts.swarm_ledger import ledger_workspace

        with restore_parts.removal(self, slug) as (half, drop):
            if not half and slug not in self.slugs():
                self.config(slug)
            seated = [agent.name for agent in self.agents(slug)]
            if half and (left := sorted({*seated} & {*live})):
                raise SwarmError(f"swarm {slug} still has live agents ({', '.join(left)}); end their sessions first")
            if seated and not half:
                raise SwarmError(f"swarm {slug} still has agents; stop it with stop --now first")

            config = self.key(slug, "config")
            if self.redis.exists(config):
                self.redis.hset(config, "state", "stopped")

            def emptied(doc: dict[str, Any]) -> None:
                drop()
                doc.update({**fencing.EMPTY, "epoch": doc["epoch"]})

            fencing.write(self, slug, emptied)
            last = {config, *restore_parts.marks(self, slug)}
            keys = [
                key
                for pattern in (self.key(slug, "*"), ledger_workspace.task_files_key("*", slug, "*"))
                for key in self.redis.scan_iter(match=pattern, count=SCAN_PAGE)
                if key not in last
            ]
            for page in batched([*keys, *self.seats.sweep_keys(slug)], restore_parts.KEYS_AT_ONCE):
                drop(*page)
            exits.forget_swarm(InboxStore(self.redis), slug, self)
            drop()
            self.names.release(slug)

    def export(self, slug: str) -> dict[str, Any]:
        """Everything the swarm holds: its own keys, its fencing document, its seats and memory, its inbox addresses."""
        from scripts.swarm import fencing

        self.config(slug)
        restore_parts.check(self, slug)
        scanned = self.redis.scan_iter(match=self.key(slug, "*"), count=SCAN_PAGE)
        transfers = self.key(slug, "transfers")
        own = [
            key
            for key in scanned
            if key != self.key(slug, "tick-lock") and (key == transfers or not key.endswith(":transfers"))
        ]
        seats = self.seats.swarm_keys(slug)
        named = set(self.seats.agent_names(slug)) | {row["name"] for row in self.names.names(slug)}
        named |= {alias for name in list(named) for alias in self.names.aliases(name)}
        held = (key[len(self.seats.key("")) :].split(":")[0] for key in seats if key.startswith(self.seats.key("")))
        seated = {address for address in held if address.endswith(f"@{slug}")}
        mail, addresses = InboxStore(self.redis), cast(list[str], sorted(named | seated))  # pragma: no mutate
        retired = sorted(self.key(slug, part) for part in (*RETIRED_PARTS, "history"))
        singles: list[tuple[list[str], dict[str, list[str]]]] = [([*retired], {})]
        singles += [
            ([key], {})
            for key in [
                *sorted(set(own) - set(retired)),
                *seats,
                self.seats.seat_index(slug),
                self.seats.unsettled_key(slug),
                self.memory.learned_index(slug),
                self.culture.key(slug),
            ]
        ]
        names: list[tuple[list[str], dict[str, list[str]]]] = [([key], {}) for key in self.names.swarm_keys(slug)]
        inboxes = [_inbox_group(mail, address) for address in addresses]
        dumped, members = _dump(self.redis, singles + inboxes + names)
        return {
            "keys": dumped,
            "members": {f"{PREFIX}:index": [slug], **members},
            "fencing": fencing.read(self, slug),
            "names": self.names.export(slug),
            "endings": {mail.key(ENDING): mail.endings(addresses)},
        }

    def restore(self, slug: str, state: dict[str, Any], source: str = "") -> None:
        """Replace the swarm's own keys and fencing document with the exported ones and write back seats and inbox.
        source names the snapshot for a restore that ends part way."""
        from scripts.swarm import fencing

        if restore_parts.on_records(self.redis):
            return restore_parts.run(self, slug, state, source)
        with self.redis.pipeline() as pipe:
            pipe.delete(*self.redis.scan_iter(match=self.key(slug, "*")), *state["keys"])
            pipe.delete(*restore_parts.marks(self, slug))
            pipe.delete(self.seats.legacy_listed(slug), self.seats.exits_listed(slug), self.memory.learned_listed(slug))
            for key, entry in state["keys"].items():
                write_back(pipe, key, entry)
            for key, found in state["members"].items():
                pipe.sadd(key, *found)
            for key, ends in state.get("endings", {}).items():
                if ends:
                    pipe.zadd(key, ends)
            pipe.execute()
        fencing.replace(self, slug, state.get("fencing"))
        self.names.names_state.restore(state.get("names", {}))
        self.ensure_code(slug)


def _fields(config):
    return {
        k: json.dumps(v) if isinstance(v, (dict, list)) else "" if v is None else str(v)
        for k, v in asdict(config).items()
    }


def _ranged(config: SwarmConfig, changes: dict[str, Any]) -> SwarmConfig:
    """The config with its lane efforts lowered into a changed range and its edges normalised, or a SwarmError."""
    if {"effort_min", "effort_max"} & set(changes):
        config = replace(config, lanes=effort_range.lowered((config.effort_min, config.effort_max), config.lanes))
    if not {"lanes", "effort_min", "effort_max"} & set(changes):
        return config
    if refused := effort_range.refusal((config.effort_min, config.effort_max), config.lanes):
        raise SwarmError(refused)
    low, high = (effort_range.level(edge) for edge in (config.effort_min, config.effort_max))
    return replace(config, effort_min=low, effort_max=high)


def _written(config: SwarmConfig, changes: dict[str, Any]) -> dict[str, str]:
    """The serialised config fields an update writes: the fields it names, plus the effort edges and the lanes they
    lower when lanes or effort change."""
    named = set(changes)
    if {"lanes", "effort_min", "effort_max"} & named:
        named |= {"lanes", "effort_min", "effort_max"}
    return {k: v for k, v in _fields(config).items() if k in named}


def _whole(raw):
    return int(raw) if raw else None


def master_hive_list(value: str) -> list[str]:
    """The master hives the set command names as a comma list; none or empty clears the list."""
    return [] if value.strip() == "none" else [hive.strip() for hive in value.split(",") if hive.strip()]


def _master_hive_changes(changes: dict[str, Any]) -> dict[str, Any]:
    """The config changes with a master hive list given as the set command's text read into hive names."""
    hives = changes.get("master_hives")
    return {**changes, "master_hives": master_hive_list(hives)} if isinstance(hives, str) else changes


def _check_master_hives(hives: list[str]) -> None:
    """Refuse a master hive list with a malformed or repeated hive name."""
    from scripts.hive.registry import HIVE_ID

    if any(not HIVE_ID.fullmatch(hive) for hive in hives) or len(set(hives)) != len(hives):
        raise SwarmError("master hives must be distinct hive names")


_DECODE: dict[str, Callable[[Any], Any]] = {
    "string": lambda raw: raw,
    "hash": lambda raw: dict(zip(raw[::2], raw[1::2])),
    "list": lambda raw: raw,
    "set": sorted,
    "zset": lambda raw: [(member, float(score)) for member, score in zip(raw[::2], raw[1::2])],
}
_WRITE = {
    "string": lambda pipe, key, value: pipe.set(key, value),
    "hash": lambda pipe, key, value: pipe.hset(key, mapping=value),
    "list": lambda pipe, key, value: pipe.rpush(key, *value),
    "set": lambda pipe, key, value: pipe.sadd(key, *value),
    "zset": lambda pipe, key, value: pipe.zadd(key, dict(value)),
}
EXPORTED_TYPES = frozenset(_WRITE)


def write_back(pipe: Any, key: str, entry: dict[str, Any]) -> None:
    """Stage an exported key with its time to live; the key must be gone before."""
    _WRITE[entry["type"]](pipe, key, entry["value"])
    if entry["ttl_ms"] > 0:
        pipe.pexpire(key, entry["ttl_ms"])


def _dump(
    redis: Any, groups: list[tuple[list[str], dict[str, list[str]]]]
) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
    """Every key's type, value and time to live and which candidates each set holds, read in scripts of at most
    DUMP_BATCH keys; a group's keys and set checks share one atomic script so no write lands between two of its reads.
    On NATS records each group is a step of its own, because a step starts over when anything it read changes."""
    from concurrent.futures import ThreadPoolExecutor
    from functools import partial

    dumped: dict[str, dict[str, Any]] = {}
    members: dict[str, list[str]] = {}
    read: list[tuple[dict[str, dict[str, Any]], dict[str, list[str]]]] = []
    if getattr(redis, "on_records", bool)():
        with ThreadPoolExecutor(DUMP_READERS) as pool:
            read += pool.map(partial(_dump_batch, redis), *zip(*groups))
    else:
        for keys, sets in _batches(groups):
            read.append(_dump_batch(redis, keys, sets))
    for rows, found in read:
        dumped.update(rows)
        for key, held in found.items():
            members.setdefault(key, []).extend(held)
    return dumped, members


def _batches(
    groups: list[tuple[list[str], dict[str, list[str]]]],
) -> Iterator[tuple[list[str], dict[str, list[str]]]]:
    """The groups packed in order into batches of at most DUMP_BATCH keys; a group larger than a batch runs alone."""
    keys: list[str] = []
    sets: dict[str, list[str]] = {}
    for group_keys, group_sets in groups:
        if keys and len(keys) + len(group_keys) > DUMP_BATCH:
            yield keys, sets
            keys, sets = [], {}
        keys.extend(group_keys)
        for key, candidates in group_sets.items():
            sets.setdefault(key, []).extend(candidates)
    if keys:
        yield keys, sets


def _raw(commands: "Commands", kind: str, key: str) -> Any:
    """What DUMP_KEYS answers for a key of this kind."""
    if kind == "string":
        return commands.get(key)
    if kind == "hash":
        return [word for pair in commands.hgetall(key).items() for word in pair]
    if kind == "list":
        return commands.lrange(key, 0, -1)
    if kind == "set":
        return commands.smembers(key)
    if kind == "zset":
        return [word for pair in commands.zrange(key, 0, -1, withscores=True) for word in pair]
    return None


def _dump_batch(
    redis: Any, keys: list[str], sets: dict[str, list[str]]
) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
    """Every key's type, value and time to live and which candidates each set holds, read in one atomic script so no
    write lands between two reads."""
    pairs = [(key, candidates) for key, candidates in sets.items() if candidates]
    flat = [word for _, candidates in pairs for word in (str(len(candidates)), *candidates)]

    def body(commands: "Commands") -> list[Any]:
        rows = [(kind := commands.type(key), _raw(commands, kind, key), commands.pttl(key)) for key in keys]
        held = [compress(words, commands.smismember(key, words)) for key, words in pairs]
        return [rows, [[*found] for found in held]]

    rows, found = step(redis, body, Script(DUMP_KEYS, (*keys, *(key for key, _ in pairs)), (len(keys), *flat)))
    dumped = {}
    for key, (kind, raw, ttl_ms) in zip(keys, rows):
        if kind in _DECODE:
            dumped[key] = {"type": kind, "value": _DECODE[kind](raw), "ttl_ms": max(int(ttl_ms), 0)}
    members = {key: held for (key, _), held in zip(pairs, found) if held}
    return dumped, members


def _inbox_group(mail: InboxStore, address: str) -> tuple[list[str], dict[str, list[str]]]:
    """The keys of one inbox address, its items and journal, with its checks in the shared waiting, indexed,
    open-indexed, reopened exits and wake sets, so one script reads them together."""
    keys, _ = mail.keys_at([address])
    item = mail.key("item", "")
    sets = {mail.key(shared): [address] for shared in ("waiting", "indexed", "open-indexed", REOPENED_EXITS)}
    sets[mail.key("wake-outbox")] = [key.removeprefix(item) for key in keys if key.startswith(item)]
    return keys, sets


def redis_url(environ):
    from scripts.swarm_ledger import ledger_link

    if not ledger_link.local_mode(environ) and environ.get("AGENTIHOOKS_HIVE_REDIS_URL"):
        return environ["AGENTIHOOKS_HIVE_REDIS_URL"]
    return environ.get("AGENTIHOOKS_SWARM_REDIS_URL") or DEFAULT_URL


def child_environ(environ: Mapping[str, str] = os.environ) -> dict[str, str]:
    """environ for a child process, with the Redis this process uses named, unless its keys follow the gate to NATS."""
    return dict(environ) if on_records(environ) else {**environ, "AGENTIHOOKS_SWARM_REDIS_URL": redis_url(environ)}


def redis_client(environ: Any = None) -> Any:
    import os

    import hooks.config  # noqa: F401  loads ~/.agentihooks/*.env, where REDIS_URL lives
    from scripts.storage.errors import LoginRefused
    from scripts.storage.redis_backend import redis

    environ = os.environ if environ is None else environ
    _adopt_saved_member(environ)
    url = redis_url(environ)
    try:
        return _pinged(redis, url)
    except LoginRefused:
        if url != environ.get("AGENTIHOOKS_HIVE_REDIS_URL"):
            raise
    return _hive_recovered(redis, environ, url)


def _adopt_saved_member(environ):
    from urllib.parse import urlsplit

    from scripts.hive import cli
    from scripts.swarm_ledger import ledger_link

    if ledger_link.local_mode(environ):
        return
    saved = cli.saved_member(environ)
    url, current = saved.get("AGENTIHOOKS_HIVE_REDIS_URL"), environ.get("AGENTIHOOKS_HIVE_REDIS_URL")
    # A rejoined hive keeps its old member in the process env, whose Redis user may still answer elsewhere.
    if url and current and urlsplit(url).username != urlsplit(current).username:
        environ.update(saved)


def _hive_recovered(redis: Any, environ: Any, refused: str) -> Any:
    from scripts.hive import auth, cli
    from scripts.storage.errors import LoginRefused

    # One refresh per host: a second would retire the password the first just saved.
    with cli.refresh_lock(environ):
        saved = cli.saved_redis_url(environ)
        if saved not in (None, refused):
            try:
                client = _pinged(redis, saved)
            except LoginRefused:
                pass
            else:
                environ.update(cli.saved_member(environ))
                return client
        try:
            cli.refresh_env(environ)
        except auth.HiveError as exc:
            raise LoginRefused(f"the hive Redis credential was refused and the hive refused a refresh ({exc})") from exc
    return _pinged(redis, environ["AGENTIHOOKS_HIVE_REDIS_URL"])


@lru_cache(maxsize=8)
def _pooled_client(factory: Callable[..., Any], url: str, _pid: int) -> Any:
    return following(factory(url, decode_responses=True, socket_connect_timeout=3, socket_timeout=10), url)


def following(client: Any, url: str = DEFAULT_URL) -> Any:
    """client, or one that follows the swarm's keys to NATS in a process that is on the records. url is the address
    client was opened at; one that is not the default was named, as the process's own settings may not say."""
    if not on_records(os.environ if url == DEFAULT_URL else {**os.environ, "AGENTIHOOKS_SWARM_REDIS_URL": url}):
        return client
    if hook_process.active:
        return hook_process.follow(client)
    try:
        from scripts.inbox import record_client
    except ImportError as error:
        raise hook_process.lacking(error) from error

    return record_client.StoreClient(client, record_client.open_records)


def _pinged(redis, url):
    client = _pooled_client(redis.Redis.from_url, url, os.getpid())
    client.ping()
    return client


def shared_client() -> Any:
    """The client of a reader that goes on without the swarm's keys: the one at REDIS_URL, or the store's own, which
    follows the keys to NATS, in a process that has the records switched on. None when nothing answers."""
    if not on_records():
        from hooks._redis import get_redis

        return get_redis()
    from scripts.storage.errors import StoreError

    try:
        return redis_client()
    except StoreError:
        return None


def connect(environ: Any = None) -> RedisStore:
    from scripts.storage.errors import StoreError

    try:
        return RedisStore(redis_client(environ))
    except StoreError as exc:
        raise Unreachable(f"Redis is unreachable ({exc}); the swarm refuses to run without it") from exc


def store_errors() -> tuple[type[BaseException], ...]:
    from scripts.storage.errors import StoreError

    return (StoreError,)
