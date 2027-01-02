"""Swarm agents as herdr panes: spawn through init-agent, find live ones by name, retire by the process recorded at
spawn."""

import functools
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

from scripts import agent_choice, front_door_route, master_claude_login, proof_own_ledger, seat_priority
from scripts.handoff import envelope
from scripts.hive import launch_steps
from scripts.init_agent import PREDECESSOR
from scripts.profiles import binding, plugins
from scripts.routing import native_login
from scripts.swarm import (
    affinity,
    brain_binding,
    capacity,
    default_models,
    effort_range,
    expert_launch,
    host_budget,
    lane_lines,
    launches,
    live_binding,
    master_pin,
    model_pick,
    naming,
    overlays,
    priming_trace,
    profile_choice,
    prompt,
    reaper,
    remote_control,
    seat_classes,
    slave_login,
    timing,
)
from scripts.swarm.checkpoints import SWARM_HOME
from scripts.swarm.pane import (
    PaneObservation,
    content_refusal,
    provider_error,
    provider_error_id,
    refusal_input,
    selection_prompt,
    typed_input,
)
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmConfig, connect
from scripts.swarm.tick import Placed, SpawnError
from scripts.swarm_v2 import front_door, slave_seats

MASTER_LANES = frozenset({MASTER, SLAVE})
SPAWN_TIMEOUT_S = 300
RESUME_CHECKS, RESUME_CHECK_S = 30, 2
STARTED_ROUTES = ("routed", "bare", "direct")
AUTO = "auto"
PICKED_LANES = ("eng", "ci", "review")
PLAN_MODE = ["--permission-mode", "plan"]
REMOTE_PANE = "a remote agent's pane lives on its worker herdr server, never on the local one"
NO_HERDR_SERVER = "no herdr server is running"
MANAGED_RESUME = "unsupported resume: a managed Codex execution continues through its supervised server"
TICK_ONLY = ("SWARM_SECRET", "AGENTIHOOKS_LEDGER_AGENT_TOKEN", proof_own_ledger.SETTING)
REPO_VARIABLE = "AGENTIHOOKS_SWARM_REPO"


def _outbox_folder(environ: Mapping[str, str]) -> Path:
    from scripts.inbox import outbox

    return Path(environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks") / outbox.FOLDER


def codex_plan_mode(environ: Mapping[str, str], checkout: str) -> list[str]:
    from scripts.hive import daemon

    home = Path(environ.get("HOME") or Path.home())
    ledger = Path(environ.get("LEDGER_DIR") or home / "development-ledger").expanduser()
    outbox = _outbox_folder(environ)
    worktrees = Path(environ.get("WORKTREE_ROOT") or home / "dev" / "worktrees")
    roots = (
        ledger,
        home / ".agentihooks" / "swarm",
        home / "scratchpad",
        outbox.with_name("ledger-exports"),
        outbox,
        daemon.common_gitdir(Path(checkout)).resolve(),
        worktrees,
        Path(tempfile.gettempdir()),
    )
    grants = ", ".join(f'{json.dumps(str(root))}="write"' for root in roots)
    return [
        "-c",
        f'permissions.planner={{extends=":read-only", network={{enabled=true}}, filesystem={{{grants}}}}}',
        "-c",
        'default_permissions="planner"',
    ]


def _codex_planner(environ: Mapping[str, str], checkout: str) -> list[str]:
    """The planner profile, with the outbox folder it grants created first: the planner cannot create it itself."""
    _outbox_folder(environ).mkdir(parents=True, exist_ok=True)
    return codex_plan_mode(environ, checkout)


def _bin():
    return shutil.which("agentihooks") or str(Path(sys.argv[0]).resolve())


def parse_fields(text):
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line and not line.startswith(" "))


def _ledger_token(slug, name):
    from scripts.swarm_ledger.authority_context import secret as trusted_secret

    secret = trusted_secret()
    if not secret:
        return {}
    from scripts.swarm_ledger.ledger_authority import agent_token

    return {"AGENTIHOOKS_LEDGER_AGENT_TOKEN": agent_token(secret, slug, name)}


def proof_ledger(config: SwarmConfig, store: RedisStore | None = None) -> dict[str, str]:
    """The setting that lets a proof swarm work on the live ledger: for a proof made in the shared ledger folder and for
    one the controller made; nothing for any other swarm."""
    if not naming.PROOF_RE.fullmatch(config.slug):
        return {}
    if config.scratch:
        store = connect() if store is None else store
        if not store.redis.exists(store.key(config.slug, proof_own_ledger.SERVED_KEY)):
            return {}
    return {proof_own_ledger.SETTING: proof_own_ledger.SERVED}


def _set(value):
    return "" if value in (None, "", AUTO) else value


def _required(want: str, task: dict[str, Any]) -> str:
    required: str = task.get("requires_harness", "")
    if required and want and want != required:
        raise SpawnError(f"lane harness {want} cannot run a task that requires {required}", "unsupported")
    return want or required


def _off_requirement(saved: dict[str, Any], task: dict[str, Any], admitted: bool) -> bool:
    required: str | None = task.get("requires_harness")
    off = bool(required and saved and saved.get("harness") != required)
    if off and admitted:
        raise SpawnError(
            f"admitted {saved['harness']} launch cannot run a task that requires {required}", "unsupported"
        )
    return off


def _prefer(profile, avoid):
    order = profile_choice.preferred(profile)
    if not avoid:
        return order
    return tuple(harness for harness in (order or agent_choice.AGENTS) if harness != avoid)


def _model_args(
    agent: str,
    chosen: Mapping[str, Any],
    environ: dict[str, str],
    bounds: tuple[str, ...],
    preserve: bool = False,
) -> list[str]:
    from scripts.init_agent import model_effort, model_flags

    model, effort = model_effort(agent, [], environ)
    saved = _set(chosen.get("effort")) or effort
    effort = saved if chosen.get("source") == expert_launch.SOURCE else effort_range.clamp(agent, saved, bounds)
    if (
        not preserve
        and chosen.get("source") == model_pick.BAND
        and chosen.get("model") == model_pick.SONNET
        and effort != model_pick.SONNET_EFFORT
    ):
        raise SpawnError(
            f"unsupported automatic Sonnet: the swarm range must allow {model_pick.SONNET_EFFORT}", "unsupported"
        )
    return model_flags(agent, _set(chosen.get("model")) or model, effort)


def preserves_effort(recorded: bool, lane: str) -> bool:
    return recorded and lane not in MASTER_LANES


def _lane_default(lane: str, agent: str, chosen: dict[str, Any], config: Any = None) -> model_pick.ModelPick:
    if lane == MASTER:
        return model_pick.master(config, agent)
    model = default_models.model(config, agent)
    return model_pick.ModelPick(
        model_pick.suited(agent, _set(chosen.get("model")) or model, model), chosen.get("effort")
    )


def herdr_call(args: list[str]) -> dict[str, Any]:
    """Run one herdr command, holding a host herdr slot so at most six run at once."""
    from scripts.herdr_host import _cli, binary
    from scripts.tick import pool

    with pool.limit("herdr"):
        if args[:2] == ["pane", "read"]:
            done = subprocess.run([binary(), *args], capture_output=True, text=True, timeout=30, check=True)
            return {"text": done.stdout}
        return _cli(args, dict(os.environ))


def herdr_target(name):
    from scripts.herdr_host import agent_name

    return agent_name(name)


def pane_target(agent):
    return agent.pane_id or herdr_target(agent.name)


def _titled(seated: seat_classes.Seated, forced: Sequence[str]) -> list[str]:
    """The title of a launch: a master's on any harness, another class's only on its claude ai login."""
    return ["--title", seated.title] if seated.title and (forced or seat_classes.profile_login(seated.name)) else []


def _named(seated: seat_classes.Seated, profile: str, name: str) -> tuple[str, str]:
    """The profile and name the login route judges a launch by; a master is one whatever profile it wears."""
    return (seated.name, seated.title) if seat_classes.profile_login(seated.name) else (profile, name)


def _unchosen(login: str) -> str:
    """The harness when no account of any harness is found: a seat on a login slot still has the Claude login."""
    return "claude" if seat_classes.slotted(login) else ""


def _login_harness(lane: str, task: dict[str, Any], login: str = "") -> str:
    """The harness of a seat on a login slot nothing names one for: Claude while a claude ai login is stored here, else
    undecided. A slave keeps the one of its assignment, complete or not."""
    if lane == SLAVE:
        return (task.get("launch_assignment") or {}).get("harness", "")
    return "claude" if seat_classes.slotted(login) and master_claude_login.logins() else ""


def _login_wait(seated: seat_classes.Seated, forced: Sequence[str]) -> None:
    """Refuse a start on a login slot while every stored login is used up. A master's own launch finds its slot."""
    if forced and not seat_classes.profile_login(seated.name) and (why := seat_classes.blocker(seated.login)):
        raise SpawnError(why, "unavailable")


def _launch_records(name):
    from scripts.codex_session.attach import launch_records

    return launch_records(name, dict(os.environ))


def _opened_pane(name, since_ms):
    found = sorted(
        (r for r in _launch_records(name) if r.launched_at >= since_ms), key=lambda record: record.launched_at
    )
    return found[-1].pane_id if found else ""


def _owns(found, agent):
    """A pane belongs to the agent when it carries the agent's herdr name or its 32 character cut, or is unnamed and
    holds no other conversation."""
    name = found.get("name")
    if name:
        return name in (agent.name, herdr_target(agent.name), agent.name[:32])
    own = _conversation_id(found.get("agent_session"))
    return not own or not agent.conversation_id or own == agent.conversation_id


def _conversation_id(session):
    if not isinstance(session, dict) or session.get("kind") != "id":
        return ""
    return session.get("value") or ""


def _registered_conversations(found):
    """Each named session's main conversation id by herdr pane name; a sub-agent id is no UUID and never counts."""
    ids = {}
    for session in found:
        try:
            uuid.UUID(session.session_id)
        except ValueError:
            continue
        if session.name:
            ids.setdefault(herdr_target(session.name), session.session_id)
    return ids


def _recorded_revision(saved):
    return saved.get("bundle_revision") or saved.get("profile_decision", {}).get("bundle_revision")


def _pinned(worn, revision):
    if not worn:
        return []
    if not revision:
        raise SpawnError("an overlay launch needs the bundle commit it renders from, and none was recorded")
    return ["--bundle-revision", revision]


def _slot_room(
    task: dict[str, Any],
    harness: str,
    account: str | None,
    priority: seat_priority.Request | None = None,
) -> bool:
    if not (account and task.get("account_slot_hive")):
        return bool(account)
    from scripts.hive import account_slots

    try:
        return account_slots.room(
            task["account_slot_hive"],
            task["execution_id"],
            harness,
            account,
            **({"priority": priority} if priority is not None else {}),
        )
    except account_slots.Unavailable as exc:
        raise SpawnError(str(exc), "unavailable") from exc


def _predecessor(task):
    conversation = (task.get("handoff_envelope") or {}).get("conversation_id")
    return conversation if task.get("transfer") and conversation != envelope.UNKNOWN else None


def _command(action, agent, text="", nonce=""):
    from scripts.hive.orders import CommandOrder

    order_id = f"{action}:{agent.execution_id}:{agent.generation}" + (f":{nonce}" if nonce else "")
    slug = agent.seat.rpartition("@")[2]
    return CommandOrder(order_id, action, slug, agent.name, agent.execution_id, agent.generation, text)


def _carries(pid, name):
    from scripts.swarm.naming import resolve_name
    from scripts.terminate_agent import agent_environ

    carried = agent_environ(pid, ("AGENTIHOOKS_AGENT_NAME",))[0]
    return bool(carried) and (carried == name or resolve_name(carried) == name)


def _pane_process(agent):
    from scripts.herdr_host import server_socket
    from scripts.terminate_agent import herdr_pane, sessions

    socket = server_socket(dict(os.environ))
    owned = []
    for session in sessions():
        pane, target_socket = herdr_pane(session.process.pid)
        if (
            session.name == agent.name
            and pane == agent.pane_id
            and server_socket({"HERDR_SOCKET_PATH": target_socket}) == socket
        ):
            owned.append(session.process)
    return min(owned, key=lambda process: process.start_time, default=None)


def _named_process(agent):
    from scripts.herdr_host import server_socket
    from scripts.terminate_agent import agent_environ, resolve, sessions, validate

    items = sessions()
    try:
        session = resolve(items, agent.name, agent.harness or "any")
        validate(session, items)
    except ValueError:
        return None
    keys = ("HERDR_PANE_ID", "HERDR_SOCKET_PATH", "AGENTIHOOKS_SWARM_TASK")
    pane, socket, task = agent_environ(session.process.pid, keys)
    if not task or task != agent.task or agent.pane_id and pane != agent.pane_id:
        return None
    if socket and server_socket({"HERDR_SOCKET_PATH": socket}) != server_socket(dict(os.environ)):
        return None
    return session.process


def _validation(fields: dict, profile: str, agent: str, timeout: float) -> dict:
    if fields.get("profile_validation") != "pending":
        return binding.fields(fields, profile, agent)
    if not fields.get("profile_report"):
        raise ValueError("pending profile validation names no request")
    return {
        "state": "pending",
        "report": fields["profile_report"],
        "profile": profile,
        "harness": agent,
        "account": fields.get("account", ""),
        "deadline_ms": int(timeout * 1000),
    }


def _routed(fields: dict) -> bool:
    """Only a deferred launch reports a pending profile validation, and it returns before its route."""
    return fields.get("route_status") in STARTED_ROUTES or (
        fields.get("route_status") == "pending" and fields.get("profile_validation") == "pending"
    )


def deferring(herdr: "HerdrRuntime") -> "HerdrRuntime":
    herdr.defer_master_canary = True
    return herdr


def worker_runtime() -> "HerdrRuntime":
    """A herdr runtime for hive worker spawns, reading the Claude cap the hub admits those workers by."""
    herdr = HerdrRuntime()
    herdr.quota_accounts = capacity.worker_accounts
    return herdr


class HerdrRuntime:
    quota_accounts: Callable[..., list] | None = None
    pass_memo: dict | None = None
    _quota_spawn_owned: bool = False

    def __init__(
        self,
        home: Path = SWARM_HOME,
        run: Callable[..., Any] = subprocess.run,
        choose: Callable[[str, dict[str, str]], tuple[str, str]] | None = None,
        herdr: Callable[..., Any] = herdr_call,
        defer_master_canary: bool = False,
        accounts: list[capacity.Account] | None = None,
    ) -> None:
        self.home, self.run, self.herdr = home, run, herdr
        self.defer_master_canary = defer_master_canary
        self.choose = choose or agent_choice.choose
        self.sleep = time.sleep
        self._binding_pids = {}
        self._managed = {}
        self.refusals = {}
        self.hive = None
        self.end, self.reap = reaper.retire, reaper.reap
        self._quota_previous = {}
        if accounts is not None:
            self._quota_accounts = accounts
        self._host_spent = capacity.no_spawns
        self._quota_pace: Callable[[list[capacity.Account]], capacity.Pace] = capacity.no_pace
        self._quota_reserved: Callable[[str, int], frozenset[str]] = capacity.no_reserved
        self._reserving = threading.Lock()

    def launch_room(self, config):
        if not hasattr(self, "_quota_accounts"):
            return 1
        from scripts.swarm.capacity import free_seats

        return sum(free_seats(row) for row in self._quota_open(""))

    def has_capacity(self, config):
        environ = dict(os.environ)
        if self.quota_accounts is not None:
            self._quota_accounts = self.quota_accounts(environ, time.time(), refresh=False)
        if hasattr(self, "_quota_accounts"):
            from scripts.swarm.capacity import free_seats

            return any(free_seats(row) for row in self._quota_open(""))
        return self.choose("", environ)[1] != agent_choice.ALL_FULL

    def _quota_warned(self):
        from scripts.swarm import quota_handoff

        thresholds = quota_handoff.Thresholds.from_env(dict(os.environ))
        return {
            (row.harness, row.name): window
            for row in self._quota_accounts
            if (window := quota_handoff.trigger(row, thresholds))
        }

    def _quota_open(self, lane: str) -> list[capacity.Account]:
        from scripts.swarm import capacity, quota_handoff

        rows = capacity.unreserved(self._quota_accounts) if lane in MASTER_LANES else self._quota_accounts
        thresholds = quota_handoff.Thresholds.from_env(dict(os.environ))
        return [row for row in rows if not quota_handoff.trigger(row, thresholds)]

    def _quota_refusal(self, agent: str, harnesses: Sequence[str] | None = None) -> str:
        from scripts.swarm.capacity import warning

        harnesses = harnesses or (agent,)
        warned = self._quota_warned()
        reasons = {}
        for row in self._quota_accounts:
            key = (row.harness, row.name)
            if row.harness not in harnesses or key in reasons:
                continue
            if key in warned:
                reason = warning(warned[key])
            elif not row.cap:
                reason = "is closed"
            elif row.sessions >= row.cap:
                reason = f"has all places taken ({row.sessions}/{row.cap})"
            else:
                reason = f"has no place available for this start ({row.sessions}/{row.cap} places taken)"
            reasons[key] = f"{row.harness} {row.name} {reason}"
        details = "; ".join(reasons.values())
        return f"no {' or '.join(harnesses)} account has placeable quota seats" + (f": {details}" if details else "")

    def quota_rows(self, now: float, refresh: bool = False) -> list[capacity.Account]:
        read = self.quota_accounts or capacity.accounts
        return read(dict(os.environ), now, refresh=refresh)

    def quota_snapshot(
        self,
        config: SwarmConfig,
        agents: list[AgentRecord],
        now: float,
        demand: dict | None = None,
        requirements: dict | None = None,
        refresh: bool = False,
        rows: list[capacity.Account] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        from scripts.tick import quota_compute

        self._quota_accounts = self.quota_rows(now, refresh) if rows is None else rows
        self._quota_spawn_owned = False
        self._quota_held = {}
        accounts = self._quota_successor_accounts(requirements) if requirements else None
        if requirements:
            requirements = self._quota_preferring(requirements)
        warned = self._quota_warned()
        previous = self._quota_previous
        now_ms = int(now * 1000)
        inputs = capacity.ScaleInputs(
            self._quota_accounts,
            agents,
            demand,
            self.host,
            previous,
            warned,
            self._host_spent,
            now_ms,
            self._quota_reserved(config.slug, now_ms),
            functools.partial(self._quota_pace, self._quota_accounts),
        )
        host = capacity.granted(capacity.host_room(config, inputs), previous, inputs.now_ms)
        config, scaled = capacity.autoscaled(config, inputs, host)
        config = master_pin.with_declared(replace(config, lanes={"master": {}, **config.lanes}), os.environ)
        numeric = quota_compute.snapshot(
            config,
            self._quota_accounts,
            agents,
            demand,
            requirements,
            accounts,
            warned,
        )
        details = {
            "host": host,
            "held": dict(self._quota_held),
            "master_account": (master_pin.lane(config) or {}).get("account", ""),
        }
        if scaled:
            details["autoscale"] = scaled
        return numeric, details

    def quota_accept(self, decision: dict[str, Any], details: dict[str, Any]) -> dict[str, Any]:
        decision["host"] = details["host"]
        if "autoscale" in details:
            decision["autoscale"] = details["autoscale"]
        for task, reason in details["held"].items():
            decision["reason"] += f"; quota handoff {task} waits: {reason}"
        self._quota_allocations = decision["allocation"]
        if hasattr(self, "_quota_ready_ids"):
            slots = {
                self._quota_ready_ids[lane][slot["index"]]: slot
                for lane, placed in decision["placements"].items()
                for slot in placed
            }
            self._quota_tasks = {task: slot["harness"] for task, slot in slots.items()}
            self._quota_task_accounts = {task: slot["account"] for task, slot in slots.items()}
            decision["tasks"] = dict(self._quota_tasks)
        return decision

    def quota_capacity(
        self,
        config: SwarmConfig,
        agents: list[AgentRecord],
        now: float,
        demand: dict | None = None,
        requirements: dict | None = None,
        refresh: bool = False,
    ) -> dict:
        from scripts.tick import quota_compute

        numeric, details = self.quota_snapshot(config, agents, now, demand, requirements, refresh)
        return self.quota_accept(quota_compute.compute(numeric), details)

    def host(self) -> host_budget.HostSample | host_budget.Room | None:
        return host_budget.controller_host(os.environ)

    def quota_previous(self, decision: dict) -> None:
        self._quota_previous = decision

    def quota_spent(self, counter: Callable[[int], int]) -> None:
        self._host_spent = counter

    def quota_paced(self, reader: Callable[[list[capacity.Account]], capacity.Pace]) -> None:
        self._quota_pace = reader

    def quota_reserved(self, reader: Callable[[str, int], frozenset[str]]) -> None:
        self._quota_reserved = reader

    def quota_requirements(self, config: SwarmConfig, ready: dict) -> dict:
        from scripts.swarm.capacity import _harnesses

        self._quota_ready_ids = {lane: [task["id"] for task in tasks] for lane, tasks in ready.items()}
        self._quota_handoffs = {}
        self._quota_preferred = {}
        requirements = {}
        claude_only = functools.cache(plugins.claude_only)
        for lane, tasks in ready.items():
            options = []
            for task in tasks:
                chosen = config.lanes.get(lane, {})
                saved = task.get("launch_assignment") or (task.get("handoff_envelope") or {}).get("launch") or {}
                if (task.get("handoff_envelope") or {}).get("reason") == "quota" and saved.get("harness"):
                    self._quota_handoffs[lane, len(options)] = (saved["harness"], saved.get("account"))
                profile = (
                    saved.get("profile")
                    or task.get("profile")
                    or chosen.get("profile")
                    or profile_choice.DEFAULT_PROFILES[lane]
                )
                requested = _set(chosen.get("agent"))
                if task.get("requires_harness"):
                    options.append((task["requires_harness"],))
                elif requested:
                    options.append((requested,))
                elif claude_only(profile):
                    options.append(("claude",))
                elif (
                    saved.get("harness") in agent_choice.AGENTS
                    and (task.get("handoff_envelope") or {}).get("reason") != "quota"
                ):
                    self._quota_preferred[lane, len(options)] = agent_choice.preferring(saved["harness"])
                    options.append(agent_choice.AGENTS)
                else:
                    order = profile_choice.preferred(profile)
                    if order and (lane, len(options)) not in self._quota_handoffs:
                        self._quota_preferred[lane, len(options)] = order
                    options.append(_harnesses(config, lane))
            requirements[lane] = options
        return requirements

    def _quota_successor_accounts(self, requirements: Any) -> Any:
        from scripts.swarm import quota_handoff

        thresholds = quota_handoff.Thresholds.from_env(dict(os.environ))
        accounts = {}
        for (lane, index), predecessor in getattr(self, "_quota_handoffs", {}).items():
            harnesses = requirements[lane][index]
            rows = [row for row in self._quota_accounts if row.harness in harnesses]

            def reason(row):
                return quota_handoff.exclusion(row, thresholds, predecessor)

            eligible = [row for row in rows if not reason(row)]
            first = next(
                (h for h in agent_choice.preferring(predecessor[0]) if any(row.harness == h for row in eligible)), None
            )
            accounts.setdefault(lane, {})[index] = {(row.harness, row.name) for row in eligible if row.harness == first}
            if first is None:
                task = self._quota_ready_ids[lane][index]
                self._quota_held[task] = quota_handoff.refusal(
                    predecessor, harnesses, rows, reason, master=lane == MASTER
                )
        return accounts

    def _quota_preferring(self, requirements):
        from scripts.swarm.capacity import free_seats

        room = {
            h: sum(free_seats(row) for row in self._quota_open("") if row.harness == h) for h in agent_choice.AGENTS
        }
        for choice in (choice for options in requirements.values() for choice in options if len(choice) == 1):
            room[choice[0]] -= 1
        narrowed = {lane: list(options) for lane, options in requirements.items()}
        for (lane, index), order in getattr(self, "_quota_preferred", {}).items():
            first = next((h for h in order if h in narrowed[lane][index] and room[h] > 0), None)
            if first:
                narrowed[lane][index] = (first,)
                room[first] -= 1
        return narrowed

    def _quota_eligible(self, harness, lane):
        from scripts.swarm.capacity import free_seats

        return [row for row in self._quota_open(lane) if row.harness == harness and free_seats(row)]

    def _quota_choice(self, agent, reason, fixed, lane):
        if not hasattr(self, "_quota_accounts"):
            return agent, reason
        allocation = getattr(self, "_quota_allocations", {}).get(lane)
        eligible = [
            h for h in agent_choice.AGENTS if self._quota_eligible(h, lane) and (allocation is None or allocation[h])
        ]
        if agent in eligible:
            return agent, reason
        if not fixed and eligible:
            return eligible[0], f"fallthrough: {agent} has no placeable quota seats"
        raise SpawnError(self._quota_refusal(agent, None if fixed else agent_choice.AGENTS), "unavailable")

    def _rotation(self, requested: str, environ: dict[str, str], prefer: Sequence[str] = ()) -> tuple[str, str]:
        """(agent, reason) from the pass quota rows, read through ``quota_accounts`` when the pass has none yet."""
        if not requested and not hasattr(self, "_quota_accounts") and self.quota_accounts is not None:
            self._quota_read(environ)
        if requested or not hasattr(self, "_quota_accounts"):
            return self.choose(requested, environ)
        from scripts.swarm.capacity import offered, pick

        seats = offered(self._quota_accounts, self._quota_warned())
        seat = next(filter(None, (pick(seats, lambda s, h=h: s.harness == h) for h in prefer)), None) or pick(seats)
        return (
            (seat.harness, "rotation") if seat else (agent_choice.fallback(self._quota_accounts), agent_choice.ALL_FULL)
        )

    def _quota_read(self, environ: dict[str, str]) -> None:
        """Read the quota rows through ``quota_accounts`` or ``capacity.accounts`` as rows the spawns own."""
        read = self.quota_accounts or capacity.accounts
        self._quota_accounts = read(environ, time.time(), refresh=False)
        self._quota_spawn_owned = True

    def _quota_refresh(self, environ: dict[str, str], fresh: bool) -> None:
        """Read the spawn owned quota rows again, so a long running process never decides on an earlier spawn's rows;
        ``fresh``, a hub admitted task with no saved launch, reads them first when no pass gave any."""
        if self._quota_spawn_owned or (fresh and not hasattr(self, "_quota_accounts")):
            with self._reserving:
                self._quota_read(environ)

    def _quota_transfer(
        self,
        saved: dict[str, Any],
        profile: str,
        environ: dict[str, str],
        lane: str,
        want: str,
        planned: tuple[str, str | None] | None = None,
    ) -> dict[str, Any]:
        from scripts.swarm import capacity, quota_handoff

        if not hasattr(self, "_quota_accounts"):
            self._quota_read(environ)
        thresholds = quota_handoff.Thresholds.from_env(environ)
        allocation = getattr(self, "_quota_allocations", {}).get(lane)
        predecessor = (saved["harness"], saved.get("account"))
        harnesses = (want,) if want else ("claude", "codex") if not plugins.claude_only(profile) else ("claude",)

        def blocked(row):
            if row.harness not in harnesses:
                return f"is not a {harnesses[0]} account"
            if allocation is not None and not allocation[row.harness]:
                return f"has no seat in the {lane} allocation"
            return quota_handoff.exclusion(row, thresholds, predecessor)

        rows = capacity.unreserved(self._quota_accounts) if lane in MASTER_LANES else self._quota_accounts
        candidates = [row for row in rows if not blocked(row)]
        preferred = [row for row in candidates if planned and row.harness == planned[0]]
        order = agent_choice.preferring(saved["harness"])
        account = (
            next((row for row in preferred if row.name == planned[1]), None)
            or quota_handoff.successor(preferred, order, thresholds)
            or quota_handoff.successor(candidates, order, thresholds)
        )
        if account is None:
            raise SpawnError(
                quota_handoff.refusal(predecessor, harnesses, rows, blocked, master=lane == MASTER), "unavailable"
            )
        return {
            **saved,
            "harness": account.harness,
            "account": account.name,
            **(
                {"model": "", "effort": effort_range.named(account.harness, saved["effort"])}
                if account.harness != saved["harness"]
                else {}
            ),
        }

    def _saved_choice(self, saved, profile, quota_transfer, environ):
        if quota_transfer:
            return saved["harness"], "quota handoff"
        if plugins.claude_only(profile) and saved["harness"] != "claude":
            raise SpawnError(
                "unsupported handoff: required profile cannot mount on the original harness", "unsupported"
            )
        agent, reason = self.choose(saved["harness"], environ)
        if agent != saved["harness"]:
            raise SpawnError("unsupported handoff: router substituted the original harness", "unsupported")
        return agent, reason

    def _profile_decision(
        self,
        config: SwarmConfig,
        lane: str,
        task: dict,
        saved: dict,
        relaunch: dict,
        environ: dict,
        hosted: Collection[str] = (),
    ) -> profile_choice.ProfileDecision:
        decision = profile_choice.kept(task, saved, relaunch)
        if decision is None:
            decision = timing.call(profile_choice.choose, config, lane, task, environ, hosted)
        if not decision.bundle_revision:
            kept = _recorded_revision(saved) if saved.get("profile") == decision.profile else ""
            decision = replace(decision, bundle_revision=kept or self._bundle_revision())
        return decision

    def _bundle_revision(self):
        if self.pass_memo is None:
            return timing.call(overlays.revision)
        if "bundle_revision" not in self.pass_memo:
            self.pass_memo["bundle_revision"] = timing.call(overlays.revision)
        return self.pass_memo["bundle_revision"]

    def planned_account(self, task_id, agent):
        planned = getattr(self, "_quota_tasks", {}).get(task_id)
        return getattr(self, "_quota_task_accounts", {}).get(task_id) if planned == agent else None

    def _planned_slot(self, task_id):
        harness = getattr(self, "_quota_tasks", {}).get(task_id)
        return (harness, getattr(self, "_quota_task_accounts", {}).get(task_id)) if harness else None

    def _quota_account(self, agent: str, preferred: str | None, excluded: str | None, lane: str) -> capacity.Account:
        from scripts.swarm.capacity import offered, pick, unreserved

        eligible = [row for row in self._quota_eligible(agent, lane) if row.name != excluded]
        row = next((row for row in eligible if row.name == preferred), None)
        if row is None:
            rows = unreserved(self._quota_accounts) if lane in MASTER_LANES else self._quota_accounts
            rows = [row for row in rows if row.harness == agent]
            seat = pick(offered(rows, {(row.harness, row.name) for row in rows if row not in eligible}))
            if seat is None:
                raise SpawnError(self._quota_refusal(agent), "unavailable")
            row = next(row for row in eligible if row.name == seat.account)
        return row

    def _claim_account(self, agent, preferred, lane):
        with self._reserving:
            account = self._quota_account(agent, preferred, None, lane)
            self._reserve_account(account, lane, agent)
        return account

    def _route_account(
        self, agent: str, saved: dict, task_id: str, lane: str, admitted: bool
    ) -> tuple[capacity.Account | None, capacity.Account]:
        if admitted:
            return None, capacity.Account(agent, saved.get("account"), "admitted", 0, None, None)
        account = self._claim_account(agent, saved.get("account") or self.planned_account(task_id, agent), lane)
        return account, account

    @contextmanager
    def _seat_returned_on_failure(self, account, lane, agent):
        try:
            yield
        except BaseException:
            with self._reserving:
                self._reserve_account(account, lane, agent, -1)
            raise

    def _reserve_account(self, account, lane, agent, seats=1):
        if account is not None:
            if lane in getattr(self, "_quota_allocations", {}):
                self._quota_allocations[lane][agent] -= seats
            self._quota_accounts = [
                replace(row, sessions=row.sessions + seats)
                if (row.harness, row.name) == (account.harness, account.name)
                else row
                for row in self._quota_accounts
            ]

    def _fallback_choice(self, saved, profile, quota_transfer, environ, requested, avoid):
        if saved:
            return self._saved_choice(saved, profile, quota_transfer, environ)
        return self._rotation(requested, environ, _prefer(profile, avoid))

    def _route_kind(self, lane: str, harness: str, task: dict[str, Any], forced: Sequence[str] = ()) -> str:
        if forced or master_claude_login.enabled(lane, harness):
            return "interactive"
        if slave_login.shares(lane, harness):
            return "interactive"
        return task.get("route_kind") or "subscription"

    def spawn(self, config: Any, lane: str, name: str, task: Any) -> Placed:
        from scripts.hive import daemon

        chosen, environ = config.lanes.get(lane, {}), dict(os.environ)
        relaunch = live_binding.complete(task.get("launch_assignment"))
        saved = relaunch or profile_choice.transfer(task)
        self._quota_refresh(environ, bool(task.get("admitted_execution_id")) and not saved)
        launch_steps.mark("quota")
        decision = self._profile_decision(config, lane, task, saved, relaunch, environ)
        launch_steps.mark("profile")
        profile = decision.profile
        requested = "claude" if plugins.claude_only(profile) else _set(chosen.get("agent"))
        want = affinity.desired(config) if lane == MASTER else _set(chosen.get("agent"))
        want = _required(want, task)
        if want and plugins.claude_only(profile) and want != "claude":
            kind = "master affinity" if lane == MASTER else "lane harness"
            raise SpawnError(f"{kind} {want} cannot mount the claude only profile {profile}", "unsupported")
        hub_order = task.get("route_kind") or "subscription" if task.get("admitted_execution_id") else ""
        seated = seat_classes.seated(config, lane, profile, name, task.get("seat", ""), hub_order)
        named = _named(seated, profile, name)
        asked = want or requested or saved.get("harness") or _login_harness(lane, task, seated.login)
        forced = front_door_route.check(*named, [], asked, seated.login)
        route_kind = self._route_kind(lane, asked, task, forced)
        quota_transfer = (task.get("handoff_envelope") or {}).get("reason") == "quota"
        admitted = bool(relaunch and relaunch.get("account") and task.get("admitted_execution_id"))
        saved = (
            self._quota_transfer(saved, profile, environ, lane, want, self._planned_slot(task["id"]))
            if saved and quota_transfer and route_kind != "interactive" and not admitted
            else saved
        )
        avoid = (task.get("transfer") or {}).get("avoid_harness") or task.get("avoid_harness")
        if (
            saved
            and not quota_transfer
            and not admitted
            and (saved["harness"] != want if want else saved["harness"] == avoid)
        ) or _off_requirement(saved, task, admitted):
            saved = {}
        if route_kind == "interactive" and seated.login != seat_classes.POOL:
            agent, reason = want or requested or saved.get("harness") or "claude", "interactive login"
        elif want and not saved:
            agent, reason = self.choose(want, environ)
        else:
            agent, reason = self._fallback_choice(saved, profile, quota_transfer, environ, requested, avoid)
        full = reason == agent_choice.ALL_FULL and not task.get("forced")
        planned = getattr(self, "_quota_tasks", {}).get(task["id"])
        if planned and planned != avoid and not (requested or saved or want):
            agent, reason = planned, "fallthrough: quota reservation"
        agent = agent or _unchosen(seated.login)
        forced = front_door_route.check(*named, [], agent, seated.login)
        _login_wait(seated, forced)
        shared = slave_login.route(lane, agent, task.get("launch_assignment"))
        route_kind = self._route_kind(lane, agent, task, forced)
        if full and not hasattr(self, "_quota_accounts") and route_kind != "interactive":
            raise SpawnError(reason, "unavailable")
        agent, reason = (
            (agent, reason)
            if route_kind == "interactive"
            else self._quota_choice(agent, reason, bool(requested or quota_transfer or want or admitted), lane)
        )
        if saved and agent != saved["harness"]:
            saved = {key: value for key, value in saved.items() if key not in ("model", "account")}
        from scripts.swarm_v2.runtime import codex

        transport = codex.transport(config, agent)
        task = {**task, "harness": agent, **({"transport": transport} if transport else {})}
        task |= lane_lines.for_seat(config, lane)
        launch_steps.mark("harness")
        text = timing.call(
            prompt.build,
            config.slug,
            config.repo,
            lane,
            name,
            task,
            role=chosen.get("role", ""),
            autonomy=config.autonomy,
        )
        timing.call(priming_trace.write, self.home, config.slug, name, task)
        argv = self._argv(config, name, agent, text, f"{name}.md", profile, decision.overlays)
        argv += ["--claim-fence", json.dumps(task["claim_fence"])] if task.get("claim_fence") else []
        argv += ["--defer-canary"] if lane == MASTER and self.defer_master_canary and agent != "codex" else []
        argv += ["--launch-until", str(task["launch_until_ms"])] if task.get("launch_until_ms") is not None else []
        argv += _titled(seated, forced)
        argv += codex.arguments(config, agent, task)
        argv += _pinned(decision.overlays, decision.bundle_revision)
        launch_steps.mark("prompt")
        if saved.get("model"):
            picked = model_pick.ModelPick(
                saved["model"],
                chosen.get("effort"),
                source=saved.get("model_source", "handoff"),
                confidence=saved.get("model_confidence"),
            )
        elif lane in PICKED_LANES:
            picked = timing.call(
                model_pick.pick,
                agent,
                {} if quota_transfer else chosen,
                task,
                environ,
                effort_range.of(config),
                default_models.model(config, agent),
            )
        else:
            picked = _lane_default(lane, agent, {} if quota_transfer else chosen, config)
        harness_model = default_models.model(config, agent)
        picked = replace(picked, model=model_pick.suited(agent, _set(picked.model) or harness_model, harness_model))
        picked = replace(picked, effort=saved["effort"]) if saved.get("effort") else picked
        picked = model_pick.on_master_model(lane, picked, agent, config)
        picked = expert_launch.pin(lane, picked, agent, task.get(expert_launch.EFFORT_KEY))
        mode = (
            []
            if lane != "plan"
            else PLAN_MODE
            if agent == "claude"
            else _codex_planner(environ, daemon.local_checkout(config.repo))
        )
        launch_steps.mark("model")
        front = slave_seats.launch_front(config.slug, lane, task.get("seat", ""))
        login = bool(forced)
        repick = route_kind != "interactive" and (hasattr(self, "_quota_accounts") or (admitted and quota_transfer))
        route = (forced or shared) or (
            ["--route", "interactive"]
            if route_kind == "interactive"
            else (
                ["--route", saved["account"]]
                if not repick
                and _slot_room(
                    task,
                    agent,
                    saved.get("account"),
                    seat_priority.Request(
                        f"{config.slug}/{name}",
                        lane,
                        profile,
                        owner=f"{config.slug}/{task['id']}",
                    ),
                )
                else []
            )
        )
        seat = task.get("seat", "")
        rc = remote_control.decision(lane, agent, route_kind, config.slug, login, seat, seated)
        account = None
        if repick:
            account, routed = self._route_account(agent, saved, task["id"], lane, admitted)
            route = ["--route", routed.name]
        launch_steps.mark("account")
        with self._seat_returned_on_failure(account, lane, agent):
            placed = self._account_launch(
                config,
                lane,
                task,
                name,
                [
                    *argv,
                    "--",
                    *route,
                    *remote_control.arguments(rc),
                    *_model_args(
                        agent,
                        picked.__dict__,
                        environ,
                        effort_range.bounds(config, lane, front),
                        preserve=preserves_effort(bool(saved), lane),
                    ),
                    *mode,
                ],
            )
        placed = codex.complete(config, name, placed, self._terminate)
        placed_kind = "api" if placed.account == "api" else route_kind
        placed = replace(
            placed,
            model_source=picked.source,
            model_confidence=picked.confidence,
            profile_decision={
                **decision.record(),
                **placed.profile_decision,
                "automated": {"swarm": config.slug, "seat": task.get("seat", "")},
            },
            choice=agent_choice.choice_kind(reason),
            overlays=list(decision.overlays),
            route_kind=placed_kind,
            remote_control=remote_control.decision(lane, agent, placed_kind, config.slug, login, seat, seated),
            desired_route_kind=None
            if lane != MASTER
            else "interactive"
            if master_claude_login.enabled(lane, agent)
            else "",
        )
        return placed

    def resume(self, config: Any, agent: AgentRecord, text: str) -> Placed:
        """Reopen the agent's own conversation in the pane herdr restored for it, else in a new pane of the same name;
        SpawnError unless herdr shows it there."""
        if live_binding.managed(agent):
            raise SpawnError(MANAGED_RESUME, "unsupported")
        if not agent.profile:
            raise SpawnError("unsupported resume: original profile is missing", "unsupported")
        if agent.harness not in effort_range.EFFORTS:
            raise SpawnError(f"unsupported resume harness: {agent.harness}", "unsupported")
        from scripts.profiles import render

        if agent.harness == "codex" and not render.has_codex_rollout(
            agent.profile, agent.overlays, agent.conversation_id
        ):
            raise SpawnError(f"Codex has no saved rollout for conversation {agent.conversation_id}", "unsupported")
        argv = self._argv(
            config,
            agent.name,
            agent.harness,
            text,
            f"{agent.name}-restored.md",
            agent.profile,
            agent.overlays,
        )
        argv += _pinned(agent.overlays, agent.profile_decision.get("bundle_revision"))
        hub_order = agent.route_kind if agent.hive else ""
        seated = seat_classes.seated(config, agent.lane, agent.profile, agent.name, agent.seat, hub_order)
        forced = front_door_route.check(*_named(seated, agent.profile, agent.name), [], agent.harness, seated.login)
        _login_wait(seated, forced)
        kind = self._route_kind(agent.lane, agent.harness, {"route_kind": agent.route_kind}, forced)
        argv += _titled(seated, forced) + self._restored(agent)
        defaults = _lane_default(agent.lane, agent.harness, config.lanes.get(agent.lane, {}), config)
        picked = model_pick.ModelPick(
            model_pick.suited(agent.harness, agent.model or defaults.model, defaults.model),
            agent.effort or defaults.effort,
            source=agent.model_source or ("recorded" if agent.model else defaults.source),
        )
        picked = model_pick.on_master_model(agent.lane, picked, agent.harness, config)
        picked = expert_launch.pin(agent.lane, picked, agent.harness, agent.effort)
        front = front_door.holds(config.slug, agent.seat)
        login = bool(forced)
        shared = slave_login.route(agent.lane, agent.harness, {"account": agent.account})
        route = (forced or shared) or (
            ["--route", "interactive"]
            if kind == "interactive"
            else (["--route", agent.account] if agent.account else [])
        )
        model = _model_args(
            agent.harness,
            picked.__dict__,
            dict(os.environ),
            effort_range.bounds(config, agent.lane, front),
            preserve=preserves_effort(bool(agent.effort), agent.lane),
        )
        rc = remote_control.decision(agent.lane, agent.harness, kind, config.slug, login, agent.seat, seated)
        argv += ["--resume", agent.conversation_id, "--", *route, *remote_control.arguments(rc), *model]
        placed = timing.call(self._launch, config, agent.lane, agent.task, agent.name, argv)
        if not self._holds(placed.pane_id, agent.conversation_id):
            self.retire(
                replace(agent, pane_id=placed.pane_id, profile_decision=placed.profile_decision),
                homes=reaper.scratch_homes(config.slug, agent.task),
            )
            raise SpawnError(
                f"herdr never showed conversation {agent.conversation_id} on pane {placed.pane_id}", "ambiguous"
            )
        return replace(
            placed,
            conversation_id=agent.conversation_id,
            model_source=picked.source,
            profile_decision={**agent.profile_decision, **placed.profile_decision},
            overlays=agent.overlays,
            route_kind=kind,
            remote_control=rc,
            desired_route_kind="interactive"
            if master_claude_login.enabled(agent.lane, agent.harness)
            else agent.desired_route_kind,
        )

    def _restored(self, agent: AgentRecord) -> list[str]:
        """The init-agent arguments that reopen the agent in its recorded pane when herdr shows that pane holding the
        agent's conversation at a bare shell, as after a restore; empty otherwise."""
        if not agent.pane_id or not agent.conversation_id:
            return []
        from scripts.herdr_gc import bare_shell
        from scripts.herdr_host import HerdrError

        try:
            pane = self.herdr(["pane", "get", agent.pane_id]).get("pane") or {}
            info = self.herdr(["pane", "process-info", "--pane", agent.pane_id]).get("process_info") or {}
        except (HerdrError, subprocess.SubprocessError):
            return []
        held = _conversation_id(pane.get("agent_session")) == agent.conversation_id
        return ["--pane", agent.pane_id] if held and bare_shell(info) else []

    def operator(self, config, name, profile, text):
        """Open a claude session for the operator in the swarm's space, bound to the swarm with no task or lane slot."""
        argv = self._argv(config, name, "claude", text, f"{name}.md", profile)
        model = _model_args(
            "claude",
            model_pick.frontier("claude", default_models.model(config, "claude")).__dict__,
            dict(os.environ),
            effort_range.of(config),
        )
        return self._launch(config, naming.OPERATOR, "", name, [*argv, "--", *model])

    def _account_launch(self, config: Any, lane: str, task: dict[str, Any], name: str, argv: list[str]) -> Placed:
        if task.get("account_slot_hive"):
            from scripts.hive.account_slots import EXECUTION_ENV, HIVE_ENV, MEMBER_ENV, OWNER_ENV

            argv = [
                "env",
                f"{HIVE_ENV}={task['account_slot_hive']}",
                f"{EXECUTION_ENV}={task['execution_id']}",
                f"{OWNER_ENV}={config.slug}/{task['id']}",
                f"{MEMBER_ENV}={config.slug}/{name}",
                f"AGENTIHOOKS_SWARM_LANE={lane}",
                *argv,
            ]
        passed = argv[argv.index("--") + 1 :] if "--" in argv else []
        ordered = lane == MASTER or (task.get("handoff_envelope") or {}).get("reason") == "quota"
        ordered = ordered or passed[:2] in (["--route", "interactive"], ["--route", "master-login"])
        return timing.call(
            self._launch,
            config,
            lane,
            task["id"],
            name,
            argv,
            predecessor=_predecessor(task),
            controller_epoch=task.get("controller_epoch"),
        )

    def _holds(self, pane_id, conversation_id):
        for _ in range(RESUME_CHECKS):
            if (self.conversations() or {}).get(pane_id) == conversation_id:
                return True
            self.sleep(RESUME_CHECK_S)
        return False

    def _argv(self, config, name, agent, text, prompt_name, profile, worn=()):
        from scripts.hive import daemon

        path = self.home / config.slug / "prompts" / prompt_name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o600)
        argv = [
            _bin(),
            "init-agent",
            "--host",
            "herdr",
            "--workspace",
            naming.space(config.repo, config.code, config.slug),
            "--dir",
            daemon.local_checkout(config.repo),
        ]
        argv += [
            "--name",
            naming.plain(name) if agent == "claude" else name,
            "--agent",
            agent,
            "--start-timeout",
            "30",
            "--route-timeout",
            "30" if agent == "codex" else "90",
        ]
        argv += ["--inbox-channel"] if agent == "claude" else []
        argv += [arg for overlay in worn for arg in ("--overlay", overlay)]
        return [*argv, "--profile", profile, "--prompt-file", str(path)]

    def _launch(
        self,
        config: Any,
        lane: str,
        task_id: str,
        name: str,
        argv: list[str],
        predecessor: str | None = None,
        controller_epoch: Any = None,
    ) -> Placed:
        if controller_epoch is not None:
            from scripts.swarm import lease

            lease.require_epoch(connect(), config.slug, controller_epoch)
        agent = argv[argv.index("--agent") + 1]
        proof = None
        passed = argv[argv.index("--") + 1 :] if "--" in argv else []
        timeout = SPAWN_TIMEOUT_S
        if agent == "claude" and passed[:2] == ["--route", "interactive"]:
            try:
                proof = native_login.check(os.environ, "native", self.run)
            except native_login.LoginError as exc:
                raise SpawnError(str(exc), "unavailable") from exc
        from scripts.swarm.launch_evidence import Attempt

        launch_steps.launched("login")
        launched_at = int(time.time() * 1000)
        attempt = Attempt(self.home / config.slug, name, task_id, agent, launched_at)
        load_at_launch = list(os.getloadavg())
        try:
            proc = self.run(
                argv,
                capture_output=True,
                text=True,
                timeout=timeout,
                env={
                    **{key: value for key, value in os.environ.items() if key not in (PREDECESSOR, *TICK_ONLY)},
                    **proof_ledger(config),
                    **({PREDECESSOR: predecessor} if predecessor else {}),
                    **_ledger_token(config.slug, name),
                    "AGENTIHOOKS_SWARM": config.slug,
                    REPO_VARIABLE: argv[argv.index("--dir") + 1],
                    "AGENTIHOOKS_SWARM_LANE": lane,
                    "AGENTIHOOKS_SWARM_TASK": task_id,
                    "AGENTIHOOKS_SWARM_AUTONOMY": config.autonomy,
                    "AGENTIHOOKS_SWARM_SPAWN": "1",
                    "AGENTIHOOKS_AGENT_NAME": name,
                    effort_range.VARIABLE: ":".join(effort_range.child(config, lane, argv)),
                    **({"AGENTIHOOKS_COMPACT_LIMIT": str(config.compact_limit)} if config.compact_limit else {}),
                },
            )
        except subprocess.TimeoutExpired as exc:
            pane = self._failed_launch(attempt, exc.stdout, exc.stderr, f"init-agent timed out for {name}")
            raise SpawnError(f"init-agent timed out for {name}", "ambiguous", pane, harness=agent) from exc
        launch_steps.mark("init-agent")
        timings = {
            "launched_at": launched_at,
            "returned_at": int(time.time() * 1000),
            "load_at_launch": load_at_launch,
            "load_at_return": list(os.getloadavg()),
        }
        fields = parse_fields(proc.stdout)
        for step in ("launcher_at", "harness_at"):
            if step in fields and fields[step].isdigit():
                timings[step] = int(fields[step])
        if proc.returncode or fields.get("status") != "started" or not _routed(fields):
            tail = (proc.stderr or proc.stdout).strip().splitlines()
            message = tail[-1] if tail else f"init-agent exit {proc.returncode}"
            pane = self._failed_launch(attempt, proc.stdout, proc.stderr, message)
            raise SpawnError(message, pane_id=pane, harness=agent)
        try:
            validated = _validation(fields, argv[argv.index("--profile") + 1], agent, timeout)
        except ValueError as exc:
            pane = self._failed_launch(attempt, proc.stdout, proc.stderr, str(exc))
            raise SpawnError(str(exc), pane_id=pane, harness=agent) from exc
        if proof is not None:
            native_login.record(self.home, config.slug, proof)
        return Placed(
            fields.get("pane_id", ""),
            fields.get("agent", agent),
            fields.get("account", ""),
            fields.get("model", ""),
            fields.get("effort", ""),
            fields.get("placement", ""),
            validated["profile"],
            profile_decision={
                "validation": validated,
                **brain_binding.record(fields),
                **({"model_swap": fields["model_swap"]} if fields.get("model_swap") else {}),
            },
            launched_at=launched_at,
            launch_timings=timings,
            conversation_id=(self.conversations() or {}).get(fields.get("pane_id"), ""),
        )

    def _failed_launch(self, attempt, stdout, stderr, reason):
        from scripts.swarm import launch_evidence

        output, error = launch_evidence.text(stdout), launch_evidence.text(stderr)
        fields = parse_fields(output)
        fields["pane_id"] = fields.get("pane_id") or _opened_pane(attempt.name, attempt.launched_at)
        launch_evidence.retain(attempt, fields, output, error, self.pane_tail, reason)
        self._terminate(attempt.name)
        return fields["pane_id"]

    def recover(self, name: str) -> Placed:
        found = self._get(herdr_target(name)) or {}
        return Placed(pane_id=found.get("pane_id", ""), harness=found.get("agent", ""))

    def live_names(self, *, others: bool = True) -> set[str]:
        from scripts.hive.reports import Reports
        from scripts.swarm.commands import hive_id
        from scripts.terminate_agent import sessions

        ordinary = {s.name for s in sessions() if s.name}
        managed = self._managed_agents()
        here = socket.gethostname()
        records = live_binding.transports(connect(), list(managed.values())) if managed else {}
        foreign = {
            name for name, record in records.items() if record is not None and record.host_id and record.host_id != here
        }
        names = (ordinary - managed.keys()) | {
            name
            for name, record in records.items()
            if name not in foreign and live_binding.server_alive(record) is True
        }
        if self.hive is not None:
            return names | self.hive.names()
        if not foreign or not others:
            return names
        own = hive_id()
        elsewhere = {
            name for hive, report in Reports(connect().redis).live().items() if hive != own for name in report["names"]
        }
        return names | (foreign & elsewhere)

    def _managed_agents(self):
        from scripts.swarm.store import Unreachable

        try:
            store = connect()
            self._managed = {
                agent.name: agent
                for slug in store.slugs()
                for agent in store.agents(slug)
                if live_binding.managed(agent) and not self.remote(agent)
            }
        except Unreachable:
            pass
        return self._managed

    def _managed_record(self, agent):
        return live_binding.transport(connect(), agent)

    def _local_managed(self, agents: list[AgentRecord]) -> tuple[Any, dict[str, Any]]:
        """One store and the transport record of every managed agent this host binds itself, read in one batch;
        no store when there is none."""
        from scripts.hive import reports

        local = [a for a in agents if live_binding.managed(a) and not self.remote(a) and not reports.admitted(a)]
        if not local:
            return None, {}
        store = connect()
        return store, live_binding.transports(store, local)

    def remote(self, agent: AgentRecord) -> str:
        from scripts.hive import reports

        return reports.host(agent)

    def _hosted(self, agent: AgentRecord) -> dict:
        return (self.hive.execution(agent) or {}) if self.hive is not None else {}

    def _admitted_binding(self, agent: AgentRecord) -> dict[str, Any] | None:
        return self.hive.admitted_binding(agent) if self.hive is not None else None

    def _order(self, host: str, order, name: str) -> bool:
        from scripts.hive.orders import Orders

        if self.hive is None:
            self.refusals[name] = {"process": 0, "refusal": f"no hive reports reach this runtime for hive {host}"}
            return False
        orders = Orders(self.hive.redis)
        ack = orders.command(host, order)
        if ack is not None and ack.status == "done":
            self.refusals.pop(name, None)
            return True
        if ack is None:
            why = f"{order.action} ordered on hive {host}, waiting for its acknowledgement"
        else:
            orders.forget(host, order.id)
            why = f"hive {host} refused {order.action}: {ack.failure}"
        self.refusals[name] = {"process": 0, "refusal": why}
        return False

    def reported(self, agent: AgentRecord) -> bool:
        from scripts.terminate_agent import sessions

        if self.remote(agent):
            return self._hosted(agent).get("reported") is True
        if live_binding.managed(agent):
            return self.observe(agent).state not in {"dead", "unknown"}
        session = live_binding.bound_session(agent, sessions())
        return session is not None and session.status == "alive"

    def bindings(self, agents: list[AgentRecord]) -> dict[str, Any]:
        from scripts.hive import reports
        from scripts.terminate_agent import sessions

        items, facts = sessions(), {}
        self._binding_pids = {}
        store, records = self._local_managed(agents)
        for agent in agents:
            if agent.runtime_backend != "local":
                continue
            remote = self.remote(agent)
            if remote or (live_binding.managed(agent) and reports.admitted(agent)):
                found = self._hosted(agent).get("binding") if remote else self._admitted_binding(agent)
                if found is not None:
                    facts[agent.name] = {field: value for field, value in found.items() if field != "rebound"}
                continue
            if live_binding.managed(agent):
                record = live_binding.settle(store, agent, records.get(agent.name))
                alive = live_binding.server_alive(record)
                facts[agent.name] = live_binding.read(agent, record.server_pid) if alive else {"process": alive}
                continue
            session = live_binding.bound_session(agent, items)
            validated = agent.profile_decision.get("validation", {}).get("pid")
            if session is not None:
                facts[agent.name] = live_binding.read(agent, session.process.pid)
                self._binding_pids[agent.name] = str(session.process.pid)
                if validated and validated != session.process.pid and facts[agent.name].get("process") is not False:
                    facts[agent.name]["rebound"] = session.process.pid
            elif validated:
                if not self._listed_elsewhere(agent.name):
                    facts[agent.name] = {"process": False}
                self._binding_pids[agent.name] = None
        return facts

    def _terminate(self, name):
        selector = self._binding_pids.get(name, name)
        if selector is None:
            return True
        try:
            proc = self.run(
                [_bin(), "terminate-agent", selector, "--force-shared"], capture_output=True, text=True, timeout=60
            )
        except subprocess.TimeoutExpired:
            return False
        return proc.returncode == 0

    def retire(self, agent: AgentRecord, homes: Sequence[Path] = ()) -> bool:
        """End the launch process recorded at spawn with its group and every process from the task's scratch homes,
        then close the pane; the agent's name alone never selects a process. An agent whose record names no host
        and that only another hive lists is reaped by that hive."""
        if host := self.remote(agent):
            from typing import cast

            from scripts.hive.reports import LOST_MS, Reports

            now_ms = int(time.time() * 1000)
            hive = cast(Reports | None, self.hive)
            if hive is not None and (hive.gone(agent) or hive.lost(agent, now_ms, LOST_MS)):
                cast(dict[str, object], self.refusals).pop(agent.name, None)
                return True
            return self._order(host, _command("retire", agent), agent.name)
        if live_binding.managed(agent):
            return self._retire_managed(agent)
        if holder := self._listed_elsewhere(agent.name):
            order = _command("retire", agent)
            if not agent.execution_id:
                launch = agent.launched_at or agent.started_at
                order = replace(
                    order, id=f"retire:{agent.name}:{launch}:{agent.pane_id}", launched_at=launch, pane_id=agent.pane_id
                )
            return self._order(holder, order, agent.name)
        pid = agent.profile_decision.get("validation", {}).get("pid") or self._binding_pids.get(agent.name)
        if not pid and (launch := launches.find(agent.name, self.home)) is not None:
            return self.retire_process(agent, launch.pid, homes, launch.start_time)
        return self.retire_process(agent, pid, homes)

    def _listed_elsewhere(self, name: str) -> str:
        """The other hive holding this name when no local session holds it."""
        from scripts.swarm.commands import hive_id
        from scripts.terminate_agent import sessions

        if self.hive is None or any(s.name == name for s in sessions()):
            return ""
        holder: str = self.hive.holder(name)
        return holder if holder != hive_id() else ""

    def retire_pane(self, agent: AgentRecord, homes: tuple = ()) -> bool:
        found = None
        if agent.pane_id:
            try:
                result = self.herdr(["agent", "get", agent.pane_id])
                found = result.get("agent", result)
            except Exception as exc:
                if "not found" not in str(exc):
                    self.refusals[agent.name] = {"process": 0, "refusal": str(exc)}
                    return False
        if found is not None and _owns(found, agent):
            conversation = _conversation_id(found.get("agent_session"))
            if found.get("name") or agent.conversation_id and conversation == agent.conversation_id:
                launch = _pane_process(agent)
                if launch is not None:
                    return self.retire_process(agent, launch.pid, homes, launch.start_time)
                if agent.name not in self.live_names():
                    return self.retire_process(agent, None, homes)
        if found is None and agent.name not in self.live_names():
            return self.retire_process(replace(agent, pane_id=""), None, homes)
        if found is None:
            named = launches.find(agent.name, self.home) or _named_process(agent)
            if named is not None:
                return self.retire_process(replace(agent, pane_id=""), named.pid, homes, named.start_time)
        self.refusals[agent.name] = {"process": 0, "refusal": "no owned pane for unrecorded process"}
        return False

    def _retire_managed(self, agent: AgentRecord) -> bool:
        from scripts.codex_session.binding import EXITED, BindingStore
        from scripts.codex_session.supervisor import execution_directory, remove_home
        from scripts.inbox.receipts import InboxContention

        store = connect()
        record = live_binding.transport(store, agent)
        if record is None or not record.server_pid or not record.server_start_identity:
            self.refusals[agent.name] = {"process": 0, "refusal": "managed server identity is unknown"}
            return False
        outcome = self.end(agent.name, record.server_pid, [], record.server_start_identity)
        if outcome.refusal:
            self.refusals[agent.name] = {"process": outcome.process, "refusal": outcome.refusal}
            return False
        bindings = BindingStore(store)
        slug = store.names.slug_of(agent.name)
        recorded = bindings.viewers(slug, record.execution_id)
        try:
            owned = self._owned_panes(agent, recorded)
        except Exception as exc:
            self.refusals[agent.name] = {"process": record.server_pid, "refusal": f"pane list: {exc}"}
            return False
        for pane in owned:
            launch = pane == agent.pane_id
            try:
                if launch:
                    self._close_owned_pane(agent)
                else:
                    self.close_pane(pane)
            except Exception as exc:
                refusal = f"pane {pane}: {exc}" if launch else f"viewer pane {pane}: {exc}"
                self.refusals[agent.name] = {"process": record.server_pid, "refusal": refusal}
                return False
        directory = execution_directory(record)
        if directory is not None and directory.exists():
            try:
                remove_home(directory)
            except OSError as exc:
                self.refusals[agent.name] = {"process": record.server_pid, "refusal": f"runtime home: {exc}"}
                return False
        try:
            bindings.end(slug, replace(record, state=EXITED, active_turn_id=""))
        except InboxContention as exc:
            self.refusals[agent.name] = {"process": record.server_pid, "refusal": str(exc)}
            return False
        bindings.forget_viewers(slug, list(recorded))
        self.refusals.pop(agent.name, None)
        return True

    def _owned_panes(self, agent, recorded):
        from scripts.codex_session.attach import recorded_terminals

        known = recorded_terminals(agent.name, recorded, dict(os.environ))
        if not known:
            return []
        listed = {p["pane_id"]: p.get("terminal_id") for p in self.herdr(["pane", "list"])["panes"]}
        return [pane for pane, terminal in known.items() if listed.get(pane) == terminal]

    def retire_process(self, agent, pid, homes=(), start=0):
        if live_binding.managed(agent):
            return self._retire_managed(agent)
        if agent.runtime_backend != "local":
            self.refusals[agent.name] = {"process": 0, "refusal": REMOTE_PANE}
            return False
        outcome = self.end(agent.name, pid, list(homes), start)
        if outcome.refusal:
            self.refusals[agent.name] = {"process": outcome.process, "refusal": outcome.refusal}
            return False
        if agent.pane_id:
            try:
                self._close_owned_pane(agent)
            except Exception as exc:
                self.refusals[agent.name] = {"process": pid or 0, "refusal": f"pane {agent.pane_id}: {exc}"}
                return False
        self.refusals.pop(agent.name, None)
        return True

    def refusal(self, agent):
        return self.refusals.get(agent.name, {"process": 0, "refusal": "unknown"})

    def reap_name(self, name: str) -> bool:
        from scripts.hive.orders import CommandOrder, Orders
        from scripts.swarm.commands import hive_id
        from scripts.terminate_agent import sessions

        held = [s.process.pid for s in sessions() if s.name == name]
        hive = self.hive
        host = "" if held or hive is None else hive.holder(name)
        if hive is None or host in ("", hive_id()):
            carrying = [pid for pid in held if _carries(pid, name)]
            return not self.reap(carrying).refusal and len(carrying) == len(held)
        identity = ",".join(hive.executions_of(host, name))
        order = CommandOrder(f"reap:{name}:{identity}" if identity else f"reap:{name}", "reap", name=name)
        reaped = self._order(host, order, name)
        if reaped:
            Orders(hive.redis).forget(host, order.id)
        return reaped

    def pane_tail(self, pane_id, lines):
        args = ["pane", "read", pane_id, "--source", "recent", "--lines", str(lines), "--format", "text"]
        return self.herdr(args)["text"]

    def launched_pane(self, pane_id, name):
        listed = {p["pane_id"]: p.get("terminal_id") for p in self.herdr(["pane", "list"]).get("panes", [])}
        return any(r.pane_id == pane_id and r.terminal_id == listed.get(pane_id) for r in _launch_records(name))

    def close_pane(self, pane_id):
        try:
            self.herdr(["pane", "close", pane_id])
        except Exception as exc:
            if "not found" not in str(exc):
                raise

    def _close_owned_pane(self, agent: AgentRecord) -> None:
        """herdr reuses a closed pane's id, so a pane it lists under another owner is left open; a host with no herdr
        server holds no pane to close."""
        try:
            found = self.herdr(["agent", "get", agent.pane_id])
        except Exception as exc:
            if NO_HERDR_SERVER in str(exc):
                return
            if "not found" not in str(exc):
                raise
            found = None
        if found is None or _owns(found.get("agent", found), agent):
            self.close_pane(agent.pane_id)

    def close_space(self, config: SwarmConfig) -> bool:
        try:
            spaces = self.herdr(["workspace", "list"])["workspaces"]
            agents = self.herdr(["agent", "list"])["agents"]
            closed, labels = False, (naming.space(config.repo, config.code, config.slug), f"swarm-{config.slug}")
            for space in spaces:
                if space.get("label") not in labels:
                    continue
                workspace = space["workspace_id"]
                if any(
                    a.get("workspace_id") == workspace or a.get("pane_id", "").startswith(workspace + ":")
                    for a in agents
                ):
                    return False
                self.herdr(["workspace", "close", workspace])
                closed = True
            return closed
        except Exception:
            return False

    def status(self, agent):
        return self.observe(agent).state

    def observe(self, agent: AgentRecord) -> PaneObservation:
        from scripts.hive import reports

        if self.remote(agent):
            if self.hive is not None and self.hive.gone(agent):
                return PaneObservation("exited")
            pane = self._hosted(agent).get("pane")
            return PaneObservation(**pane) if pane else PaneObservation("unknown")
        if reports.admitted(agent):
            reported: dict[str, Any] = self.hive.admitted_pane(agent) if self.hive is not None else {}
            return PaneObservation(**reported) if reported else PaneObservation("unknown")
        if live_binding.managed(agent):
            return live_binding.observe_managed(self._managed_record(agent))
        if agent.runtime_backend != "local":
            return PaneObservation("unknown")
        found = self._get(pane_target(agent))
        if found is None or not _owns(found, agent):
            return PaneObservation("unknown")
        if agent.pane_id and found.get("name") not in (agent.name, herdr_target(agent.name)):
            self.name_pane(agent)
        state = found.get("agent_status") or found.get("status") or "unknown"
        try:
            capture = self.herdr(["pane", "read", found["pane_id"], "--source", "visible", "--format", "ansi"])
        except Exception:
            return PaneObservation("unknown" if agent.lane == MASTER else state)
        text = capture.get("text")
        if not isinstance(text, str):
            return PaneObservation(state)
        error = provider_error(agent.harness, text)
        error_id = provider_error_id(agent.harness, text)
        title = selection_prompt(text)
        refusal = content_refusal(agent.harness, text)
        if state in {"idle", "blocked"} and refusal and not refusal_input(text):
            return PaneObservation("idle", provider_checked=True, content_refusal=refusal)
        if title or state == "blocked":
            return PaneObservation(
                "waiting", title, provider_error=error, provider_checked=True, provider_error_id=error_id
            )
        return PaneObservation(
            state, typed=typed_input(text), provider_error=error, provider_checked=True, provider_error_id=error_id
        )

    def _get(self, target):
        try:
            result = self.herdr(["agent", "get", target])
        except Exception:
            return None
        return result.get("agent", result)

    def name_pane(self, agent):
        """Name the agent's own pane: unnamed and holding its conversation, or carrying the 32 character cut of its name."""
        if host := self.remote(agent):
            return self._order(host, _command("name", agent), agent.name)
        found = self._get(agent.pane_id) if agent.pane_id and agent.runtime_backend == "local" else None
        if found is None:
            return False
        name = found.get("name")
        own = _conversation_id(found.get("agent_session"))
        if name == herdr_target(agent.name):
            return False
        if name != agent.name[:32] and (name or not own or own != agent.conversation_id):
            return False
        try:
            self.herdr(["agent", "rename", agent.pane_id, herdr_target(agent.name)])
        except Exception:
            return False
        return True

    def conversations(self):
        """Each herdr pane's resumable conversation id, else its named session's registered main id, else empty;
        None when herdr cannot answer."""
        from scripts.terminate_agent import sessions

        managed = {}
        for agent in self._managed_agents().values():
            record = self._managed_record(agent)
            if record is not None:
                managed[agent.pane_id or agent.execution_id] = record.thread_id
        try:
            listed = self.herdr(["agent", "list"]).get("agents", [])
        except Exception:
            return managed or None
        registered = _registered_conversations(sessions())
        local = {
            row["pane_id"]: _conversation_id(row.get("agent_session")) or registered.get(row.get("name"), "")
            for row in listed
            if row.get("pane_id")
        }
        return {**local, **managed}

    def _in_own_pane(self, agent: AgentRecord) -> bool:
        """Whether the agent's pane is open on this pod and is its own; pods of one hive number their panes alike."""
        found = self._get(pane_target(agent))
        return found is not None and _owns(found, agent)

    def nudge(self, agent: AgentRecord, text: str) -> str | None:
        from scripts.hive import pod_identity, reports
        from scripts.hive.orders import Orders
        from scripts.swarm.delivery import marked

        if host := self.remote(agent) or reports.admitted(agent):
            if self.hive is None or self.hive.read(host) is None:
                return f"hive {host} is not reporting"
            Orders(self.hive.redis).command(host, _command("nudge", agent, text, uuid.uuid4().hex))
            return None
        if agent.runtime_backend != "local":
            print(f"swarm: no nudge for {agent.name}: the {agent.runtime_backend} backend takes none", file=sys.stderr)
            return None
        try:
            if live_binding.managed(agent):
                from scripts.inbox.store import InboxStore
                from scripts.inbox.wake import BY

                InboxStore(connect().redis).send(BY, agent.name, text, fyi=True)
                return
            if pod_identity.enabled() and not self._in_own_pane(agent):
                return f"pane {pane_target(agent)} does not hold {agent.name}"
            self.herdr(["agent", "prompt", pane_target(agent), marked(text)])
        except Exception as exc:
            return str(exc) or type(exc).__name__

    def dismiss(self, agent):
        """Press escape on the local pane's open prompt; False for a pane this runtime cannot reach or own."""
        if self.remote(agent) or agent.runtime_backend != "local":
            return False
        found = self._get(pane_target(agent))
        if found is None or not _owns(found, agent):
            return False
        try:
            self.herdr(["pane", "send-keys", found["pane_id"], "esc"])
        except Exception:
            return False
        return True
