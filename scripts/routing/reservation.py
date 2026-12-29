import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hooks.context import account_sessions
from hooks.context.account_sessions import INTERACTIVE_PREFIX
from scripts import seat_priority
from scripts.inbox.record_step import step
from scripts.routing import master_account
from scripts.routing.slots import API, account_key

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands

WORKER_WEEK_LEFT = 70.0
WORKER_REASON = "reserved master slot: workers stop at 70% of the week left"
MASTER_LEAVES = 98.0
MASTER_NAME = "master@"
SLAVE_NAME = "slave@"
AGENT_NAME = "AGENTIHOOKS_AGENT_NAME"
PRIMARY_RESERVE_ENV = "AGENTIHOOKS_PRIMARY_LOGIN_RESERVE_PCT"
PRIMARY_RESERVE_DEFAULT = 2.0


def primary_login() -> str:
    """The operator's first claude ai login: rank zero of AGENTIHOOKS_MASTER_LOGIN_ORDER."""
    from scripts import master_claude_login as login

    ranks = login.preferred()
    return next((name for name, rank in ranks.items() if rank == 0), "")


def primary_reserve_pct(environ: Mapping[str, str]) -> float:
    try:
        return float(environ[PRIMARY_RESERVE_ENV])
    except (KeyError, ValueError):
        return PRIMARY_RESERVE_DEFAULT


def master_week_floor(environ: Mapping[str, str]) -> float:
    """The week percent left at which the primary login closes: the configured reserve, or the week complement of
    the quota hook's handoff line, whichever reserves more room."""
    from hooks import config

    return max(primary_reserve_pct(environ), 100.0 - config.QUOTA_HANDOFF_WEEK_PCT)


def master_leaves() -> float:
    """The week used percent at which a master leaves any claude ai login: the master ceiling or the quota hook's
    week handoff line, whichever comes first."""
    from hooks import config

    return min(MASTER_LEAVES, config.QUOTA_HANDOFF_WEEK_PCT)


def primary_reserved(slug: str, week_left: float | None, environ: Mapping[str, str]) -> bool:
    """Whether `slug` is the primary claude ai login with its week at or under the master week floor: nothing new
    places there."""
    primary = primary_login()
    return (
        bool(primary)
        and week_left is not None
        and account_key(slug) == account_key(primary)
        and week_left <= master_week_floor(environ)
    )


def primary_login_ceiling(account: str, environ: Mapping[str, str]) -> float | None:
    """The week-used percent at which a master on the primary login must hand off, or None off that login."""
    primary = primary_login()
    if not primary or account_key(account) != account_key(primary):
        return None
    return 100.0 - primary_reserve_pct(environ)


@dataclass(frozen=True)
class SlotGate:
    """The master accounts closed to workers at the worker line; ``answered`` is false when they are the wide hold of a
    failed look up of the live masters, and ``failure`` then says why it failed."""

    harness: str
    accounts: frozenset[str]
    answered: bool = field(default=True, compare=False)
    failure: str = field(default="", compare=False)

    @property
    def reason(self) -> str:
        return WORKER_REASON

    def closes(self, slug: str, week_left: float | None) -> bool:
        return account_key(slug) in self.accounts and week_left is not None and week_left <= WORKER_WEEK_LEFT

    def closes_row(self, harness: str, kind: str, slug: str, week_left: float | None) -> bool:
        return harness == self.harness and kind != API and self.closes(slug, week_left)


def slot_gate(harness: str, environ: Mapping[str, str]) -> SlotGate:
    from scripts.events import state
    from scripts.storage.errors import StoreError
    from scripts.swarm.store import Unreachable

    answered, failure = True, ""
    try:
        try:
            accounts = master_account.load_live(environ)
        except (Unreachable, StoreError, *state.unavailable(environ)) as error:
            answered, failure = False, str(error) or type(error).__name__
            accounts = master_account.load_logins(environ)
        held = frozenset(account_key(each.slug) for each in accounts if each.harness == harness)
        return SlotGate(harness, held, answered, failure)
    except (OSError, StoreError) as error:
        return SlotGate(harness, frozenset(), answered=False, failure=failure or str(error))


def _session(harness: str, pid: int, proc: Path) -> bool:
    if harness == "codex":
        return account_sessions._is_codex_session(pid, proc)
    return account_sessions._is_interactive_claude(pid, proc)


def interactive_sessions(harness: str, slug: str, proc: Path = account_sessions._PROC) -> int:
    marker = f"{INTERACTIVE_PREFIX}{slug}"
    try:
        pids = [int(entry.name) for entry in proc.iterdir() if entry.name.isdigit()]
    except OSError:
        return 0
    return sum(1 for pid in pids if _session(harness, pid, proc) and marker in account_sessions._env_names(pid, proc))


def is_master_session(environ: Mapping[str, str]) -> bool:
    if any(name.startswith(INTERACTIVE_PREFIX) for name in environ):
        return True
    return AGENT_NAME in environ and environ[AGENT_NAME].startswith((MASTER_NAME, SLAVE_NAME))


REPORT_MS = 90_000
EXITED_MS = 45_000


@dataclass(frozen=True)
class _Launch:
    """One change of a launch slot: one method for each mode, called by the mode's name."""

    listed: str
    root: str
    slot: str
    execution: str
    cap: int
    ttl_ms: int
    previous: str
    heartbeats: Mapping[str, int]
    request: seat_priority.Request | None = None

    def row_key(self, execution: str) -> str:
        return f"{self.root}:launch-slot:{execution}"

    def held(self, commands: "Commands") -> dict[str, str]:
        raw = commands.get(self.row_key(self.execution))
        return json.loads(raw) if raw else {}

    def store(self, commands: "Commands", row: dict[str, str], life_ms: int) -> None:
        commands.set(self.row_key(self.execution), json.dumps(row), px=life_ms)

    def release(self, commands: "Commands") -> int:
        held = self.held(commands)
        if not held or held["state"] == "exited":
            return 0
        self.store(commands, {**held, "state": "exited"}, EXITED_MS)
        return 1

    def ack(self, commands: "Commands") -> int:
        held = self.held(commands)
        if held:
            if held["state"] in ("exited", "live"):
                return int(held["state"] == "live")
        elif not self.slot:
            return 0
        else:
            commands.sadd(self.listed, self.execution)
        self.store(commands, {"slot": self.slot, **held, "state": "live"}, self.ttl_ms)
        return 1

    def glanced(self, commands: "Commands") -> tuple[dict[str, str | None], dict[str, str | None]]:
        """The session reports of the hives with a fresh heartbeat and the row of every listed execution, of one moment.
        Heartbeats write both all the time, so the commit checks only the rows a reservation may drop: the expired ones
        and the one it replaces."""
        now, others = commands.now_ms(), [*commands.smembers(self.listed)]
        fresh = [hive for hive, heartbeat in self.heartbeats.items() if heartbeat > 0 and now - heartbeat <= REPORT_MS]
        reports = [f"{self.root}:hive:{hive}:sessions" for hive in fresh]
        found = commands.glance([*reports, *(self.row_key(other) for other in others)])
        rows = dict(zip(others, found[len(reports) :]))
        dropped = [other for other, raw in rows.items() if not raw or other == self.previous]
        return dict(zip(fresh, found)), rows | {other: commands.get(self.row_key(other)) for other in dropped}

    def reported(self, reports: Mapping[str, str | None]) -> tuple[int, set[str]]:
        """The sessions the reports of the hives name on the slot, in any spelling, and their executions. A report that
        cannot be read names none, so the rows of its executions count."""
        from scripts.swarm import agent_lists

        used, seen = 0, set[str]()
        spellings = dict.fromkeys((self.slot, self.slot.replace("-", "_"), self.slot.replace("_", "-")))
        for report in (agent_lists.parsed(hive, raw)[0] or {} for hive, raw in reports.items()):
            for name in spellings:
                used += report.get(name, 0)
                seen.update(report.get("_executions", {}).get(name, ()))
        return used, seen

    def reserve(self, commands: "Commands") -> list[int]:
        reports, rows = self.glanced(commands)
        (used, seen), held, replaced = self.reported(reports), self.held(commands), False
        for other, raw in rows.items():
            if not raw:
                commands.srem(self.listed, other)
                continue
            row = json.loads(raw)
            if row["slot"] != self.slot:
                continue
            if row["state"] == "exited":
                used -= other in seen
            elif other == self.previous and row["state"] == "reserved" and other not in seen:
                replaced = True
            else:
                used += other not in seen
        request = self.request or seat_priority.Request("", self.execution, "eng")
        decision = seat_priority.decide(
            commands,
            request,
            seat_priority.Resource(
                f"account:{self.slot}", used, self.cap, int(bool(held) and held["state"] != "exited")
            ),
            now_ms=commands.now_ms(),
        )
        if not decision.allowed:
            return [0, used]
        if held:
            return [int(held["slot"] == self.slot and held["state"] != "exited"), used]
        if replaced:
            commands.delete(self.row_key(self.previous))
            commands.srem(self.listed, self.previous)
        self.store(commands, {"slot": self.slot, "state": "reserved"}, self.ttl_ms)
        commands.sadd(self.listed, self.execution)
        return [1, used]


@dataclass(frozen=True)
class SlotReading:
    accepted: bool
    sessions: int


@dataclass(frozen=True)
class LaunchSlots:
    redis: object

    def _call(
        self,
        mode: str,
        slot: str,
        execution: str,
        cap: int,
        ttl_ms: int,
        previous: str = "",
        request: seat_priority.Request | None = None,
    ) -> Any:
        from scripts.hive import registry
        from scripts.swarm.keyspace import ROOT

        heartbeats = (
            {hive["id"]: hive["heartbeat_at"] for hive in registry.hives(self.redis)} if mode == "reserve" else {}
        )
        if mode == "reserve":
            request = request or seat_priority.recorded(self.redis, execution)
        launch = _Launch(f"{ROOT}:launch-slots", ROOT, slot, execution, cap, ttl_ms, previous, heartbeats, request)
        return step(self.redis, getattr(launch, mode), (launch.listed, launch.row_key(execution), seat_priority.WAITS))

    def reserve(self, slot: str, execution: str, cap: int, ttl_ms: int, previous: str = "") -> bool:
        return self.reserve_reading(slot, execution, cap, ttl_ms, previous).accepted

    def reserve_reading(
        self,
        slot: str,
        execution: str,
        cap: int,
        ttl_ms: int,
        previous: str = "",
        *,
        request: seat_priority.Request | None = None,
    ) -> SlotReading:
        if type(cap) is not int or cap < 0 or type(ttl_ms) is not int or not 0 < ttl_ms <= 300000:
            raise ValueError("invalid launch slot cap or lifetime")
        accepted, used = self._call("reserve", slot, execution, cap, ttl_ms, previous, request)
        return SlotReading(bool(accepted), used)

    def acknowledge(self, execution: str, slot: str = "") -> bool:
        """A named slot records a row that expired before its acknowledgement was read as live again."""
        return bool(self._call("ack", slot, execution, 0, 45000))

    def release(self, execution: str) -> bool:
        return bool(self._call("release", "", execution, 0, 0))

    def counts(self, seen: set[str] | None = None) -> dict[str, int]:
        import json

        from scripts.swarm.keyspace import ROOT

        counts: dict[str, int] = {}
        for execution in self.redis.smembers(f"{ROOT}:launch-slots"):
            raw = self.redis.get(f"{ROOT}:launch-slot:{execution}")
            if raw is None:
                self.redis.srem(f"{ROOT}:launch-slots", execution)
                continue
            row = json.loads(raw)
            reported = execution in (seen or set())
            delta = -int(reported) if row["state"] == "exited" else int(not reported)
            if delta:
                slot = row["slot"]
                counts[slot] = counts.get(slot, 0) + delta
        return counts

    def refresh(self, executions: list[str], ttl_ms: int = 45000) -> None:
        import json

        from scripts.swarm.keyspace import ROOT

        for execution in executions:
            key = f"{ROOT}:launch-slot:{execution}"
            raw = self.redis.get(key)
            if raw is not None and json.loads(raw)["state"] == "live":
                self.redis.pexpire(key, ttl_ms)

    def refresh_reported(self, now_ms: int) -> None:
        """Keep each live hive's reported rows of executions placed on that hive alive across two controller ticks,
        for members, whose Redis users cannot refresh them. A hive whose report cannot be read keeps the row of every
        execution placed on it."""
        from scripts.hive import registry
        from scripts.swarm import agent_lists, lease
        from scripts.swarm.store import RedisStore

        store = RedisStore(self.redis)
        placed = {agent.execution_id: agent.hive for slug in store.slugs() for agent in store.agents(slug)}
        for hive in registry.hives(self.redis):
            if registry.live(hive, now_ms):
                report, readable = agent_lists.processes(self.redis, hive["id"])
                reported = [execution for ids in (report or {}).get("_executions", {}).values() for execution in ids]
                running = reported if readable else placed
                self.refresh(
                    [execution for execution in running if placed.get(execution) == hive["id"]], 2 * lease.tick_ms()
                )
