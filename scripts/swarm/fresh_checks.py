import json
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, Mock, call, patch


def how_we_work_open() -> bool:
    from hooks.context import enforcement

    rows = enforcement.load_all_enforcements()
    text = next((str(row.get("message", "")) for row in rows if row.get("id") == "bundle-how-we-work"), "").casefold()
    return "the swarm is open" in text and "paused" not in text and "the swarm is closed" not in text


def bundle_enforcement_ends() -> bool:
    """Whether every loaded enforcement of the bundle ends within seven days or carries the operator's words, and the
    how we work text asks for at least 30 agents."""
    from hooks.context import enforcement, profile_chain
    from scripts import ttl

    def kept(row: dict[str, Any]) -> bool:
        limit = ttl.ends({name: value for name, value in row.items() if name != "ends_at"})
        return ttl.forced(row) or ttl.ends(row) <= limit

    bundle = dict(profile_chain.bundle_roots(cast(Any, profile_chain).read_state())).get("root")
    rows = enforcement.load_all_enforcements()
    shipped = [row for row in rows if bundle and Path(str(row.get("store", ""))).is_relative_to(bundle)]
    text = next((str(row.get("message", "")) for row in rows if row.get("id") == "bundle-how-we-work"), "").casefold()
    return "at least 30 agents" in text and all(kept(row) for row in shipped)


def quota_refresh_answer() -> bool:
    """A press stores the newest hive reading, however its account is spelled, and only a newer table replaces it."""
    from scripts import agents_quota
    from scripts.swarm import capacity, command_runner, quota_refresh, quota_view

    pages: dict[str, str] = {}

    def keep(key: str, value: str, ex: int) -> None:
        pages[key] = value

    def key(slug: str, name: str) -> str:
        return f"{slug}:{name}"

    def probe(read: Callable[[], str]) -> str:
        return read()

    def accounts(environ: dict[str, str], now: float, refresh: bool = True, redis: Any = None) -> list[Any]:
        return [] if redis is None else [after]

    def left(page: dict[str, Any] | None) -> list[tuple[str, float]]:
        return [(row["account"], row["seven_day_left"]) for row in (page or {}).get("rows", [])]

    def shown(week_left: float, built_at: int) -> list[tuple[str, float]]:
        table = {"accounts": [{**capacity.record(before), "week_left": week_left}], "observed_at": built_at}
        return left(quota_refresh.latest(store, "probe", quota_view.legacy_page(table)))

    store = cast(Any, SimpleNamespace(key=key, redis=SimpleNamespace(set=keep, get=pages.get)))
    before = capacity.Account("codex", "fresh-one", "OPEN", 1, None, 60.0)
    after = capacity.Account("codex", "fresh_one", "OPEN", 1, None, 40.0, observed_at=200.0)
    decision = {"accounts": [capacity.record(before)], "observed_at": 1}
    with (
        patch.object(agents_quota, "refresh_page_quota", side_effect=probe),
        patch.object(command_runner, "run", return_value="") as refresh,
        patch.object(capacity, "read", return_value=decision),
        patch.object(capacity, "accounts", side_effect=accounts),
    ):
        error = cast(Any, command_runner).execute(store, "probe", {"command": "quota", "argv": []})
    page = json.loads(pages.get(quota_refresh.page_key(store, "probe"), "{}"))
    return (
        not error
        and refresh.call_args is not None
        and refresh.call_args.args[0] == ["quota", "--refresh", "--json"]
        and left(page) == [("fresh_one", 40.0)]
        and shown(60.0, 1) == [("fresh_one", 40.0)]
        and shown(20.0, page["built_at"] + 1) == [("fresh_one", 20.0)]
    )


def nats_member_accounts() -> bool:
    """Whether a moved hive, the webhook and the CI lab each get a login signed by their own account."""
    from scripts.events import nkey
    from scripts.hive import nats_grant, nats_layout, nats_trust

    names = ("MEMBERS", "WEBHOOK", "LAB")
    layout: list[dict[str, Any]] = [
        {"name": name, "api": "JS.swarm.API", "members": name == "MEMBERS", "services": ["swarm.>"]} for name in names
    ]
    listed = nats_layout.parse(layout)
    operator, swarm = nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT)
    signer = nats_grant.Signer(
        operator, swarm, "", "", operator.public, {"hive": ("probe",)}, listed, frozenset({"hive"})
    )
    logins = [nats_grant.mint(signer, "hive")]
    logins += [nats_trust.service_creds(swarm, {"user": name, "account": name}, listed) for name in names[1:]]
    signed_by = [nkey.claims(nkey.parse_creds(login)[0])["iss"] for login in logins]
    return signed_by == [one.pair(swarm).public for one in listed] and swarm.public not in signed_by


def master_google_grant() -> bool:
    """Whether the hub gives a master's Google token only to the hive it was placed on, sealed, and none unconfigured."""
    from base64 import b64encode

    from scripts import openbao_kv
    from scripts.events.config import BusConfig
    from scripts.events.memory import open_bus
    from scripts.hive import agent_hives
    from scripts.hub import master_grants
    from scripts.swarm.store import AgentRecord

    where = {"seat": "master@probe", "state": "launching", "hive": "hive", "execution_id": "probe"}
    master = AgentRecord("master@a1b2c3-0001", "master", "master", generation=1, **cast(Any, where))
    store = Mock()
    store.execution_registry.find.return_value = master
    store.execution_registry.occupants.return_value = {master.seat: master}
    asked = json.dumps({"execution": "probe", "generation": 1, "public_key": b64encode(b"\x09" + bytes(31)).decode()})

    def answer(placed: str, bao: openbao_kv.OpenBao | None) -> dict[str, Any]:
        bus: Any = open_bus(BusConfig())
        grants = master_grants.MasterGrants(bus, bao, lambda: store)
        minted = patch.object(openbao_kv, "create_token", return_value=("probe-token", "accessor"))
        with minted, patch.object(agent_hives, "hive_of", return_value=placed):
            found = json.loads(master_grants.handle(grants, "grants.probe.hive", asked.encode()))
        bus.close()
        return found

    minter = openbao_kv.OpenBao("http://bao", "minter")
    granted, elsewhere, unconfigured = answer("hive", minter), answer("other", minter), answer("hive", None)
    sealed = granted["ok"] and "probe-token" not in json.dumps(granted)
    return sealed and not elsewhere["ok"] and unconfigured == {"ok": False, "error": "not configured"}


def master_google_launch() -> bool:
    """Whether a master's written launcher runs its session under the holder that opens the hub's Google token, a
    worker's launcher on the same hive has no holder to ask for one, and gws is the wrapper here; CannotTell on a
    machine that declares no gws."""
    import os
    import shutil
    from tempfile import TemporaryDirectory

    from scripts import init_agent
    from scripts.events import factory
    from scripts.hive import master_google, master_services
    from scripts.hub import master_grants
    from scripts.swarm import store
    from scripts.swarm.lab_start_check import CannotTell

    def held(lane: str) -> bool:
        with TemporaryDirectory() as folder:
            home = dict.fromkeys(("HOME", "AGENTIHOOKS_HOME", "XDG_RUNTIME_DIR"), folder)
            declared = {"HIVE_MASTER_SERVICES": "gws", "AGENTIHOOKS_SWARM": "probe", "AGENTIHOOKS_SWARM_LANE": lane}
            launcher, _ = cast(Any, init_agent)._write_launcher(Path(folder), "probe", "", [], {**home, **declared})
            return "scripts.hive.master_google session -- " in launcher.read_text()

    def hub(subject: str, data: bytes, timeout_ms: int) -> bytes:
        seal = cast(Any, master_grants)._sealer(json.loads(data)["public_key"], "probe/execution/1")
        return json.dumps({"ok": subject == "grants.probe.hive", "result": seal("probe-token")}).encode()

    launched = SimpleNamespace(execution_id="execution", generation=1, hive="hive")
    registry = Mock(newest=Mock(return_value=[launched]))
    environ = {"OPENBAO_URL": "http://bao", "AGENTIHOOKS_SWARM": "probe", "AGENTIHOOKS_AGENT_NAME": "master"}
    connected = patch.object(store, "connect", return_value=Mock(execution_registry=registry))
    with connected, patch.object(factory, "open_bus", return_value=Mock(request=hub)):
        token = cast(Any, master_google)._granted(environ).token
    if not held("master") or held("eng") or token != "probe-token":
        return False
    if not master_services.asks_hub(os.environ):
        raise CannotTell("cannot tell, this machine declares no gws for its masters")
    return shutil.which("gws") == "/usr/local/bin/gws"


def master_fallback_slow_start() -> bool:
    """Whether a forced master start may take the whole launch ceiling, and a hung one logs what it had printed."""
    import subprocess
    from contextlib import redirect_stdout
    from io import StringIO

    from scripts.swarm import master_critical, master_fallback, store

    took = iter((master_critical.LAUNCH_CEILING_MS / 1000, float("inf")))
    ended: list[tuple[int, str]] = []

    def run(command: list[str], *, timeout: float, **options: Any) -> subprocess.CompletedProcess[str]:
        if timeout < next(took):
            raise subprocess.TimeoutExpired(command, timeout, output=b"waiting for the bind")
        return subprocess.CompletedProcess(command, 0, "bound", "")

    def record(held: Any, slug: str, at: int, code: int, output: str, now_ms: int) -> str:
        ended.append((code, output.split(":")[0].strip()))
        return ""

    launcher = SimpleNamespace(run=run, SubprocessError=subprocess.SubprocessError)
    logged = StringIO()
    with (
        patch.object(master_fallback, "subprocess", launcher),
        patch.object(store, "connect", return_value=None),
        patch.object(master_critical, "ended", side_effect=record),
        redirect_stdout(logged),
    ):
        for _ in range(2):
            master_fallback.forced("probe", 0, {})
    printed = [json.loads(line)["printed"] for line in logged.getvalue().splitlines() if line]
    return ended == [(0, "bound"), (-1, "TimeoutExpired")] and printed == ["waiting for the bind"]


def master_fence_before_fallback() -> bool:
    """Whether a forced start fences the silent master before it places another, every door then refuses only the old
    one, and a master whose own hooks still beat is not replaced."""
    from contextlib import redirect_stderr
    from io import StringIO

    from scripts.inbox import cli as inbox_cli
    from scripts.inbox.store import InboxError
    from scripts.swarm import (
        clearance,
        master_critical,
        master_fallback,
        master_launch,
        master_move,
        operator_grace,
        take_master,
        tick_master,
    )
    from scripts.swarm.naming import NameRegistry
    from scripts.swarm.store import MASTER, AgentRecord, SwarmConfig, SwarmError
    from scripts.swarm_v2 import master_fence

    old, new = "master@abcdef-0001", "master@abcdef-0002"
    steps: list[str] = []
    marks: dict[str, int] = {}

    def mark(key: str, name: str, at: int) -> None:
        steps.append("fenced")
        marks[name] = at

    def marked(key: str, name: str) -> bool:
        return name in marks

    def place(*launch: Any) -> str:
        steps.append("placed")
        return new

    def current(registry: Any, name: str) -> str:
        return name

    def nobody() -> set[str]:
        return set()

    def door(call: Callable[..., object], *args: Any) -> bool:
        try:
            call(*args)
        except (InboxError, SwarmError):
            return False
        return True

    writes: dict[str, Any] = {"hset.side_effect": mark, "hexists.side_effect": marked, "get.return_value": None}
    redis: Any = Mock(**writes)
    reads: dict[str, Any] = {
        "redis": redis,
        "agents.return_value": [],
        "config.return_value": SwarmConfig("probe", "/repo", 1, 1),
    }
    store: Any = Mock(**reads)
    runtime: Any = SimpleNamespace(live_names=nobody)

    def starts(beat: int) -> bool:
        environ = {master_fallback.SWARMS: "probe", master_fallback.MINUTES: "20"}
        launch = Mock(return_value=0)
        with patch.object(master_move, "reported_at", return_value=beat):
            master_fallback.check(store, environ, nobody, 1_300_000, {"probe": 1}, launch)
        return launch.called

    def opened(name: str) -> list[bool]:
        op = {"op": "add", "thread": "notes", "by": name}
        ctx = SimpleNamespace(author=str, refused=[])
        fence = cast(Any, master_fence).Fence("probe", connect=Mock(return_value=redis))
        return [
            fence.apply({}, op, ctx, Mock(return_value=True)),
            door(inbox_cli.refuse_replaced, store, name),
            door(clearance.admitted, store, name, False),
        ]

    with (
        patch.object(tick_master, "finish_dead_starting"),
        patch.object(operator_grace, "refuse"),
        patch.object(take_master, "retired"),
        patch.object(master_move, "holders", return_value={old: AgentRecord(old, MASTER, MASTER)}),
        patch.object(master_launch, "_front_doors", return_value=[]),
        patch.object(master_launch, "_starting_leads", return_value=[]),
        patch.object(master_launch, "_seat_occupant", return_value=old),
        patch.object(master_launch, "_new", side_effect=place),
        patch.object(master_critical, "active", return_value=False),
        patch.object(NameRegistry, "resolve", current),
        patch.object(NameRegistry, "slug_of", return_value="probe"),
        redirect_stderr(StringIO()),
    ):
        cast(Any, master_launch)._start_fresh(store, "probe", runtime, 1, nobody(), False, False)
        doors = [opened(old), opened(new)]
        return (
            steps == ["fenced", "placed"]
            and doors == [[False] * 3, [True] * 3]
            and [starts(0), starts(1_200_000)] == [True, False]
        )


def launch_check_store_error() -> bool:
    from scripts.hive import join_checks, join_report
    from scripts.hub.launch_checks import failed_checks
    from scripts.swarm.store import RedisStore

    replies: dict[str, Any] = {
        "get.side_effect": TimeoutError("Timeout reading from socket"),
        "hget.return_value": "join",
    }
    redis = Mock(**replies)
    with (
        patch.object(RedisStore, "claim", return_value=True),
        patch.object(RedisStore, "release", return_value=True),
    ):
        found = join_checks.redis_checks(redis, "probe", "probe")
    errors = found.get("errors", {})
    reason = errors.get("redis_status", {})
    duration = reason.get("duration_ms")
    if not (
        found.get("redis_status") is False
        and all(found.get(name) is True for name in ("redis_claim", "redis_release", "redis_verdict"))
        and set(errors) == {"redis_status"}
        and reason.get("error") == "TimeoutError"
        and reason.get("message") == "Timeout reading from socket"
        and type(duration) is int
        and duration >= 0
    ):
        return False
    miss = join_report.graded({"checks": found})["misses"]["redis_status"]
    label = f"TimeoutError Timeout reading from socket after {duration} ms"
    return (
        join_report.reason_label(miss["reason"]) == label
        and failed_checks({"hive_redis_status": miss}) == f"hive_redis_status ({label})"
    )


def join_check_small_read() -> bool:
    """Whether the hive join check receives under ten kilobytes of a swarm with a large status, and still reports a
    store that does not answer and a login that may not read."""
    from scripts.hive import join_checks
    from scripts.storage.errors import NotPermitted, StoreSilent
    from scripts.swarm.store import RedisStore

    received: list[int] = []

    def answer(name: str) -> str:
        found = "x" * 4_000_000 if name.endswith((":published", ":agents")) else "1"
        received.append(len(found))
        return found

    def checked(read: Any) -> dict[str, Any]:
        redis = Mock(get=Mock(side_effect=read), hgetall=Mock(side_effect=read), hget=Mock(return_value="join"))
        return join_checks.redis_checks(redis, "probe", "probe")

    with (
        patch.object(RedisStore, "claim", return_value=True),
        patch.object(RedisStore, "release", return_value=True),
    ):
        passed = checked(answer)
        failed = [checked(error) for error in (StoreSilent("late"), NotPermitted("refused"))]
    reasons = [found.get("errors", {}).get("redis_status", {}).get("error") for found in failed]
    return (
        passed["redis_status"] is True
        and 0 < sum(received) < 10_000
        and [found["redis_status"] for found in failed] == [False, False]
        and reasons == ["StoreSilent", "NotPermitted"]
    )


def login_quota_account() -> bool:
    """Whether a login session from a shell naming another account stores its quota reading under its own login."""
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from hooks.context import quota_usage
    from scripts import master_claude_login
    from scripts.routing import envs

    shell = {"AGENTIHOOKS_ROUTE_ACCOUNT": "other"}
    limits: dict[str, Any] = {"seven_day": {"used_percentage": 34, "resets_at": 9_000}}
    readings = cast(Any, quota_usage)
    with TemporaryDirectory() as folder, patch.object(quota_usage, "AGENTIHOOKS_HOME", Path(folder)):
        quota_usage.record_rate_limits("stored", limits, master_claude_login.child(shell, Path(folder), "stored"))
        quota_usage.record_rate_limits("declared", limits, envs.claude_interactive_child(shell, "declared"))
        found = [readings.latest_snapshot(name) is not None for name in ("stored", "declared", "other")]
    return found == [True, True, False]


def master_slot_kept() -> bool:
    """Whether a hive keeps slot two at 80 percent of its week used with slot three at 10, and takes three at 98."""
    from scripts import master_claude_login, master_logins

    named = {1: "one", 2: "two", 3: "three"}
    second: dict[str, object] = {"slot": 2, "account": "two"}

    def settled(used: float) -> object:
        def read(account: str, now: float) -> tuple[float, float, float]:
            return 99.0, {"one": 0.0, "two": used, "three": 10.0}[account], now

        with (
            patch.object(master_logins, "usage", read),
            patch.object(master_claude_login, "failed", return_value=False),
        ):
            return master_claude_login.settle(named, second, set(), 1.0).get("slot")

    return [settled(80.0), settled(98.0)] == [2, 3]


def quota_refreshed_notice() -> bool:
    """Whether a session warned about a spent week hears once that it was refreshed with its reset date unchanged,
    a session never warned hears nothing, and a repaint of an idle status line counts for nothing."""
    import os
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from hooks.context import quota_refresh, quota_usage

    def heard(session: str, used: float, api_ms: float) -> str:
        limits: dict[str, Any] = {"seven_day": {"used_percentage": used, "resets_at": 4_000_000_000}}
        quota_usage.record_rate_limits(session, limits, os.environ, api_ms)
        return quota_refresh.notice(session, "claude") or ""

    with TemporaryDirectory() as folder, patch.object(quota_usage, "AGENTIHOOKS_HOME", Path(folder)):
        unwarned = [heard("unwarned", 97, 1), heard("unwarned", 6, 2)]
        first = heard("probe", 97, 1)
        quota_refresh.told("probe", {"seven_day": (97, 90)}, time.time(), "claude")
        repainted = heard("probe", 6, 1)
        refreshed, *later = [heard("probe", 6, 2), heard("probe", 6, 2), heard("probe", 5, 3)]
    return "QUOTA REFRESHED" in refreshed and not any((*unwarned, first, repainted, *later))


def hook_caches_without_redis() -> bool:
    """Whether a read stays refused until a compaction and a signal ends its life, all in files with no Redis asked."""
    import os
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from hooks import config, hook_manager
    from hooks.context import branch_guard, enforcement, file_read_cache, swarm_refocus
    from scripts.swarm import store

    scopes = ("probe", "probe/scout")
    manager, guard = cast(Any, hook_manager), cast(Any, branch_guard)
    with (
        TemporaryDirectory() as folder,
        patch.object(config, "AGENTIHOOKS_HOME", Path(folder)),
        patch.object(branch_guard, "AGENTIHOOKS_HOME", Path(folder)),
        patch.object(store, "shared_client", return_value=None) as asked,
        patch.object(hook_manager, "log"),
        patch.object(hook_manager, "_request_trace_flush"),
        patch.object(swarm_refocus, "mark_compacted"),
        patch.object(enforcement, "reset_session_delivery"),
    ):
        text = Path(folder) / "text"
        text.write_text("one")

        def refused() -> list[bool]:
            return [file_read_cache.was_file_read(scope, str(text)) for scope in scopes]

        for scope in scopes:
            file_read_cache.mark_file_read(scope, str(text))
        held = refused()
        manager.on_pre_compact({"session_id": "probe"})
        guard.set_pr_signal("probe")
        armed = guard._has_pr_signal("probe")
        os.utime(guard._pr_signal_flag("probe"), (0, 0))
        ended = not guard._has_pr_signal("probe")
        return held == [True, True] and refused() == [False, False] and armed and ended and not asked.called


def hive_store_outage() -> bool:
    """Whether a hive step keeps the daemon through an unanswered message server and still raises any other error."""
    from nats.errors import ConnectionClosedError
    from nats.errors import TimeoutError as Unanswered
    from nats.js.errors import ServiceUnavailableError

    from scripts.hive import daemon_failures

    writes = daemon_failures.WriteFailures()

    def survives(error: Exception) -> bool:
        kept = not writes.step("probe", Mock(side_effect=error)) and writes.transport is error
        return kept and isinstance(error, daemon_failures.lost())

    if not all(map(survives, (ServiceUnavailableError(code=503), Unanswered(), ConnectionClosedError()))):
        return False
    try:
        writes.step("probe", Mock(side_effect=ValueError("probe")))
    except ValueError:
        return writes.active["probe"]["count"] == 3
    return False


def worker_question_route() -> bool:
    """Whether a worker's question to an absent operator goes to the master once, and a routed or answered one passes."""
    import os
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from hooks import config, hook_manager
    from hooks.context import conditions, operator_mode

    manager, presence = cast(Any, hook_manager), cast(Any, operator_mode)

    def stopped(session: str, text: str) -> str:
        return manager._stop_block_for({"session_id": session, "last_assistant_message": text}) or ""

    with TemporaryDirectory() as folder:
        worker = {
            "AGENTIHOOKS_HOME": folder,
            "LEDGER_DIR": folder,
            "AGENTIHOOKS_SWARM": "probe",
            "AGENTIHOOKS_AGENT_NAME": "engineer@probe",
            "AGENTIHOOKS_SWARM_TASK": "probe",
        }
        with (
            patch.dict(os.environ, worker),
            patch.object(config, "AGENTIHOOKS_HOME", Path(folder)),
            patch.object(conditions, "stop_block", return_value=None),
        ):
            presence.observe("present", "operator on", True)
            passed = [
                stopped("routed", "Sent to master@probe: should I continue?"),
                stopped("present", "Should I continue?"),
            ]
            first, second = (stopped("waiting", "Please type yes in this pane to continue.") for _ in range(2))
    return "agentihooks msg send master@probe" in first and not second and not any(passed)


def message_step_expiry() -> bool:
    """Whether each message step lets the pass succeed once its deadline expired and fails it on any other error."""
    from contextlib import redirect_stderr
    from importlib import import_module
    from io import StringIO

    from scripts.tick import registry
    from scripts.tick.deadline import Deadline

    for module in ("focus_push", "master_loop", "pending_scope"):
        import_module(f"scripts.tick.steps.{module}")
    steps = {step.name: cast(Any, step) for step in registry.steps()}

    def fails(name: str, error: Exception, seconds: float) -> bool:
        replies: dict[str, Any] = {"marked.side_effect": error, "update_task.side_effect": error}
        port = Mock(**replies)
        box: dict[str, Any] = {}
        state: dict[str, Any] = {
            "tools": SimpleNamespace(coordination=port, ledger=port, inbox=port),
            "deadline": Deadline.after(seconds),
            "slug": "probe",
            "doc": {"tasks": [{"id": "probe", "pending_scope": ["probe"]}]},
            "view": Mock(),
            "box": box,
        }
        with redirect_stderr(StringIO()):
            steps[name].call(None, state.__getitem__)
        return box.get("raised") is error

    return all(
        not fails(name, TimeoutError("probe"), 0)
        and fails(name, TimeoutError("probe"), 60)
        and fails(name, ValueError("probe"), 0)
        for name in ("focus id push", "master loop", "deliver pending scope")
    )


def master_loop_pooled_item() -> bool:
    """Whether a repeated master loop send is confirmed at every seat of its swarm and refused anywhere else."""
    from scripts.swarm import master_loop
    from scripts.tick.deadline import Deadline

    def confirmed(address: str, named: str) -> bool:
        held = SimpleNamespace(id=master_loop.item_id("probe", None), ref=named, address=address)
        inbox = cast(Any, SimpleNamespace(send=Mock(return_value=held)))
        return master_loop.deliver(inbox, Deadline.after(60), "probe", None, "duties")[0]

    own = master_loop.ref("probe", None)
    seats = ("master@probe", "slave@probe", "master-2@probe", "slave-2@probe")
    strangers = ("master-2@other", "engineer@other", "master@323133-1471")
    return (
        all(confirmed(seat, own) for seat in seats)
        and not any(confirmed(address, own) for address in strangers)
        and not confirmed(seats[2], "other")
    )


def master_count_lanes() -> bool:
    """Whether only engineer, CI and planner agents size the master seats: beside a master, a slave and a dispatcher,
    one agent short of a step wants one master and the full step wants two."""
    from scripts.swarm.store import DISPATCH, MASTER, SLAVE, AgentRecord
    from scripts.swarm_v2 import master_scale

    step, lanes = 12, ("eng", "ci", "plan")
    beside = [AgentRecord(lane, lane, lane) for lane in (MASTER, SLAVE, DISPATCH)]
    full = [AgentRecord(f"{lanes[i % 3]}-{i}", lanes[i % 3], f"t{i}") for i in range(step)]
    stepped = cast(Any, master_scale).stepped
    return (stepped(step, [*full[1:], *beside]), stepped(step, [*full, *beside])) == (1, 2)


def lab_count_outside_turn() -> bool:
    """Whether the lab counts a finished attempt once and without the turn its other queue writes take."""
    from scripts.ci_lab import queue

    marked: set[tuple[str, str]] = set()

    def exists(key: str) -> int:
        return 1

    def hsetnx(key: str, field: str, value: int) -> int:
        fresh = (key, field) not in marked
        marked.add((key, field))
        return int(fresh)

    def run_step(body: Callable[[Any], int], script: Any) -> int:
        return body(SimpleNamespace(exists=exists, hsetnx=hsetnx))

    replies: dict[str, Any] = {"on_records.return_value": True, "run_step.side_effect": run_step}
    turn = MagicMock()
    with patch.object(queue, "Lock", return_value=turn):
        jobs = queue.Queue(Mock(**replies))
    job = cast(Any, SimpleNamespace(id="probe", attempts=0))
    counted = [jobs.tally(job), jobs.tally(job)]
    waited = turn.__enter__.call_count
    jobs.offer("probe", 1, 0)
    return counted == [True, False] and (waited, turn.__enter__.call_count) == (0, 1)


def lab_missing_inputs_named() -> bool:
    """Whether the lab refuses a repository without its inputs before it reads one, naming each missing file."""
    from pathlib import Path

    from scripts.ci_lab import scheduler
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.units import Priority

    expander = scheduler.MirrorExpander(Path("node"), Path("stores"), Mock(), Mock(), Mock())
    request = GradeRequest("probe", "head", "base", Priority.PULL_REQUEST, "probe", False)
    with (
        patch.object(expander, "_mirror"),
        patch.object(expander, "_files", return_value={}),
        patch.object(expander, "_diffed", return_value=("", {})),
        patch.object(expander, "_git", side_effect=ValueError("read an input first")),
    ):
        try:
            expander.expand(request)
        except ValueError as refusal:
            paths = ".github/workflows/test.yml, .github/input-keys.json, delivery.yaml"
            return str(refusal) == f"probe lacks lab inputs at base: {paths}"
    return False


def cut_holds_and_groups() -> bool:
    """Whether a task every cut hold stopped can be claimed, an unfinished dependency still holds one, and the ledger
    refuses to group two tasks."""
    from copy import deepcopy

    from scripts.swarm import claim_hold
    from scripts.swarm_ledger import ledger_groups, ledger_tasks
    from scripts.swarm_ledger.repository import hierarchy

    def task(name: str, **fields: Any) -> dict[str, Any]:
        return {"id": name, "title": name, "state": "open", "lane": "eng", "phase": "later", **fields}

    def record(verb: str, target: str) -> dict[str, Any]:
        return {"verb": verb, "target": target, "by": "master@probe", "at": 1, "reason": ""}

    def context() -> Any:
        kept: dict[str, Any] = {"refused": [], "dropped": [], "events": [], "unstored": set(), "meta": {}, "stamps": {}}
        return MagicMock(at=1, rev=1, slug="probe", dirty=False, author=str, **kept)

    def held(name: str) -> str:
        return claim_hold.hold(rows[name], rows, doc, graph, "", "probe")

    unproven = {"awaiting": "verify", "contract": {"after": "yes", "after_at": "99999999999999"}}
    tasks = [
        task("stopped", description="Thin.", enhancement="needed", **unproven),
        task("other", phase="first"),
        task("waiting", depends_on=["other"]),
    ]
    phases = [{"id": "first", "title": "first"}, {"id": "later", "title": "later", "depends_on": ["first"]}]
    freezes = [record("freeze", "tasks/stopped"), record("focus", "tasks/other")]
    doc: dict[str, Any] = {"overview": "o", "tasks": tasks, "phases": phases, "freezes": freezes, "planning": "auto"}
    rows = {row["id"]: row for row in tasks}
    graph: dict[str, Any] = cast(Any, hierarchy).project(doc)[0]
    if held("stopped") or held("waiting") != "it waits on task other":
        return False
    before, group = deepcopy(doc), context()
    fold = {"op": "task_group", "id": "fold", "by": "swarm", "item": "tasks/other", "members": ["waiting"]}
    if ledger_groups.apply(doc, fold, group) or not group.refused or doc != before:
        return False
    claim = {
        "op": "task_update",
        "id": "claim",
        "by": "swarm",
        "item": "tasks/stopped",
        "fields": {"state": "claimed", "claimed_by": "engineer@probe-0001"},
    }
    return ledger_tasks.apply(doc, claim, context()) and rows["stopped"]["claimed_by"] == "engineer@probe-0001"


def lab_plant_without_delivery() -> bool:
    """Whether the lab takes in a plant branch head it never received, by the time and actor of its push, and leaves
    alone one it knows and one pushed more than a day ago."""
    from datetime import UTC, datetime

    from scripts.ci_lab import reconciliation

    now_ms = 2 * reconciliation.FRESH_MS
    pushes = {"lost": now_ms - 1000, "graded": now_ms - 1000, "old": now_ms - reconciliation.FRESH_MS - 1}

    def pushed(repo: str, ref: str, head: str) -> tuple[datetime, str]:
        return datetime.fromtimestamp(pushes[head] / 1000, UTC), "pusher"

    def known(repo: str, head: str) -> bool:
        return head == "graded"

    reader = Mock(return_value=[], pushed=pushed)
    reader.plants.return_value = {f"refs/{head}": head for head in pushes}
    taken, lines = reconciliation.Reconciliation().run(reader, now_ms, frozenset({"probe/lab"}), known)
    found = [(event.event, event.repo, event.head, event.actor) for event in taken]
    return not lines and found == [("plant", "https://github.com/probe/lab", "lost", "pusher")]


def lab_stale_test_names() -> bool:
    """Whether the lab runs a test module changed since its manifest whole, keeps the tests of an unchanged one by name
    and makes no unit for one the head lacks."""
    from scripts.ci_lab import expand_tests
    from scripts.ci_lab.digests import Toolchain

    kept, changed, gone = "tests/test_kept.py", "tests/test_changed.py", "tests/test_gone.py"
    record: dict[str, Any] = {"units": [], "files": [], "escapes": False}
    manifest: dict[str, Any] = {"units": [], "tests": {f"{path}::test_a": record for path in (kept, changed, gone)}}
    tree = {kept: b"def test_a():\n    pass\n", changed: b"def test_b():\n    pass\n"}
    former = {kept: "1", changed: "2", gone: "3"}
    toolchain = Toolchain("3.12", {}, "lock", "project", "image", {})
    found = expand_tests.units(manifest, tree, {kept: "1", changed: "9"}, {}, toolchain, former)
    return [unit.members for unit in found] == [(f"{kept}::test_a",), (changed,)]


def lab_unbuilt_head_refused() -> bool:
    """Whether the first unit that misses a package ends its lease at once and refuses every open unit of its head by
    the name of that package."""
    from scripts.ci_lab import unbuilt
    from scripts.ci_lab.leases import Leases
    from scripts.ci_lab.scheduler import Slot

    queue = MagicMock()
    queue.configure_mock(**{"holds.return_value": False, "members.return_value": set[str]()})
    ended = Leases(queue, 1, lambda: 0, lambda _: None, 1).crash("tried", "token", "probe", ["probe-package"])
    queue.job.return_value = SimpleNamespace(crash=queue.crash.call_args.args[2])
    tried = Slot("test", "tried", [], job="tried", outcome=queue.finish.call_args.args[2])
    slots = [tried, Slot("test", "other", [], job="other", held=True)]
    state = SimpleNamespace(run="probe", repo="probe", head="head", refusal="", superseded=False)
    state.units = {slot.key: slot for slot in slots}
    replies: dict[str, Any] = {"queue": queue, "grades_of.return_value": [], "ports.packages": None}
    unbuilt.end(Mock(**replies), cast(Any, state))
    named = "does not hold: probe-package." in unbuilt.lines(state.refusal, True, slots)
    return ended and named and [slot.outcome for slot in slots] == ["unbuilt", "unbuilt"]


def lab_unexpanded_grade() -> bool:
    """Whether a head pushed to a lab grade ref that cannot expand answers one failed grade naming its error, with no
    check run posted."""
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from scripts.ci_lab import scheduler
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.objects import LocalObjects
    from scripts.ci_lab.units import Priority

    kept: dict[str, scheduler.State] = {}

    def save(state: scheduler.State) -> None:
        kept[state.run] = state

    client, checks = MagicMock(), Mock()
    client.configure_mock(**{"smembers.return_value": set[str](), "hvals.return_value": list[str]()})
    ports = scheduler.Ports(Mock(), Mock(), checks, Mock())
    request = GradeRequest("probe", "head", "base", Priority.PULL_REQUEST, "probe", False)
    with TemporaryDirectory() as folder:
        objects = LocalObjects(Path(folder))
        engine = cast(Any, scheduler.Scheduler(client, objects, ports, scheduler.Settings(frozenset())))
        with patch.object(engine, "save", save), patch.object(engine, "grade", kept.get):
            engine._refuse(request, "probe", "refs/grade/probe", KeyError("probe"), 1)
            grades = engine.grades_of("head")
    answered = [(grade["class"], grade["conclusion"], grade.get("error")) for grade in grades]
    return answered == [("pull_request", "failure", "KeyError: 'probe'")] and not checks.called


def transfer_write_retries() -> bool:
    """Whether a handoff transfer is written when one write came between and refused once every try conflicts."""
    from scripts.handoff import transfers
    from scripts.storage.errors import Changed
    from scripts.swarm.store import SwarmError

    row = {"id": "probe", "seat": "", "task": "", "successor": "", "at": 1, "binding": {"state": "pending"}}

    def written(conflicts: int) -> bool:
        store = cast(Any, MagicMock())
        store.redis.hget.return_value = json.dumps(row)
        pipe = store.redis.pipeline.return_value.__enter__.return_value
        pipe.configure_mock(**{"execute.side_effect": [Changed()] * conflicts + [None]})
        try:
            cast(Any, transfers).fresh(store, "probe", "probe", 1)
        except SwarmError:
            return False
        return True

    with patch.object(transfers, "LONGEST_PAUSE_S", 0):
        return written(1) and not written(transfers.TRIES)


def master_start_keeps_session() -> bool:
    """Whether a master start whose spawn call raised keeps its record while the session lives or cannot be read, and
    drops it once the session is gone."""
    from contextlib import redirect_stderr
    from io import StringIO

    from scripts.handoff import transfers
    from scripts.swarm import affinity, capacity, master_launch, master_start
    from scripts.swarm.tick import SpawnError, SwarmError

    name = "master@abcdef-0001"
    gone: set[str] = set()

    def kept(answer: Any) -> bool:
        names: dict[str, Any] = {"next_name.return_value": name, "agents.return_value": []}
        calls: dict[str, Any] = {"spawn.side_effect": SpawnError("probe"), "live_names.side_effect": [answer]}
        store: Any = Mock(**names)
        runtime: Any = Mock(**calls)
        try:
            cast(Any, master_launch)._new(store, "probe", runtime, 1, False)
        except SwarmError:
            return bool(runtime.spawn.called and not store.drop_agent.called)
        return False

    with (
        patch.object(transfers, "attach"),
        patch.object(transfers, "failed"),
        patch.object(affinity, "handed_off"),
        patch.object(affinity, "failed"),
        patch.object(master_start, "read", return_value={}),
        patch.object(master_start, "begin"),
        patch.object(master_launch, "primed"),
        patch.object(master_launch, "_filled", return_value={}),
        patch.object(capacity, "feed_spent"),
        redirect_stderr(StringIO()),
    ):
        return [kept({name}), kept(SwarmError("probe")), kept(gone)] == [True, True, False]


def tick_master_start_keeps_session() -> bool:
    """Whether an automatic master start whose spawn call raised keeps its record while the session lives or cannot be
    read, and drops it once the session is gone."""
    from contextlib import redirect_stderr
    from io import StringIO

    from scripts.handoff import transfers
    from scripts.swarm import affinity, master_launch, master_move, master_start, master_tick_launch, seat_spawn
    from scripts.swarm.tick import MASTER, AgentRecord, SpawnError, SwarmError
    from scripts.swarm_v2 import finished_seats
    from scripts.tick.steps import masters

    record = AgentRecord("master@abcdef-0001", MASTER, MASTER, state="starting", seat="master@probe")
    gone: set[str] = set()

    def place(*launch: Any) -> None:
        launch[-1](record)
        raise seat_spawn.SeatFailed(record, SpawnError("probe"))

    def kept(answer: Any) -> bool:
        listed: dict[str, Any] = {"agents.return_value": [], "redis.get.return_value": None}
        calls: dict[str, Any] = {"live_names.side_effect": [answer]}
        store: Any = Mock(**listed)
        runtime: Any = Mock(**calls)
        cast(Any, masters)._launch_master("probe", SimpleNamespace(state="running"), store, runtime, 1, False)
        return not store.drop_agent.called

    with (
        patch.object(transfers, "attach"),
        patch.object(transfers, "failed"),
        patch.object(affinity, "handed_off"),
        patch.object(affinity, "failed"),
        patch.object(finished_seats, "end", return_value=[]),
        patch.object(master_launch, "_filled", return_value={"id": MASTER}),
        patch.object(master_move, "pinned"),
        patch.object(master_start, "read", return_value={"task": {"id": MASTER}}),
        patch.object(master_start, "begin"),
        patch.object(master_start, "failed", return_value=[]),
        patch.object(master_tick_launch, "pending", return_value=False),
        patch.object(seat_spawn, "placed_elsewhere", return_value=""),
        patch.object(seat_spawn, "no_slot", return_value=""),
        patch.object(seat_spawn, "place", side_effect=place) as placed,
        redirect_stderr(StringIO()),
    ):
        answers = [kept({record.name}), kept(SwarmError("probe")), kept(gone)]
        return answers == [True, True, False] and placed.call_count == len(answers)


def launch_slot_refusals() -> bool:
    """Whether an account keeps the hub's ceiling beside a hive that reports a smaller one, and a launch whose slot
    request got no answer asks again until its deadline."""
    import os

    from scripts import session_bands
    from scripts.events.config import BusConfig
    from scripts.events.memory import open_bus
    from scripts.hive import account_slots

    def reading(cap: int) -> dict[str, Any]:
        return {
            "slots": [{"harness": "claude", "account": "probe", "kind": "subscription", "cap": cap}],
            "sessions": {"claude:probe": 0},
        }

    bus: Any = open_bus(BusConfig())
    try:
        with patch.dict(os.environ, {session_bands.HIVE_CEILING_ENV: "2"}):
            old, new = (
                account_slots.Slots(bus, hive, lambda cap=cap: reading(cap)) for hive, cap in (("a", 1), ("b", 2))
            )
            taken = [old.take("one", "claude"), new.take("two", "claude"), new.take("three", "claude")]
    finally:
        bus.close()
    asked = Mock(side_effect=[TimeoutError("no answer"), "probe"])
    remote = account_slots.Remote(asked, "a", lambda: reading(1), 60_000, lambda: 0, Mock())
    try:
        answered = remote.take("one", "claude")
    except TimeoutError:
        return False
    return taken == ["probe", "probe", None] and answered == "probe"


def planner_outbox_folder() -> bool:
    """Whether a Codex planner launch creates and grants the outbox folder, and old records replay first and once."""
    from contextlib import redirect_stderr
    from io import StringIO
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from hooks import config
    from scripts.inbox import outbox
    from scripts.swarm import runtime

    def queued(text: str) -> dict[str, Any]:
        args = {"address": "probe", "text": text, "ref": "", "fyi": False, "task": ""}
        return outbox.record("post", "planner@probe", args)

    store = Mock()
    with (
        TemporaryDirectory() as folder,
        patch.object(config, "AGENTIHOOKS_HOME", Path(folder)),
        redirect_stderr(StringIO()),
    ):
        profile = cast(Any, runtime)._codex_planner({"HOME": folder, "AGENTIHOOKS_HOME": folder}, folder)[1]
        granted = f'{json.dumps(str(outbox.home()))}="write"' in profile and outbox.home().is_dir()
        (Path(folder) / outbox.NAME).write_text(json.dumps(queued("old")) + "\n")
        cast(Any, outbox).append(queued("new"))
        outbox.flush(store)
        outbox.flush(store)
    return granted and [call.args[2] for call in store.send.call_args_list] == ["old", "new"]


def message_kept_nats_timeout() -> bool:
    """Whether a send that meets a NATS timeout waits in the outbox with the send behind it, and both arrive once and in
    order when NATS answers, also when the first was stored before the timeout."""
    from contextlib import redirect_stderr
    from io import StringIO
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from nats.errors import TimeoutError as Unanswered

    from hooks import config
    from scripts.inbox import outbox
    from scripts.inbox.store import DuplicateItem

    box = cast(Any, outbox)

    def arrives_once(landed: bool) -> bool:
        stored: list[tuple[str, str]] = []
        silent = [True]

        def send(by: str, address: str, text: str, item_id: str, **rest: Any) -> str:
            if silent:
                if landed and not stored:
                    stored.append((item_id, text))
                raise Unanswered
            if item_id in dict(stored):
                raise DuplicateItem(item_id)
            stored.append((item_id, text))
            return item_id

        store = SimpleNamespace(send=send)
        with (
            TemporaryDirectory() as folder,
            patch.object(config, "AGENTIHOOKS_HOME", Path(folder)),
            redirect_stderr(StringIO()),
        ):
            for text in ("first", "second"):
                box.post(store, outbox.Post("engineer@probe", "probe", text))
            box.flush(store)
            waiting = box.status()["queued"]
            silent.clear()
            box.flush(store)
            box.flush(store)
            left = box.status()
        return waiting == 2 and [text for _, text in stored] == ["first", "second"] and not any(left.values())

    return arrives_once(landed=False) and arrives_once(landed=True)


def _counting_store(count: int) -> tuple[Any, Any, list[Any]]:
    """A store that holds no value, the shared name records and ``count`` agents; both mocks record each request."""
    from scripts.swarm.store import AgentRecord

    def joined(*parts: str) -> str:
        return ":".join(parts)

    def unset(keys: list[str]) -> list[str]:
        return [""] * len(keys)

    def unset_fields(key: str, fields: list[str]) -> list[str]:
        return unset(fields)

    def unnamed(keys: list[str]) -> list[None]:
        return [None] * len(keys)

    def pipeline(*args: Any, **options: Any) -> Any:
        pipe: Any = MagicMock()

        def answers() -> list[list[str]]:
            return [[]] * (len(pipe.method_calls) - 1)

        pipe.__enter__.return_value = pipe
        pipe.configure_mock(**{"execute.side_effect": answers})
        return pipe

    client: Any = MagicMock()
    client.configure_mock(
        **{
            "pipeline.side_effect": pipeline,
            "hmget.side_effect": unset_fields,
            "mget.side_effect": unset,
            "get.return_value": "",
        }
    )
    names: Any = Mock(watch_key="probe", get_many=Mock(side_effect=unnamed), get=Mock(return_value=None))
    agents = [AgentRecord(f"probe-{n}", "eng", "probe", execution_id=str(n), hive="probe") for n in range(count)]
    return SimpleNamespace(redis=client, key=joined, agents=Mock(return_value=agents)), names, agents


def local_session_names_one_read() -> bool:
    """Whether a listing of the local sessions reads all their names at once and asks nothing for one without a name."""
    from scripts import terminate_agent
    from scripts.events import state
    from scripts.swarm import name_state, naming

    def unnamed(keys: list[str]) -> list[None]:
        return [None] * len(keys)

    names: Any = Mock(get_many=Mock(side_effect=unnamed), get=Mock(return_value=None))
    argvs = (("claude", "--name", "one"), ("claude", "--name", "two"), ("claude",))
    table = {
        pid: terminate_agent.Process(pid, 1, pid, pid, 100, "S", "claude", argv) for pid, argv in enumerate(argvs, 2)
    }
    with (
        patch.object(state, "backend", return_value="nats"),
        patch.object(name_state, "shared_store", return_value=names),
        patch.object(naming, "registry", return_value=naming.NameRegistry(None)),
        patch.object(terminate_agent, "processes", return_value=table),
    ):
        listed = cast(Any, terminate_agent).sessions(Path("/nonexistent"), {}, "probe")
    asked = [call.args[0] for call in names.get_many.call_args_list]
    wanted = [name_state.state_key("alias", name) for name in ("one", "two")]
    return [session.name for session in listed] == ["", "one", "two"] and asked == [wanted] and not names.get.called


def status_batched_reads() -> bool:
    """Whether the status report reads the stored values of eight agents in as many requests as those of one."""
    from scripts.hive import scope
    from scripts.swarm import name_state, status

    def requests(count: int) -> int:
        store, names, agents = _counting_store(count)
        with (
            patch.object(scope, "member", return_value="probe"),
            patch.object(name_state, "shared_store", return_value=names),
        ):
            status.agent_reads(store, "probe", agents)
        return len(store.redis.mock_calls) + len(names.mock_calls)

    return requests(8) == requests(1)


def reap_batched_reads() -> bool:
    """Whether a reap pass lists eight agents, reads their recorded starts, claim leases and session values, and
    answers the single reads of each, in as many requests as for one."""
    from scripts.hive import scope
    from scripts.hub import owned_leases, reconciler
    from scripts.swarm import agent_reads, idle, name_state

    def requests(count: int) -> int:
        store, names, agents = _counting_store(count)
        real = SimpleNamespace(from_environ=lambda: SimpleNamespace(backend="nats"))
        starts = Mock(get_many=Mock(side_effect=names.get_many.side_effect), get=Mock(return_value=None))
        bus: Any = MagicMock()
        bus.for_swarm.return_value.state.return_value = starts
        with (
            patch.object(scope, "member", return_value="probe"),
            patch.object(name_state, "shared_store", return_value=names),
            patch.object(reconciler, "BusConfig", real),
            patch.object(owned_leases, "BusConfig", real),
            patch.object(reconciler, "open_bus", return_value=bus),
            agent_reads.one_pass(store, "probe"),
        ):
            reconciler.legacy_agents(store, "probe")
            owned_leases.renew(store, "probe", [], 1)
            agent_reads.load(store, "probe")
            for agent in agents:
                for read in (idle.heartbeat, idle.wait, idle.last_prompt):
                    read(store.redis, "probe", agent.name)
        return sum(len(mock.mock_calls) for mock in (store.agents, store.redis, names, bus))

    return requests(8) == requests(1)


def exits_batched_reads() -> bool:
    """Whether an exits sweep over eight live agents, open mail at one seat, makes as many requests as over one."""
    from dataclasses import replace

    from scripts.hive import scope
    from scripts.inbox import exits
    from scripts.inbox.store import InboxStore
    from scripts.swarm import name_state, naming
    from scripts.swarm.store import RedisStore

    def requests(count: int) -> int:
        counted, names, bare = _counting_store(count)
        agents = [
            replace(agent, name=naming.build("engineer", "abc123", n + 1), seat=f"eng-{n}@probe")
            for n, agent in enumerate(bare)
        ]
        holders = {agent.seat: agent.name for agent in agents}
        client: Any = counted.redis
        pipes: list[Any] = []

        def answer(command: str, key: str) -> Any:
            if command == "smembers":
                return set[str]()
            if command == "hgetall":
                held = holders.get(key.rpartition(":")[2])
                return {"occupant": held, "generation": "1"} if held else {}
            return int(command == "zcard" and key.endswith(":open:eng-0@probe"))

        def pipeline(**options: Any) -> Any:
            pipe: Any = MagicMock()

            def answers() -> list[Any]:
                return [answer(command, args[0]) for command, args, _ in pipe.method_calls[:-1]]

            pipe.__enter__.return_value = pipe
            pipe.configure_mock(**{"execute.side_effect": answers})
            pipes.append(pipe)
            return pipe

        def unlisted(key: str) -> set[str]:
            return set()

        client.configure_mock(
            **{"pipeline.side_effect": pipeline, "smembers.side_effect": unlisted, "hget.return_value": None}
        )
        store: Any = RedisStore(client)
        with (
            patch.object(scope, "member", return_value="probe"),
            patch.object(name_state, "shared_store", return_value=names),
            patch.object(store, "agents", return_value=agents) as listed,
        ):
            cast(Any, exits).sweep(InboxStore(client), "probe", store, dict[str, Any])
        asked = [args[0] for pipe in pipes for command, args, _ in pipe.method_calls if command == "hgetall"]
        seats = [key for key in asked if key.rpartition(":")[2] in holders]
        whole = len(seats) == count and len(asked) == count + 1
        return len(client.mock_calls) + len(names.mock_calls) + listed.call_count if whole else -count

    return requests(8) == requests(1)


def codex_ended_rows() -> bool:
    """Whether a tick deletes the rows of ended Codex launches and keeps a running, an unknown and a listed one."""
    from dataclasses import asdict, replace

    from scripts.codex_session.binding import CONNECTED, EXITED, FAILED, RECORDS, TransportRecord
    from scripts.swarm.execution import ExecutionRegistry

    gone = TransportRecord("exited", 1, "eng-1@probe", "gone", "probe", "unix:///probe", state=EXITED)
    launches = [
        gone,
        replace(gone, execution_id="failed", state=FAILED),
        replace(gone, execution_id="running", state=CONNECTED),
        replace(gone, execution_id="unknown", state="probe"),
        replace(gone, execution_id="listed", agent_name="listed"),
    ]
    rows = {launch.execution_id: json.dumps(asdict(launch)) for launch in launches}

    def key(slug: str, part: str) -> str:
        return part

    def stored(part: str) -> list[str]:
        return list(rows.values()) if part == RECORDS else []

    def delete(part: str, *names: str) -> None:
        for name in names:
            rows.pop(name)

    client = Mock(hvals=Mock(side_effect=stored), hdel=Mock(side_effect=delete))
    registry = ExecutionRegistry(
        cast(Any, SimpleNamespace(redis=client, key=key, listed=Mock(return_value={"listed"})))
    )
    with (
        patch.object(registry, "archive"),
        patch.object(registry, "agents", return_value=[]),
        patch.object(registry, "occupants", return_value={}),
    ):
        registry.reconcile("probe", Mock(live_names=Mock(return_value=set())), 1)
    return set(rows) == {"running", "unknown", "listed"}


def codex_pump_bound_thread() -> bool:
    from dataclasses import asdict

    from scripts.codex_session import protocol
    from scripts.inbox.codex import RESOLVED, TURN_COMPLETED, TURN_STARTED, Binding, Pump
    from scripts.swarm import naming

    connection = Mock(spec=protocol.Connection)
    transport = Mock()
    transport.require.return_value = SimpleNamespace(active_turn_id="")
    binding = Binding(
        connection,
        "planner-thread",
        naming.build("engineer", "abc123", 1),
        "probe",
        transport,
        reconnect=lambda: Mock(spec=protocol.Connection),
    )
    pump = Pump(Mock(), binding)
    pump.receipts.recover = Mock(return_value=[])
    approval = "item/commandExecution/requestApproval"
    refusal = {"codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 402}}, "message": "probe account refused"}
    with (
        patch.object(pump.dispatcher, "own"),
        patch.object(protocol, "resume_thread"),
        patch.object(protocol, "read_thread", return_value={"turns": []}),
    ):
        for start in (pump.start, pump._reconnect):
            start()
            listener = pump.binding.connection.listener
            listener({"method": TURN_STARTED, "params": {"threadId": binding.thread_id, "turn": {"id": "planner"}}})
            listener({"id": 90, "method": approval, "params": {"threadId": binding.thread_id}})
            before = asdict(pump.state)
            for message in (
                {"method": TURN_STARTED, "params": {"threadId": "scout-thread", "turn": {"id": "scout"}}},
                {
                    "method": TURN_COMPLETED,
                    "params": {
                        "threadId": "scout-thread",
                        "turn": {"id": "scout", "status": "failed", "error": refusal},
                    },
                },
                {"id": 91, "method": approval, "params": {"threadId": "scout-thread"}},
                {"method": RESOLVED, "params": {"threadId": "scout-thread", "requestId": 90}},
            ):
                listener(message)
                if asdict(pump.state) != before:
                    return False
            listener({"method": TURN_COMPLETED, "params": {"threadId": binding.thread_id, "turn": {"id": "planner"}}})
            if pump.state.active_turn or pump.state.requests or pump.state.ended != "planner":
                return False
            listener({"id": 92, "method": approval})
            if pump.state.requests != {92: approval}:
                return False
            listener({"method": RESOLVED, "params": {"requestId": 92}})
            listener({"method": TURN_STARTED, "params": {"turn": {"id": "threadless"}}})
            if pump.state.requests or pump.state.active_turn != "threadless":
                return False
    return True


def cleanup_batched_reads() -> bool:
    """Whether automated cleanup reads eight agents with an open question each in as many requests as one of them."""
    from scripts.hive import scope
    from scripts.swarm import automated_gc, name_state, outage
    from scripts.swarm.store import AgentRecord

    def joined(*parts: str) -> str:
        return ":".join(parts)

    def stored(keys: list[str]) -> list[str]:
        record: dict[str, Any] = {"idle_answers": 0, "answers": [], "last_probe": 0, "delivered": True}
        return [json.dumps(record | {"request": key}) if "automated-gc" in key else "" for key in keys]

    def unnamed(keys: list[str]) -> list[None]:
        return [None] * len(keys)

    def requests(count: int) -> int:
        client: Any = MagicMock()
        names: Any = Mock(watch_key="probe")
        pipes: list[Any] = []

        def pipeline(**options: Any) -> Any:
            pipe: Any = MagicMock()

            def answers() -> list[list[str]]:
                return [["probe", "swarm", "", "delivered", "", ""]] * (len(pipe.method_calls) - 1)

            pipe.__enter__.return_value = pipe
            pipe.configure_mock(**{"execute.side_effect": answers})
            pipes.append(pipe)
            return pipe

        client.configure_mock(**{"pipeline.side_effect": pipeline, "mget.side_effect": stored})
        names.get_many = Mock(side_effect=unnamed)
        agents = [
            AgentRecord(
                f"probe-{n}",
                "eng",
                "probe",
                seat=f"eng-{n}@probe",
                execution_id=str(n),
                hive="probe",
                profile_decision={"automated": {"swarm": "probe", "seat": f"eng-{n}@probe"}},
            )
            for n in range(count)
        ]
        store: Any = Mock(redis=client, key=joined)
        store.agents.return_value = agents
        runtime: Any = Mock()
        runtime.observe.return_value = SimpleNamespace(state="working", typed="", prompt_title="", provider_error="")
        with (
            patch.object(scope, "member", return_value="probe"),
            patch.object(name_state, "shared_store", return_value=names),
            patch.object(outage, "open_records", return_value=[]),
        ):
            automated_gc.run("probe", store, Mock(), runtime, automated_gc.LIMIT_MS)
        asked = sum(name == "hmget" for pipe in pipes for name, _, _ in pipe.method_calls)
        return len(client.mock_calls) + len(names.mock_calls) if asked == count else -count

    return requests(8) == requests(1)


def storage_own_errors() -> bool:
    """Whether a store that was cut off and a command it cannot take each raise our own class."""
    from scripts.inbox import record_commands
    from scripts.inbox.record_store import as_redis
    from scripts.storage import errors

    def lost() -> None:
        with as_redis():
            raise ConnectionError("the probe cut the store off")

    def raises(call: Callable[[], object], ours: type[Exception]) -> bool:
        try:
            call()
        except Exception as error:
            return isinstance(error, ours)
        return False

    return raises(lost, errors.StoreGone) and raises(
        lambda: record_commands.zadd(cast(Any, None), "probe", {}), errors.BadValue
    )


def unstarted_session_freed() -> bool:
    """Whether a session admitted with no launch check is freed once its launch window passed, and an earlier, a started
    or a listed one is kept."""
    from scripts.hive import execution_stop, reports
    from scripts.hub.launch_checks import HUNG_MS, LaunchChecks
    from scripts.swarm import launch_check
    from scripts.swarm.store import AgentRecord

    def joined(*parts: str) -> str:
        return ":".join(parts)

    def unknown(*_: object) -> str:
        return execution_stop.UNKNOWN

    agent = AgentRecord(
        "probe", "eng", "probe", state="starting", started_at=1, execution_id="probe", generation=1, hive="probe"
    )

    def freed(now: int, start: object = None, listed: tuple[str, ...] = ()) -> bool:
        bus: Any = MagicMock()
        bus.for_swarm.return_value.state.return_value.get.return_value = None
        store: Any = Mock(key=joined)
        store.agents.return_value = [agent]
        store.redis.hget.return_value = json.dumps([agent.execution_id, agent.generation])
        admission = Mock()
        with (
            patch.object(launch_check, "pending", return_value={}),
            patch.object(execution_stop, "started", return_value=start),
            patch.object(reports.Reports, "read", return_value={"names": list(listed)}),
        ):
            LaunchChecks(bus, store, admission, stop=unknown).check("probe", now)
        return admission.free.call_args_list == [call("probe", agent)]

    due = agent.started_at + HUNG_MS
    return freed(due) and not (freed(due - 1) or freed(due, start=object()) or freed(due, listed=(agent.name,)))


def unmarked_landing_judged() -> bool:
    """Whether the done gate finds the code file of a landing and the chart values beside a chart CI script, finds
    nothing in a landing of only text, tests and chart CI scripts, and judges an earlier commit that names only the
    task's issue but none of another task that names it."""
    from scripts.swarm import done_gate

    chart = "deploy/helm/agentihooks-swarm"
    script, values = f"{chart}/ci/kind-smoke.sh", f"{chart}/values.yaml"
    text, code = ["docs/probe.md", "tests/test_probe.py", script], ["docs/probe.md", "hooks/probe.py"]
    landed = {"1": text, "2": code, "3": [script, values], "landing": text, "earlier": code}
    task = {"id": "t-probe", "issue_url": "https://github.com/o/r/issues/7"}

    def seen(ref: str, message: str = "") -> str:
        def read(path: str) -> Any:
            resource = path.partition("?")[0]
            if resource.endswith("/commits"):
                return [{"sha": "earlier", "commit": {"message": message}}]
            files = [{"filename": name} for name in landed[resource.split("/")[4]]]
            return {"files": files} if "/commits/" in resource else files

        return done_gate.visible_change(task, "o/r", ref, read)

    other, own = seen("landing", "Probe; task t-other, refs #7"), seen("landing", "Probe, refs #7")
    return (seen("1"), seen("2"), seen("3"), other, own) == ("", "hooks/probe.py", values, "", "hooks/probe.py")


def quick_master_grace() -> bool:
    """Whether a quick master's handoff is held and its stop refused right after a typed message, and neither is once
    the operator's 300 seconds are over."""
    from contextlib import redirect_stderr, redirect_stdout
    from io import StringIO
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from scripts.handoff import check
    from scripts.quick import cli, grace, layout, member, paths, recovery, registry, tick
    from scripts.swarm import operator_grace

    document = "\n".join([check.TITLE, *(f"## {name}\n{check.NONE}" for name in check.HEADINGS), check.MARKER])

    def answers(age_ms: int, stale: bool) -> tuple[bool, int]:
        clock, said, herdr = Mock(return_value=1), StringIO(), Mock()
        herdr.bare.return_value = False
        with (
            TemporaryDirectory() as home,
            patch.object(grace, "_now_ms", clock),
            patch.object(recovery, "refusal", return_value=""),
            patch.object(tick, "LiveHerdr", return_value=herdr),
            redirect_stdout(said),
            redirect_stderr(StringIO()),
        ):
            folder = Path(home) / "probe"
            seat = registry.Seat(1, layout.MASTER, "probe", "claude", "probe")
            registry.save(folder, registry.Swarm("probe", home, (seat,)))
            paths.create(folder, [seat.seat])
            paths.handoff(folder, seat.seat).write_text(document)
            environ = {"HOME": home, "AGENTIHOOKS_HOME": home, member.DIR_ENV: str(folder), member.SEAT_ENV: seat.seat}
            grace.keep(folder, grace.ANSWERED)
            if stale:
                clock.return_value += 1
            grace.keep(folder, grace.TYPED)
            clock.return_value += age_ms
            grace.keep(folder, grace.WORKED)
            handed = cli.main(["handoff"], environ) == 0 and operator_grace.HELD[1] in said.getvalue()
            return handed, cli.main(["stop"], environ)

    return all(
        answers(age, stale) == expected
        for stale in (False, True)
        for age, expected in ((10_000, (True, 2)), (299_000, (True, 2)), (300_000, (False, 0)))
    )


def quick_room_after_read() -> bool:
    """Whether an idle quick swarm seat that read an older room line is told of the next line, and told once."""
    from tempfile import TemporaryDirectory

    from scripts.quick import paths, registry, room, tick

    seat = registry.Seat(1, "master", "probe", "claude", "probe")
    ready: dict[str, Any] = {"bare.return_value": False, "status.return_value": "idle", "typed.return_value": ""}
    herdr = Mock(**ready)
    with TemporaryDirectory() as scratch:
        folder = Path(scratch)
        paths.create(folder, [seat.seat])
        room.post(folder, "probe", seat.seat, "half the time", 1)
        first = tick.tell(folder, seat, herdr)
        room.unread(folder, seat.seat)
        room.post(folder, "probe", seat.seat, "the limit has passed", 2)
        return [first, tick.tell(folder, seat, herdr), tick.tell(folder, seat, herdr)] == ["room", "room", "idle"]


def quick_short_limit_and_place() -> bool:
    """Whether a limit first seen past its deadline is told once with its half time, and a quick swarm seat is told of
    and reads the first line of the room that follows a closed one."""
    from datetime import UTC, datetime, timedelta
    from tempfile import TemporaryDirectory

    from scripts.quick import paths, registry, room, tick
    from scripts.swarm import limits

    seat = registry.Seat(1, "master", "probe", "claude", "probe")
    ready: dict[str, Any] = {"bare.return_value": False, "status.return_value": "idle", "typed.return_value": ""}
    herdr, start = Mock(**ready), datetime.now(UTC)
    with TemporaryDirectory() as scratch:
        folder = Path(scratch)
        limits.hold(str(folder), "probe", start + timedelta(minutes=6), start)
        told = [limits.notices(str(folder), start + timedelta(minutes=minutes)) for minutes in (2, 7, 12)]
        paths.create(folder, [seat.seat])
        heard: list[tuple[str, int]] = []
        for _ in range(2):
            room.post(folder, "probe", seat.seat, "probe", 1)
            heard.append((tick.tell(folder, seat, herdr), len(room.unread(folder, seat.seat))))
            room.close(folder)
    once = [len(texts) for texts in told] == [0, 1, 0] and told[1][0].startswith(limits.HALF + limits.PASSED)
    return once and heard == [("room", 1)] * 2


def master_seat_words() -> bool:
    """Whether the last live run of the master's seat words passed for both kinds of swarm on the code loaded here."""
    from scripts.swarm import seat_words_smoke

    return seat_words_smoke.proven()


def _progress_email_collect() -> Any:
    """The collector of the loaded bundle's progress email, None when no loaded bundle has one."""
    import sys
    from importlib import util

    from hooks.context import profile_chain

    folder = "profiles/master/.claude/skills/swarm-progress-notification-email/scripts"
    roots = profile_chain.bundle_roots(cast(Any, profile_chain).read_state())
    script = next((path for _, root in roots if (path := root / folder / "collect.py").is_file()), None)
    spec = util.spec_from_file_location("progress_email_collect", script) if script else None
    if spec is None or spec.loader is None:
        return None
    collect = util.module_from_spec(spec)
    with patch.object(sys, "path", [*sys.path]), patch.dict(sys.modules):
        sys.modules.pop("_state", None)
        spec.loader.exec_module(collect)
    return collect


def progress_email_list_read_again() -> bool:
    """Whether the loaded bundle's progress email reads a swarm list that timed out once more, ends the round when the
    second read times out too, and reads a list that failed for another reason only once."""
    collect = _progress_email_collect()
    if collect is None:
        return False
    slow = "scripts.storage.errors.StoreSilent: nats did not answer: nats: timeout"
    late = subprocess.TimeoutExpired("agentihooks", 60)
    listed = subprocess.CompletedProcess([], 0, "swarm@1\tprobe\tpaused\n", "")

    def read(*answers: str | subprocess.TimeoutExpired) -> tuple[bool | None, int]:
        failed = [subprocess.CompletedProcess([], 1, "", one) if isinstance(one, str) else one for one in answers]
        run = Mock(side_effect=[*failed, listed])
        with patch.object(subprocess, "run", run), patch.object(time, "sleep"):
            try:
                paused = collect.swarm_paused("probe")
            except SystemExit:
                paused = None
        return paused, run.call_count

    again = read(slow) == read(late) == (True, 2)
    return again and read(slow, slow) == read(late, late) == (None, 2) and read("swarm: refused") == (None, 1)


def progress_email_letter_case() -> bool:
    """Whether the loaded bundle's progress email reports a landing whose commit link spells the owner in lower case
    while the git remote spells it in capitals, and none for a link to another repository."""
    collect = _progress_email_collect()
    if collect is None:
        return False
    sha, now = "c" * 40, "2026-12-07T09:00:00Z"
    landing = {"sha": sha, "at": now, "message": "Land it", "parents": 1}

    def reported(name: str) -> list[list[str]]:
        link = f"https://github.com/the-cloud-clockwork/{name}/commit/{sha}"
        work = collect.linked_work({"tasks": [{"id": "t-probe", "title": "Probe", "pr_url": link}]}, ["t-probe"])
        with (
            patch.object(collect, "merged_prs", return_value=[]),
            patch.object(collect, "branch_commits", return_value=[landing]),
        ):
            repos = ["The-Cloud-Clockwork/agentihooks"]
            details, _ = collect.doc_changes(repos, "dev", work, {}, collect.parse_iso(now))
        return [row["shas"] for row in details]

    return reported("agentihooks") == [[sha[:9]]] and reported("other") == []


def push_stop_late_push_mark() -> bool:
    """Whether a clean stop in two repositories passes once a line follows both pushes, however late the tick marked
    them, and is refused after a push with no line since, marked or not."""
    from pathlib import Path
    from subprocess import CompletedProcess

    from scripts.gates import Call, Who, progress, push_stop

    pushes = {"/probe/one": 1, "/probe/two": 2}
    found = [push_stop.Tree(Path(path), "probe", False, 0, 1) for path in pushes]
    who = Who(name="engineer@abcdef-0001", swarm="probe", lane="eng", task="probe")

    def git(path: Path, *args: str) -> CompletedProcess[str]:
        shown = f"origin/probe@{{{pushes[str(path)]}}}" if args[0] == "reflog" else "0"
        return CompletedProcess(args, 0, shown, "")

    marked = progress.Mark(9_000, push_stop.PUSHED)

    def allowed(line: int, mark: progress.Mark) -> bool:
        doc = {"tasks": [{"id": "probe"}], "_meta": {"events": [{"by": who.name, "at": line}]}}
        ledger = Mock(state=Mock(return_value=doc))
        with (
            patch.object(push_stop, "trees", return_value=found),
            patch.object(push_stop, "git", git),
            patch.object(progress.Progress, "read", return_value=mark),
            patch.multiple(
                push_stop.PushStop,
                frozen=Mock(return_value=False),
                paused=Mock(return_value=False),
                waiting=Mock(return_value=False),
                notify=Mock(),
                settle=Mock(),
            ),
        ):
            gate = push_stop.PushStop(connect=Mock, ledger=lambda: ledger)
            return gate.decide(Call(""), who, None).allowed

    return allowed(3_000, marked) and not any(allowed(2_500, mark) for mark in (marked, progress.Mark()))


def intent_own_text() -> bool:
    """Whether the intent check judges a task without a phase on its own text, and any other task on its phase."""
    from scripts.gates import intent

    task = {"id": "probe", "title": "Own title", "description": "Own text"}
    doc = {"overview": "", "phases": [{"id": "p", "title": "Phase title", "description": "Phase text"}]}

    def judged_on(phase: str) -> tuple[str, str]:
        state = cast(Any, intent).plan_state(doc, {**task, "phase": phase}, [])
        return state["phase"], state["phase_intent"]

    return judged_on("") == ("Own title", "Own text") and judged_on("p") == ("Phase title", "Phase text")


def live_agents_sampled() -> bool:
    """Whether a metrics pass writes the registry's agents per lane, harness and account, and one zero for none."""
    from scripts.swarm import metrics_swarm
    from scripts.swarm.host_budget import HostSample
    from scripts.swarm.store import AgentRecord

    def written(*agents: AgentRecord) -> list[tuple[str, str, str, int]]:
        measured, store, box = cast(Any, metrics_swarm), cast(Any, MagicMock()), cast(Any, MagicMock())
        logs = measured.LogBatch("", 0, [])
        store.redis.lrange.return_value = []
        store.redis.get.return_value = ""
        store.launches.return_value = []
        store.agents.return_value = [*agents]
        store.config.return_value.lanes = {}
        with (
            patch.object(metrics_swarm.host_budget, "read_host", return_value=HostSample(1.0, 1, 1, 1)),
            patch.object(metrics_swarm.transfers, "since", return_value=[]),
            patch.object(metrics_swarm.gate_log, "since", return_value=[]),
            patch.object(metrics_swarm.capacity, "read", return_value={}),
            patch.object(metrics_swarm, "_held_lanes", return_value={}),
            patch.object(metrics_swarm, "hive_wait", return_value=""),
            patch.object(metrics_swarm, "placement_counts", return_value={}),
            patch.object(metrics_swarm, "read_review_events", return_value=logs),
            patch.object(metrics_swarm, "read_classifier_calls", return_value=logs),
        ):
            measured.record_pass(box, "probe", 1, store, {"tasks": []}, [], {})
        return [
            (row["lane"], row["harness"], row["account"], row["live"])
            for table, rows in (sent.args for sent in box.append.call_args_list)
            if table.name == "agent_samples"
            for row in rows
        ]

    one = AgentRecord("one", "eng", "", harness="claude", account="a")
    two = AgentRecord("two", "ci", "", harness="codex", account="b")
    counted = [("eng", "claude", "a", 2), ("ci", "codex", "b", 1)]
    return written(one, two, one) == counted and written() == [("", "", "", 0)]


def promotion_red_quoting_outage() -> bool:
    """Whether a red shard whose annotations quote an outage files its two failed tests, and a lost one the outage."""
    from scripts.swarm import github_reads, promotion_watch

    watch = cast(Any, promotion_watch)

    shard, role = "unit (3.12, 9)", "tests/test_package_role_skills.py::test_every_role_skill_command_parses"
    quoted = "The runner has lost communication with the server.\\nAssertionError: wrong] "
    lines = (
        f"##[error]{quoted}",
        "tests/swarm/test_queue_exit.py::test_quoted[FAILED tests/test_rule.py::test_rule-failure] ",
        f"FAILED {role}[engineer] - SystemExit: 2",
        f"FAILED {role}[cicd] - SystemExit: 2",
    )
    log = "\n".join(f"2026-12-23T15:10:26.5405981Z {line}" for line in lines)
    steps = [{"name": watch.TEST_STEP, "conclusion": "failure"}]
    job: dict[str, Any] = {"id": 9, "name": shard, "check_run_url": "check-runs/9", "steps": steps}

    def rest(caller: str, args: list[str], *_: Any, **options: Any) -> SimpleNamespace:
        annotation = json.dumps({"annotation_level": "failure", "message": quoted})
        return SimpleNamespace(stdout=log if args[1].endswith("/logs") else annotation)

    with patch.object(github_reads, "rest", side_effect=rest):
        causes = [(shard, watch.cause("/repo", job))]
        tests = watch.failing_tests("/repo", job, Mock())

    def reported(read: set[str] | None) -> list[str]:
        logs = {shard: read}
        return [name for name, _ in watch.test_causes(watch.outages(causes, {shard: job}, logs), {shard: job}, logs)]

    return reported(tests) == [f"unit test {role}[cicd]", f"unit test {role}[engineer]"] and reported(None) == [
        watch.OUTAGE
    ]


def promotion_unread_unit_log() -> bool:
    """Whether three passes with an unreadable unit log file one fixer by job name and raise one alert, and two none."""
    from scripts.swarm import github_reads
    from scripts.swarm import promotion_watch as watch

    shard = "unit (3.12, 2)"
    values: dict[str, Any] = {}
    counts: dict[str, int] = {}
    seen: list[tuple[int, int]] = []
    steps = [{"name": watch.TEST_STEP, "conclusion": "failure"}]
    job: dict[str, Any] = {"id": 7, "name": shard, "conclusion": "failure", "steps": steps}
    last = {"id": 900, "conclusion": "failure", "head_sha": "c0ffee", "html_url": "https://example.com/900"}

    def count(name: str, field: str, by: int) -> int:
        counts[field] = counts.get(field, 0) + by
        return counts[field]

    def counted(name: str, field: str) -> int | None:
        return counts.get(field)

    redis = cast(Any, MagicMock())
    redis.get.side_effect, redis.set.side_effect = values.get, values.__setitem__
    redis.hget.side_effect, redis.hincrby.side_effect = counted, count
    redis.hgetall.return_value = {}
    config, store, ledger = MagicMock(repo="/repo"), MagicMock(redis=redis), cast(Any, MagicMock())
    with (
        patch.object(github_reads, "rest", side_effect=subprocess.CalledProcessError(1, "gh", stderr="HTTP 404")),
        patch.object(watch.dev_red, "latest", return_value=last),
        patch.object(watch, "jobs", return_value=[job]),
        patch.object(watch, "repaired", return_value=set()),
        patch.object(watch, "_lane", return_value="ci"),
        patch.object(watch, "_tell_master", return_value=[]),
        patch.object(watch.release_wait, "repository", return_value=""),
        patch("sys.stderr"),
    ):
        for n in range(1, 5):
            cast(Any, watch)._refresh("probe", config, store, ledger, {}, n * watch.REFRESH_MS)
            seen.append((ledger.add_task.call_count, ledger.raise_alert.call_count))
    if seen != [(0, 0), (0, 0), (1, 1), (1, 1)]:
        return False
    alert = ledger.raise_alert.call_args.args[2]
    return ledger.add_task.call_args.args[1]["title"] == watch.title(shard) and "run 900 " in alert and shard in alert


def dev_push_red_told() -> bool:
    """Whether the live lander of a file hears of the type error a Dev push round added to it, and no one else does."""
    from scripts.swarm import dev_push_watch

    watch = cast(Any, dev_push_watch)
    log = "2026-12-24T12:00:00Z ##[error]scripts/one.py has 1 type errors, more than the 0 the base allows"
    mail = MagicMock(seats={"ci@1": "ci-1@probe", "ci@2": "ci-2@probe"}, master="master@probe")
    doc = {"tasks": [{"id": "t-one", "claimed_by": "ci@1"}, {"id": "t-two", "claimed_by": "ci@2"}]}
    with patch.object(watch, "_read", return_value=[{"sha": "a"}]):
        errors: dict[str, list[str]] = {error: [] for error in watch.errors_of("type-gate-tree", log)}
        suspects = watch._pointed("/repo", "head", errors, {"a": {"t-one"}, "b": {"t-two"}}, Mock())
    watch._tell(mail, doc, {"id": 900, "html_url": "https://example.com/900"}, suspects)
    told = [call.args[1:] for call in mail.send.call_args_list]
    return len(told) == 1 and told[0][0] == "ci-1@probe" and "type errors in scripts/one.py" in told[0][1]


def scheduled_run_failure_told() -> bool:
    """Whether the master hears of a failed antoncore run its schedule dispatched, and of no run a person started."""
    from scripts.swarm import dev_push_watch

    watch = cast(Any, dev_push_watch)
    mail = MagicMock(master="master@probe")
    mail.send.return_value = ["told"]
    failed = {"name": "Audit", "event": "workflow_dispatch", "conclusion": "failure", "html_url": "https://example.com"}
    rows = [{**failed, "id": 1, "actor": "github-actions[bot]"}, {**failed, "id": 2, "actor": "someone"}]
    store = MagicMock()
    store.redis.get.return_value = None
    with (
        patch.object(watch, "_read", side_effect=[[], rows, []]),
        patch.object(watch, "Mail", return_value=mail),
        patch.object(watch.release_wait, "repository", return_value=watch.REPO),
    ):
        watch._scheduled("probe", MagicMock(), store, watch.SCHEDULED_REFRESH_MS, Mock())
    return [call.args[:2] for call in mail.send.call_args_list] == [("scheduled-run-1", "master@probe")]


def batch_read_current() -> bool:
    """Whether a batch read waits for a server behind the leader and believes no former one; few keys come from it."""
    import asyncio

    from scripts.events import nats_batch

    def sent(seq: int, data: bytes) -> Any:
        place = SimpleNamespace(sequence=SimpleNamespace(stream=seq, consumer=seq))
        return SimpleNamespace(subject="probe.key", data=data, headers={}, metadata=place)

    led: list[Any] = [(2, "leader"), (1, "old", {"name": "new", "active": 5e9}), (1, "new", {"name": "new"})]

    async def request(subject: str, payload: bytes, timeout: float) -> Any:
        behind = {"name": "reader", "num_pending": 1, "delivered": {"consumer_seq": 0}, "cluster": {"leader": "behind"}}
        last, name, *others = led.pop() if len(led) > 1 else led[0]
        leader = {"state": {"last_seq": last}, "cluster": {"leader": name, "replicas": others}}
        return SimpleNamespace(data=json.dumps(leader if ".STREAM.INFO." in subject else behind))

    async def subscribe(inbox: str) -> Any:
        return AsyncMock(subject=inbox, next_msg=AsyncMock(side_effect=[sent(1, b"old"), sent(2, b"new")]))

    async def read() -> tuple[bytes, Any]:
        nc = Mock(max_payload=1_000_000, new_inbox=lambda: "inbox", subscribe=subscribe, request=request)
        nc.publish, nc._user_jwt_cb, held = AsyncMock(), None, SimpleNamespace(data=b"held", headers={}, seq=2)
        js = cast(Any, SimpleNamespace(_nc=nc, _prefix="$JS.API", get_msg=AsyncMock(return_value=held)))
        found = await nats_batch.last_per_subject(js, "probe", ["probe.key"])
        few = await nats_batch.read_entries(js, "probe", ["key"], "probe.{}".format, AsyncMock(), lambda last: last.seq)
        return found["probe.key"].data, few[0] and few[0].value

    return asyncio.run(read()) == (b"new", b"held")


def plan_own_document() -> bool:
    """Whether tasks of one phase share a slice on the same lines only when their links name one plan."""
    from scripts.swarm_ledger import plan_read

    links = {"first": "probe:a", "second": "probe:a.md", "other": "probe:b"}
    tasks = [{"id": tid, "phase": "p", "plan_lines": "2-3", "plan_url": link} for tid, link in links.items()]
    plans = [{"id": name, "url": f"probe:{name}", "artifact": f"probe:{name}.md"} for name in ("a", "b")]
    doc: dict[str, Any] = {"plans": plans, "tasks": tasks}
    shared = [plan_read.sharers(doc, task) for task in tasks]
    return shared == [["second"], ["first"], []]


def plan_own_slice_record() -> bool:
    """Whether a task gets the slice record of its phase's plan by a link of that plan and not by its own plan's."""
    from scripts.swarm_ledger import ledger_plans

    doc: dict[str, Any] = {
        "plans": [{"id": name, "url": f"probe:{name}"} for name in ("phase", "own")],
        "phases": [{"id": "p", "plan": "plans/phase"}],
        "slices": [{"id": "phase.first"}],
    }
    links = ("", "probe:phase", "probe:own")
    tasks = [ledger_plans.with_slice(doc, {"phase": "p", "plan_slice": "first", "plan_url": link}) for link in links]
    return [task.get("slice") for task in tasks] == ["slices/phase.first", "slices/phase.first", None]


def documentation_own_evidence() -> bool:
    """Whether a documentation task takes the commits its own source closed with, else that source's pull request."""
    from hooks.context import documentation_evidence

    commit, pull = f"https://github.com/probe/probe/commit/{'a' * 40}", "https://github.com/probe/probe/pull/1"
    sources: list[dict[str, Any]] = [
        {"kind": "code", "pr_url": pull, "proof": {"evidence": commit}},
        {"kind": "troubleshoot", "pr_url": commit},
        {"kind": "code", "pr_url": pull},
        {"kind": "code"},
    ]
    with (
        patch.object(documentation_evidence, "commit_diff", return_value="diff --git a/commit.py b/commit.py\n"),
        patch.object(documentation_evidence, "pull_request_diff", return_value="diff --git a/pull.py b/pull.py\n"),
    ):
        files = [documentation_evidence.delivered_changes(source)[0] for source in sources]
    return files == [["commit.py"], ["commit.py"], ["pull.py"], []]


def prepush_line_limit() -> bool:
    """Whether the prepush check passes the swarm command file one line below its limit and refuses it at the limit."""
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from scripts.ci_prepush import gate_lint

    name = "scripts/swarm/cli.py"
    limit = gate_lint.LINE_LIMITS[name]
    refusals: list[int] = []
    with TemporaryDirectory() as folder:
        pushed = Path(folder) / name
        pushed.parent.mkdir(parents=True)
        for lines in (limit - 1, limit):
            pushed.write_text("pass\n" * lines)
            refusals.append(len(gate_lint.CHECKS["line limits"](Path(folder), Path(folder), {name})))
    return refusals == [0, 1]


def _probe_git() -> list[str]:
    """The git options of a throwaway repository: its own author, no signing and no hooks."""
    plain = ("user.name=probe", "user.email=probe@example.invalid", "commit.gpgsign=false", "core.hooksPath=/dev/null")
    return [part for setting in plain for part in ("-c", setting)]


def prepush_untested_module() -> bool:
    """Whether the prepush check refuses an added module no test reaches, by name, and passes one a test imports."""
    from contextlib import chdir, redirect_stdout
    from io import StringIO
    from tempfile import TemporaryDirectory

    from scripts import ci_prepush
    from scripts.ci_prepush import untested
    from scripts.swarm import hold_expiry

    lost, reached, module = "scripts/lost.py", "scripts/reached.py", "def load() -> int:\n    return 1\n"
    added = {lost: module, reached: module, "tests/test_other.py": "from scripts.reached import load\n"}
    options = _probe_git()
    said = StringIO()
    with TemporaryDirectory() as folder:
        root = Path(folder) / "repo"
        root.mkdir()

        def git(*words: str) -> None:
            subprocess.run(["git", *options, "-C", str(root), *words], check=True, capture_output=True, timeout=30)

        def commit(files: dict[str, str]) -> None:
            for name, text in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text)
            git("add", ".")
            git("commit", "-q", "-m", "probe")

        git("init", "-q", "-b", "base")
        commit({"scripts/ci_prepush/untested.py": ""})
        git("switch", "-q", "-c", "new")
        commit(added)
        with patch.object(ci_prepush, "_redis"), patch.object(hold_expiry, "live", return_value=True):
            command = dict(ci_prepush.plan(root, "base", Path(folder) / "grade")).get("untested modules")
        if command is None:
            return False
        with chdir(root), redirect_stdout(said):
            refused = untested.main(command[3:])
    found = said.getvalue()
    return refused == 1 and f"::error::{lost}: " in found and f"::error::{reached}: " not in found


def prepush_map_entries() -> bool:
    """Whether the prepush check of a clone that names no release refuses an added operator entry without the operator's
    words, by name, and passes a sound entry, and that of a clone that names one compares the map with it."""
    import sys
    from contextlib import redirect_stdout
    from io import StringIO
    from tempfile import TemporaryDirectory

    from scripts import ci_prepush, feature_map
    from scripts.feature_checks import prepush_released_map

    def verdict(origin: str) -> str:
        node = "tests/test_probe.py::test_probe"
        entry = {"id": "probe", "origin": origin, "behaviour": "It works.", "seam": "probe", "tests": [node]}
        marked = '@pytest.mark.feature("probe")\ndef test_probe():\n    assert True\n'
        held = {"scripts/feature_map.py": "", "feature-map.json": '{"features": []}'}
        pushed = {"feature-map.json": json.dumps({"features": [entry]}), "tests/test_probe.py": marked}
        with TemporaryDirectory() as folder:
            root = Path(folder) / "repo"
            for branch, files in (("base", held), ("new", pushed)):
                for name, text in files.items():
                    (root / name).parent.mkdir(parents=True, exist_ok=True)
                    (root / name).write_text(text)
                for words in ("init -q", f"checkout -q -b {branch}", "add .", "commit -qm probe"):
                    command = ["git", *_probe_git(), "-C", str(root), *words.split()]
                    subprocess.run(command, check=True, capture_output=True, timeout=30)
            step = dict(ci_prepush.plan(root, "base", Path(folder))).get("changed feature entries")
            if step is None:
                return "no step"
            with patch.object(sys, "argv", step[2:]), redirect_stdout(StringIO()):
                try:
                    feature_map.main()
                except ValueError as refusal:
                    return str(refusal)
        return ""

    entries = verdict("inventory") == "" and verdict("operator") == "probe: requires operator_words"
    return entries and prepush_released_map.compares()


def prepush_type_proof() -> bool:
    """Whether the prepush check lets a Python push go with one warning that names the command when GitHub holds no type
    proof of its tree, and with none when it holds a green one."""
    from contextlib import redirect_stdout
    from io import StringIO
    from tempfile import TemporaryDirectory

    from scripts import ci_prepush
    from scripts.gates import log
    from scripts.swarm import merge_queue

    options = _probe_git()
    told: list[list[str]] = []
    with TemporaryDirectory() as folder:
        root = Path(folder)

        def git(*words: str) -> str:
            command = ["git", *options, "-C", str(root), *words]
            return subprocess.run(command, check=True, capture_output=True, text=True, timeout=30).stdout.strip()

        git("init", "-q", "-b", "base")
        git("commit", "-q", "--allow-empty", "-m", "base")
        git("remote", "add", "origin", "https://github.com/probe/probe.git")
        git("switch", "-q", "-c", "new")
        (root / "probe.py").write_text("P = 1\n")
        git("add", ".")
        git("commit", "-q", "-m", "probe")
        jobs = {"nodes": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]}
        suite = {"branch": None, "commit": {"tree": {"oid": git("rev-parse", "HEAD^{tree}")}}, "checkRuns": jobs}
        answers: list[list[dict[str, Any]]] = [[], [{"url": "https://example.com/1", "checkSuite": suite}]]
        for runs in answers:
            said = StringIO()
            with (
                patch.object(ci_prepush, "plan", return_value=[]),
                patch.object(merge_queue, "graphql", return_value={"resource": {"runs": {"nodes": runs}}}),
                patch.object(log, "append"),
                redirect_stdout(said),
            ):
                if cast(Any, ci_prepush).run(root, "base"):
                    return False
            told.append([line for line in said.getvalue().splitlines() if line.startswith(ci_prepush.WARNED)])
    without, green = told
    return len(without) == 1 and "gh workflow run proofs.yml --ref new -f proof=type-gate" in without[0] and not green


def mutation_kept_results() -> bool:
    """Whether a file whose kept result an earlier gate stored is repeated by one shard and mutated by none, a file
    without one is mutated, and a file left over is named as not mutated by every shard."""
    from contextlib import redirect_stdout
    from io import StringIO
    from tempfile import TemporaryDirectory

    from scripts.ci_mutation import kept

    changes: dict[str, set[int]] = {name: {1} for name in ("held.py", "open.py", "over.py")}
    row: dict[str, Any] = {"name": "held.x_f__mutmut_1", "status": "killed", "lines": [], "fingerprint": ""}
    with TemporaryDirectory() as folder, redirect_stdout(StringIO()):
        root = Path(folder)
        kept.write_plan(root, dict.fromkeys(changes, "key"), {"held.py": [row]}, ["open.py"])
        shares = [kept.take(root, changes, shard, None) for shard in (0, 1)]
    return [share.rows for share in shares] == [{"held.py": [row]}, {"held.py": []}] and all(
        list(share.todo) == ["open.py"] and share.reasons == {"over.py": kept.LEFT} and share.changes == changes
        for share in shares
    )


def ops_commit_close(kind: str = "ops") -> bool:
    """Whether an operations task, or one of another ``kind``, closes on the commit it records only once dev holds it,
    and a commit given beside a recorded pull request still waits for that pull request."""
    from scripts.swarm import done_gate

    pull = "https://github.com/o/r/pull/9"
    commit = f"https://github.com/o/r/commit/{'a' * 40}"
    proof = {"command": "probe", "output": "ok"}

    def refused(recorded: str, given: str, message: str) -> str:
        task = {"id": "probe", "kind": kind, "pr_url": recorded, "proof": proof}
        url, judged = done_gate.landing(task, task, None, given)
        return done_gate.refuse(task, task, url, judged, lambda _: SimpleNamespace(state="OPEN"), lambda _: message)

    closes = not refused(commit, "", "task probe") and not refused("", commit, "task probe")
    return closes and "is not on dev" in refused(commit, "", "") and "not merged" in refused(pull, commit, "task probe")


def tune_commit_close() -> bool:
    """Whether a tune task closes on its commit as an operations task does."""
    return ops_commit_close("tune")


def troubleshoot_commit_close() -> bool:
    """Whether a troubleshoot fix closes on the commit it landed by, given as the commit or as its fix, only once dev
    holds it, and keeps the evidence of its cause."""
    from scripts.swarm import done_gate

    commit = f"https://github.com/o/r/commit/{'a' * 40}"
    proof = {"root_cause": "probe", "evidence": "a log line", "fix": commit}
    task = {"id": "probe", "kind": "troubleshoot", "change": "fix", "proof": proof}

    def refused(given: str, message: str) -> str:
        url, judged = done_gate.landing(task, task, None, given)
        return done_gate.refuse(task, task, url, judged, lambda _: None, lambda _: message)

    found = [done_gate.landing(task, task, None, given) for given in ("", commit)]
    closes = found == [("", commit)] * 2 and not refused(commit, "task probe")
    return closes and "is not on dev" in refused(commit, "") and done_gate.evidenced(task, {}, commit) == proof


def commit_close_outcome() -> bool:
    """Whether the swarm health and the Doctor count a code task closed by its commit as an outcome, and one closed
    with neither link as none."""
    from scripts.doctor import rates
    from scripts.swarm import done_gate
    from scripts.swarm.health import findings

    closed = {"kind": "task done", "target": "tasks/probe", "by": "engineer@a1b2c3-0001", "at": 1}
    doctor = cast(Any, rates)

    def counts(proof: dict[str, str]) -> list[int]:
        task: dict[str, Any] = {"id": "probe", "kind": "code", "state": "done", "pr_url": "", "proof": proof}
        records = doctor.Records([closed], {"probe": task}, {}, {}, [], [], [], {})
        return [int(findings.has_outcome(task)), doctor.ceremony(records, doctor.Window(0, 2))["outcomes"]]

    landing = done_gate.evidenced({"kind": "code"}, {}, f"https://github.com/o/r/commit/{'a' * 40}")
    return counts(landing) == [1, 1] and counts({}) == [0, 0]


def done_recheck_dev_commit() -> bool:
    """Whether the done recheck leaves a task with its own commit on dev alone beside an old closed pull request, and
    reopens one with no commit proof or a commit dev lacks."""
    from scripts.swarm import done_gate, ledger_events

    gate = cast(Any, done_gate)
    read = MagicMock(return_value=SimpleNamespace(state="CLOSED"))
    closed = {"kind": "task done", "target": "tasks/probe", "by": "engineer@a1b2c3-0001", "at": 1}
    landing = {"evidence": f"https://github.com/o/r/commit/{'a' * 40}"}

    def reopened(proof: dict[str, str], message: str) -> bool:
        pull = "https://github.com/o/r/pull/9"
        task = {"id": "probe", "kind": "code", "state": "done", "pr_url": pull, "proof": proof}
        store = cast(Any, MagicMock())
        store.redis.exists.return_value = 0
        doc: dict[str, Any] = {"tasks": [task], "_meta": {"events": [closed]}}
        with patch.object(ledger_events, "landed", return_value=message):
            return bool(gate.recheck_pass(store, "probe", doc, MagicMock(), 1, read))

    stays = not reopened(landing, "task probe")
    return stays and reopened({}, "task probe") and reopened(landing, "")


def host_copy_in_pieces() -> bool:
    """Whether the saved copy of a ledger reads back equal and its save never holds half of its text in memory."""
    import tracemalloc
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from scripts.swarm_ledger.repository import host_entries

    entries = cast(Any, host_entries)
    state = {"tasks": [{"id": f"t{index}", "text": f"probe {index} " * 1000} for index in range(100)]}
    with TemporaryDirectory() as home:
        file = Path(home) / "probe"
        file.write_text(f"1\n{json.dumps(state)}")
        size, stored, copies = file.stat().st_size, entries.read(file, 1), entries.Copies(Path(home), "probe")
        if stored is None:
            return False
        tracemalloc.start()
        try:
            copies.keep("probe", stored[1], True)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        saved = copies.adopt("probe", 1)
    return saved is not None and saved.state == state and peak < size // 2


def scope_ruling_verdict() -> bool:
    """Whether a scope ruling of a master or slave has a plan's scope finding judged again, while an engineer's own
    comment, missing work and a weakened gate leave the plan refused."""
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from hooks.classifier.result import Answer, DecisionResult
    from scripts.gates import intent

    real, clear = intent.judged, {"aligned": 0.9, "covers": 0.9, "weakens": 0.1}
    traced = {"plan_hash": "probe", "pieces": [{"what": "probe", "areas": ["a"], "why": "probe", "kept": True}]}

    def ruled(by: str, **found: float) -> str:
        task: dict[str, Any] = {"id": "probe", "title": "Probe", "description": "Probe", "comments": []}
        doc = {"overview": "", "phases": [], "tasks": [task]}

        def decide(state: dict[str, Any], questions: dict[str, Any], purpose: str) -> DecisionResult:
            answers = clear if state.get("scope_rulings") else {**clear, "aligned": 0.1, **found}
            return DecisionResult({name: Answer("noul", noul=answers[name]) for name in questions}, "probe")

        def judged(state: dict[str, Any]) -> dict[str, Any]:
            return real(state, decide=decide)

        def verdict(home: str) -> str:
            checked = intent.plan_check("probe", doc, "probe", traced, "observe", 1, home=Path(home))
            return checked["verdict"] if checked else ""

        with (
            TemporaryDirectory() as home,
            patch.object(intent, "judged", judged),
        ):
            before = verdict(home)
            task["comments"].append({"id": "c-1", "by": by, "at": 2, "text": "In scope: probe"})
            return f"{before} {verdict(home)}"

    master = "master@a1b2c3-0001"
    cleared = [ruled(master), ruled("slave@a1b2c3-0002")]
    refused = [ruled("engineer@a1b2c3-0003"), ruled(master, covers=0.1), ruled(master, weakens=0.9)]
    return cleared == ["fail pass"] * 2 and refused == ["fail fail"] * 3


def expert_room_hold() -> bool:
    """Whether a hive with measured room for one agent, far below its cap, keeps that room from ordinary agents while
    an expert waits, until the hold runs out and again once the hive was open as long as it may be, and keeps none
    with room for one more or with no expert waiting."""
    from scripts.hive import registry
    from scripts.hub.admission import Admission
    from scripts.swarm import expert_lineage

    held: dict[str, tuple[int, int]] = {}
    now = [1]

    def get(key: str) -> int | None:
        value, ends = held.get(key, (0, 0))
        return value if now[0] < ends else None

    def keep(key: str, value: int, nx: bool, px: int) -> None:
        if get(key) is None:
            held[key] = (value, value + px)

    def key(slug: str, *parts: str) -> str:
        return ":".join((slug, *parts))

    redis = SimpleNamespace(set=keep, get=get, hget=Mock(return_value=None))
    agents = SimpleNamespace(agents=Mock(return_value=[]))
    store = SimpleNamespace(redis=redis, key=key, slugs=lambda: ["probe"], execution_registry=agents)
    unread = cast(Any, SimpleNamespace())
    admission = cast(Any, Admission(cast(Any, store), unread, unread, lambda: now[0]))

    def refusal(room: int, lineages: list[Any]) -> str:
        with (
            patch.object(registry, "show", return_value={"max_agents": 48, "excluded": []}),
            patch.object(expert_lineage, "running", return_value=lineages),
            patch.object(Admission, "_expert_room", return_value=room),
        ):
            return admission._full("probe", 0)

    waiting = [SimpleNamespace(id="expert-1")]
    kept = "room for 1 more on the hive with 1 kept" in refusal(1, waiting)
    spare = refusal(2, waiting) or refusal(1, [])
    now[0] += expert_lineage.HOLD_MS
    ended = not refusal(1, waiting)
    now[0] += expert_lineage.OPEN_MS
    return kept and not spare and ended and bool(refusal(1, waiting))


def inbox_every_hive() -> bool:
    """Whether the swarm reads and closes a message that only the inbox of another hive holds."""
    from scripts.hive import scope
    from scripts.inbox.store import Gone, InboxStore, Item
    from scripts.swarm import affinity, dispatch_seat, doc_report, master_move, master_wake

    dispatcher, reports, waker = cast(Any, dispatch_seat), cast(Any, doc_report), cast(Any, master_wake)
    held, closed = Item("held", "operator", "master@probe", "probe", "read", 1, 1), list[str]()

    def get(world: InboxStore, item_id: str) -> Item:
        if world.world != "away":
            raise Gone(item_id)
        return held

    def listed(world: InboxStore, address: str) -> list[Item]:
        return [held] if world.world == "away" else []

    def settle(world: InboxStore, item_id: str, closer: str, kind: str, detail: str = "") -> None:
        if world.world == "away":
            closed.append(detail)

    def key(slug: str, name: str) -> str:
        return f"{slug}:{name}"

    redis = MagicMock()
    redis.get.return_value = json.dumps({"item": "held"})
    store = cast(Any, SimpleNamespace(redis=redis, key=key, agents=Mock(return_value=[])))
    record: dict[str, Any] = {"item": "held", "to": "probe", "pr": "probe", "sent_at": reports.utc(0), "priority": "1"}
    task: dict[str, Any] = {"id": "probe", "state": "done", "pr_url": "probe", "doc_items": [], "watchdog": record}
    with (
        patch.object(scope, "member", return_value=""),
        patch.object(scope, "members", return_value=["away"]),
        patch.multiple(InboxStore, get=get, open_items=listed, open_mail=listed, settle=settle, send=Mock()),
    ):
        inbox = InboxStore(redis)
        affinity.handed_off(store, "probe")
        master_move.placed(store, "probe")
        found = [row["item"] for row in dispatcher.inbox_work(store, "probe")]
        resent = reports.report_pass(inbox, Mock(), "probe", [task], 1)
        woken = waker._backstop(inbox, "probe", "master@probe", False, 1)
    return len(closed) == 2 and found == ["held"] and resent == [] and bool(woken)


def landing_tries_again() -> bool:
    """Whether a landing whose push meets a moved dev rebases, checks again and pushes that head, and gives up after a
    bounded number of refusals."""
    from pathlib import Path

    from scripts.swarm import landing
    from scripts.swarm.store import SwarmError

    seen: list[str] = []
    rebased: list[Path] = []

    def git(root: Path, *args: str) -> str:
        return {"status": "", "rev-parse": f"head-{len(rebased)}"}.get(args[0], "https://example.com/r")

    def check(root: Path, python: str, head: str) -> None:
        seen.append(f"check {head}")

    def landed(refusals: int) -> str:
        def push(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
            seen.append(" ".join(argv[1:]))
            refused = sum(row.startswith("push") for row in seen) <= refusals
            return subprocess.CompletedProcess(argv, int(refused), "", "fetch first")

        seen.clear()
        rebased.clear()
        with patch.object(landing.git_https, "run", push):
            try:
                return landing.onto_dev(Path("/probe"), "python", "probe", guard=Mock())["head"]
            except SwarmError:
                return ""

    with (
        patch.object(landing.publish, "git", git),
        patch.object(landing.swarm_heartbeat, "outcome"),
        patch.object(landing, "_fetch", return_value=0.0),
        patch.object(landing, "_rebase", rebased.append),
        patch.object(landing, "_ancestor", return_value=False),
        patch.object(landing, "_check", check),
        patch("sys.stderr"),
    ):
        again = landed(1) == "head-2" and seen == [
            "check head-1",
            "push origin head-1:dev",
            "check head-2",
            "push origin head-2:dev",
        ]
        return again and landed(99) == "" and len(seen) == 2 * landing.ATTEMPTS


def expert_landing_and_note() -> bool:
    """Whether an expert with no task lands while it holds its seat and not once it lost it before the push, and a
    publish asks for a changelog note only while dev holds none named after the branch."""
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from scripts import ci_prepush
    from scripts.swarm import landing, publish
    from scripts.swarm.store import AgentRecord, SwarmError

    def onto_dev(root: Path, python: str, slug: str, guard: Any) -> dict[str, Any]:
        guard(root, slug)
        return {"head": "probe"}

    def landed(*seat: Any) -> bool:
        ledger: Any = None
        try:
            landing.land("probe", AgentRecord("expert@probe", "expert", "probe"), "", ledger, Mock(side_effect=seat))
        except SwarmError:
            return False
        return True

    def required(root: Path, branch: str) -> bool:
        return "--require-fragment" in publish.native_gate("python", root, branch)

    with TemporaryDirectory() as folder:
        root = Path(folder)
        for name, text in (
            ("scripts/__init__.py", ""),
            ("scripts/ci_prepush/__init__.py", "--require-fragment"),
            ("changelog.d/noted.md", "### Fixed\n"),
        ):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        for command in (
            ["init", "-q"],
            ["add", "."],
            ["-c", "user.name=probe", "-c", "user.email=probe@example.com", "commit", "-qm", "probe", "--no-verify"],
            ["update-ref", f"refs/remotes/{ci_prepush.BASE}", "HEAD"],
        ):
            subprocess.run(["git", "-C", folder, *command], check=True, capture_output=True)
        asked = not required(root, "noted") and required(root, "unnoted")
    with (
        patch.object(landing.publish, "publishing_root", return_value=(Path("/probe"), Path("/probe"), {})),
        patch.object(landing.publish, "gate_python", return_value="python"),
        patch.object(landing, "onto_dev", onto_dev),
        patch.object(landing, "judge"),
    ):
        return asked and landed(None, None) and not landed(None, SwarmError("lost"))


def blocked_task_reopens() -> bool:
    """Whether a task blocked behind a named open task reopens once that task is done, and any other block stays."""
    from scripts.swarm import hash_pages, prerequisite_wait
    from scripts.swarm.store import AgentRecord

    agent = AgentRecord("one", "eng", "probe")

    def reopens(note: str, state: str) -> bool:
        kept: dict[str, str] = {}

        def keep(_: str, task_id: str, record: str) -> None:
            kept[task_id] = record

        store, ledger = MagicMock(), MagicMock()
        store.redis.hget.return_value = None
        store.redis.hset.side_effect = keep
        ledger.task.return_value = {"id": "first", "title": "The parser", "state": "open"}
        ledger.update_task.return_value = {"state": "open"}
        task: dict[str, Any] = {"state": "blocked", "claimed_by": agent.name, "depends_on": ["first"]}
        prerequisite_wait.hold(store, "probe", agent, note, prerequisite_wait.named("probe", note, ledger, task))
        rows: dict[str, dict[str, Any]] = {"probe": task, "first": {"state": state}}
        with patch.object(hash_pages, "fields", return_value=kept):
            return bool(prerequisite_wait.reopen_pass("probe", store, ledger, rows))

    named = reopens("Needs first", "done") and reopens("Needs the parser", "done")
    return named and not reopens("Needs first", "open") and not reopens("Needs a login", "done")


def graphql_protection_refused() -> bool:
    """Whether the master is refused a ruleset or branch protection change sent through GraphQL inline, from a query
    file and through a pipe, the same change sent with curl, plain or with JSON escapes, and the deletion of a
    repository, while reads and a comment that only mentions a change pass."""
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from hooks.context import master_coding

    change = "mutation { updateRepositoryRuleset(input: {}) { clientMutationId } }"
    escaped = r'{"query": "mutation { update\u0052epositoryRuleset(input: {}) { clientMutationId } }"}'
    api = "https://api.github.com"
    refused = (
        f"gh api graphql -f query='{change}'",
        "gh api graphql -F query=@change.graphql",
        "cat change.graphql | gh api graphql -F query=@-",
        f"curl {api}/graphql -d '{change}'",
        f"curl {api}/graphql -d '{escaped}'",
        f"curl -X PUT {api}/repos/o/r/rulesets/1",
        f"curl -X DELETE {api}/repos/o/r",
        "gh api -X DELETE repos/o/r",
    )
    reads = (
        "gh api graphql -f query='{ repository { branchProtectionRules { nodes { id } } } }'",
        "gh api graphql -f query='mutation { addComment(input: {body: \"no updateRepositoryRuleset\"}) { id } }'",
        f"curl {api}/repos/o/r/rulesets/1",
    )
    with TemporaryDirectory() as folder, patch.object(master_coding, "is_master", return_value=True):
        (Path(folder) / "change.graphql").write_text(change)
        payloads = [{"cwd": folder, "tool_input": {"command": command}} for command in (*refused, *reads)]
        answers = [master_coding.protection_refusal(payload) for payload in payloads]
    return answers == [master_coding.PROTECTION_REFUSAL] * len(refused) + [""] * len(reads)


def hand_started_master_record() -> bool:
    """Whether the hive of a live front door master completes the bare record a hand start left, so a slave pairs with
    it, and leaves alone a master whose hooks never beat or whose launch still runs."""
    from scripts import terminate_agent
    from scripts.swarm import idle, live_binding, master_start, take_master
    from scripts.swarm.store import MASTER, AgentRecord
    from scripts.swarm_v2 import slave_seats

    facts = {"harness": "claude", "model": "probe", "effort": "high"}
    bare = AgentRecord("probe", MASTER, MASTER, state="starting", started_at=1, seat="master@probe")
    process = Mock(pid=1, start_time=1)
    session = terminate_agent.Session("talk", "claude", bare.name, process, "/probe", "alive")

    def completed(beat: dict[str, int] | None, launch: str | None = None) -> AgentRecord | None:
        store, runtime = MagicMock(), Mock()
        store.agents.return_value = [bare]
        store.redis.get.return_value = launch
        store.seats.occupant.return_value.occupant = bare.name
        runtime.conversations.return_value = {"pane": "talk"}
        with (
            patch.object(terminate_agent, "sessions", return_value=[session]),
            patch.object(idle, "heartbeat", return_value=beat),
            patch.object(live_binding, "read", return_value=facts),
            patch.object(take_master, "pid_route", return_value=""),
            patch.object(take_master, "placed") as placed,
        ):
            wrote = master_start.complete(store, "probe", [bare], runtime, "root")
        return placed.call_args.args[2] if wrote and placed.call_args.args[3] == "root" else None

    def paired(record: AgentRecord) -> bool:
        store = Mock()
        store.agents.return_value = [record]
        return bool(cast(Any, slave_seats)._paired(store, "probe", {bare.seat: bare.name}))

    beat = {"at": 2}
    found = completed(beat)
    if found is None or (found.state, found.pane_id, found.launched_at) != ("working", "pane", bare.started_at):
        return False
    return paired(found) and not paired(bare) and completed(None) is None and completed(beat, "held") is None


def openbao_header_refusal() -> bool:
    """Whether the gws install and the accounts command name the variable of an OpenBao token that holds a line break
    and show none of its content, while the client takes a valid token as is."""
    from contextlib import redirect_stderr
    from io import StringIO
    from pathlib import Path

    from scripts import account_env, gws_credentials, openbao_kv

    environ = {
        openbao_kv.URL_ENV: "http://127.0.0.1:9",
        openbao_kv.TOKEN_ENV: "madeupalpha\nmadeupomega",
        "AGENTIHOOKS_HOME": "/nonexistent",
    }
    with redirect_stderr(StringIO()) as said:
        account_env.load(environ, account_env.CLAUDE)
    texts = [gws_credentials.install(environ, Path("/nonexistent")), said.getvalue()]
    named = all(openbao_kv.TOKEN_ENV in text and "madeup" not in text for text in texts)
    return named and openbao_kv.header_token("fixture") == "fixture"


def _stream_read(store: Any, key: str, **bounds: Any) -> list[Any]:
    """The rows of the stream ``key`` within ``bounds``, newest first, asked for up to four times: a session start gives
    up on each answer after a second."""
    from scripts.storage.errors import StoreSilent

    for _ in range(3):
        try:
            return store.redis.xrevrange(key, **bounds)
        except StoreSilent:
            continue
    return store.redis.xrevrange(key, **bounds)


def _starvation_calls(store: Any, slug: str, ran: dict[str, Any]) -> float | None:
    """The store calls of the step starvation round of the pass ``ran``, read back from the pass's end to its start, or
    None when the pass shows no finished round."""
    newest = str(ran["end_ms"] + 1000)
    while rows := _stream_read(store, store.key(slug, "tick:steps"), max=newest, min=str(ran["start_ms"]), count=100):
        for _, fields in rows:
            row = json.loads(fields["record"])
            if row.get("pass_id") == ran["pass_id"] and row["step"] == "step starvation":
                return row.get("store_calls", 0) if row.get("outcome") == "success" else None
        newest = f"({rows[-1][0]}"
    return None


def _starvation_rounds(store: Any, slug: str) -> list[float]:
    """The store calls of the step starvation round in each of the swarm's newest passes of the last hour, newest first,
    empty when none ran it. A pass refused before any step ran holds no ``critical_end_s`` and is left out; any other
    that shows no finished round counts as endless calls, never as a round left out."""
    now = int(time.time() * 1000)
    newest = _stream_read(store, store.key(slug, "tick:passes"), min=str(now - 3_600_000))
    passes: list[Any] = [json.loads(fields["record"]) for _, fields in newest]
    ran = [row for row in passes if "critical_end_s" in row][:8]
    calls = [_starvation_calls(store, slug, row) for row in ran]
    if all(found is None for found in calls):
        return []
    return [float("inf") if found is None else found for found in calls]


def shared_inbox_new_swarm() -> bool:
    """Whether a swarm with no message in the old shared inbox bucket gets its own inbox state, and one with a message
    there is refused."""
    import asyncio

    from nats.js.errors import NotFoundError

    from scripts.events import config, nats_batch
    from scripts.events.envelope import Envelope
    from scripts.events.nats_state import LegacyStateUnowned, ScopedStateStore

    held = Envelope("m1", "inbox.sent", "owner", "inbox", "eng-1@owner", 1, 0, "master", {}).encode()

    def provisioned(swarm: str) -> bool:
        streams = {"KV_inbox": 1}

        async def stream_info(name: str) -> SimpleNamespace:
            if name not in streams:
                raise NotFoundError
            state = SimpleNamespace(messages=streams[name], last_seq=streams[name])
            return SimpleNamespace(state=state, config=SimpleNamespace(metadata=None))

        async def add_stream(_: Any, name: str, **__: Any) -> None:
            streams[name] = 0

        async def get_msg(*_: Any, **__: Any) -> SimpleNamespace:
            return SimpleNamespace(data=held, headers=None, seq=1)

        async def listed(*_: Any, **__: Any) -> dict[str, nats_batch.Last]:
            return {"$KV.inbox.send.m1": nats_batch.Last(b"", {}, 1)}

        root: Any = SimpleNamespace(
            _config=config.BusConfig(),
            _loop=SimpleNamespace(run=asyncio.run),
            _js=Mock(stream_info=stream_info, add_stream=add_stream, get_msg=get_msg),
        )
        with patch.object(nats_batch, "last_per_subject", listed):
            try:
                ScopedStateStore(root, swarm, "inbox")
            except LegacyStateUnowned:
                return False
        return len(streams) == 2

    return provisioned("new") and not provisioned("owner")


def step_starvation_rounds() -> bool:
    """Whether every swarm's last step starvation rounds after the first two read, at least three of them, made at most
    200 store calls each. A swarm with no such round in the last hour is not judged; one swarm must be."""
    from scripts.swarm import store as stores

    store: Any = cast(Any, stores).connect()
    judged = [rounds[:-2] for slug in store.slugs() if (rounds := _starvation_rounds(store, slug))]
    return bool(judged) and all(len(rounds) >= 3 and max(rounds) <= 200 for rounds in judged)


def join_reports_open_only() -> bool:
    """Whether the join report table this session's hive reads on every beat has rows and holds no report that ended
    over a minute ago. One that ended since then passes, as the hive's next beat clears it."""
    from scripts.hive import join_report
    from scripts.swarm import store as stores
    from scripts.swarm.commands import hive_id

    store: Any = cast(Any, stores).connect()
    rows: list[dict[str, Any]] = cast(Any, join_report).listing(store.redis, hive_id())
    cleared = int(time.time() * 1000) - 60_000
    return bool(rows) and all(row.get("ended_at", cleared) >= cleared for row in rows)


def fix_check_names_command() -> bool:
    """Whether the ledger command prints every registered check, and the master and planner skills name it and copy none."""
    from contextlib import redirect_stdout
    from io import StringIO

    from scripts.swarm import fresh_proof
    from scripts.swarm_ledger import ledger

    args = ledger.build_parser().parse_args(["fresh-checks"])
    with redirect_stdout(StringIO()) as said:
        args.handler(args)
    names = sorted(fresh_proof.CHECKS)
    roles = fresh_proof.SOURCE / "profiles/package/roles"
    skills = [
        (roles / role / f".claude/skills/swarm-{role}/SKILL.md").read_text(encoding="utf-8")
        for role in ("master", "planner")
    ]
    return said.getvalue().splitlines() == names and all(
        "--as <name> fresh-checks`" in text and not any(f"`{name}`" in text for name in names) for text in skills
    )


def fix_check_asks_service() -> bool:
    """Whether a fix naming a check only the hosted ledger service lists is registered as pending, and one naming a
    check neither lists is refused and registers nothing."""
    import os

    from scripts.swarm import fresh_proof
    from scripts.swarm_ledger import hosted_probe, ledger_link

    answer = MagicMock()
    answer.__enter__.return_value.read.return_value = json.dumps({"data": ["probe-served"]})
    kept = Mock(hget=Mock(return_value=None))
    hosted = patch.dict(os.environ, {hosted_probe.HOSTED_ENV: "https://probe.invalid"})
    with hosted, patch.object(ledger_link, "urlopen", return_value=answer), patch.dict(fresh_proof.SERVED, clear=True):
        waits, refused = (
            fresh_proof.require(kept, "probe", {"id": "t1", "change": "fix", fresh_proof.FIELD: name})
            for name in ("probe-served", "probe-unknown")
        )
    registered = [json.loads(sent.args[2])["check"] for sent in kept.hset.call_args_list]
    return (
        "waits for a session" in waits
        and "registered fresh session check" in refused
        and registered == ["probe-served"]
    )


def login_folder_current() -> bool:
    """Whether every entry this session's claude ai login folder serves is the one of its source, and the folder is
    its own; a session outside such a folder passes."""
    import os

    from scripts.routing import login_folder_check

    return not login_folder_check.differences(os.environ)


def monitor_stored_reading() -> bool:
    """Whether the resource monitor answers its stored rows with their age while the next store read hangs, and starts
    that one read only."""
    from contextlib import redirect_stderr
    from io import StringIO
    from threading import Event, Thread

    from scripts.swarm_ledger.api import monitor

    clock, released = Mock(), Event()
    reads: list[Thread] = []

    def started(**options: Any) -> Thread:
        reads.append(Thread(**options))
        return reads[-1]

    def view(*_: object) -> dict[str, int]:
        if len(reads) > 1:
            released.wait(3)
        return {"rows": len(reads)}

    def stored(age_ms: int) -> bool:
        clock.return_value = age_ms / 1000
        body = monitor.route(Mock())
        return (body["data"], body["age_ms"]) == ({"rows": 1}, age_ms)

    due = int(monitor.EVERY_S * 1000)
    with (
        patch.object(monitor, "Thread", started),
        patch.object(monitor, "view", view),
        patch.object(monitor, "READINGS", monitor.Readings(clock)),
        patch.object(monitor, "FIRST_S", 10),
        redirect_stderr(StringIO()),
    ):
        try:
            kept = all(stored(age_ms) for age_ms in (0, due, due + 1000))
        finally:
            released.set()
            for read in reads:
                read.join(5)
    return kept and len(reads) == 2


def private_pools_without_oracle() -> bool:
    """Whether the private runner pools merged on dev of antoncore, and the canary cache beside them, tolerate and
    prefer or select no Oracle node."""
    from base64 import b64decode

    import yaml

    from scripts.swarm import github_reads, merge_queue

    charts = "repos/the-cloud-clockwork/antoncore/contents/k8s/charts"
    files = (
        "arc-runners/values.yaml",
        "arc-runners-light/values.yaml",
        "arc-runners-batch/values.yaml",
        "arc-runners/templates/canary-cache.yaml",
    )

    def oracle(node: Any) -> bool:
        if isinstance(node, dict):
            return any(map(oracle, cast(dict[str, Any], node).values()))
        if isinstance(node, list):
            return any(map(oracle, cast(list[Any], node)))
        return str(node).startswith("oci")

    def placement(file: str) -> list[Any]:
        with github_reads.calling("swarm.fresh_proof"):
            answer = merge_queue.rest(f"{charts}/{file}?ref=dev", subprocess.run)
        settings = yaml.safe_load(b64decode(answer["content"]))
        pod = (settings.get("gha-runner-scale-set") or settings["spec"])["template"]["spec"]
        return [pod["tolerations"], pod.get("affinity"), pod.get("nodeSelector")]

    return not any(oracle(placement(file)) for file in files)


def manifesto_runner_pools() -> bool:
    """Whether the loaded bundle's setup manifesto gives each private runner pool the ceiling its chart holds on dev of
    antoncore, and names no cloud overflow for them."""
    import re
    from base64 import b64decode

    import yaml

    from hooks.context import profile_chain
    from scripts.swarm import github_reads, merge_queue

    def ceiling(folder: str) -> tuple[str, int]:
        path = f"repos/the-cloud-clockwork/antoncore/contents/k8s/charts/{folder}/values.yaml?ref=dev"
        with github_reads.calling("swarm.fresh_proof"):
            answer = merge_queue.rest(path, subprocess.run)
        pool = yaml.safe_load(b64decode(answer["content"]))["gha-runner-scale-set"]
        return pool["runnerScaleSetName"], pool["maxRunners"]

    bundle = dict(profile_chain.bundle_roots(cast(Any, profile_chain).read_state())).get("root")
    manifesto = Path(bundle or "") / "manifestos" / "ANTON-PLATFORM-SETUP.md"
    if not bundle or not manifesto.is_file():
        return False
    section = manifesto.read_text().partition("### 8.3 ")[2].partition("\n### ")[0]
    stated = {name: int(size) for name, size in re.findall(r"^\| `(anton[\w-]*)` \| (\d+)\b", section, re.MULTILINE)}
    charts = dict(map(ceiling, ("arc-runners", "arc-runners-light", "arc-runners-batch")))
    return stated == charts and not re.search(r"\b(overflow|spot)\b", section, re.IGNORECASE)


def size_cap_current_dev() -> bool:
    """Whether the merge queue admits a pull request reported above the file cap once its head changes three files
    against current dev, and refuses one whose head changes as many as reported."""
    from scripts.swarm import delivery_batching, merge_queue
    from scripts.swarm.store import SwarmError

    reported = delivery_batching.max_files() + 1
    raw: dict[str, Any] = {"changedFiles": reported, "headRefOid": "probe", "baseRefName": "dev"}
    raw["repository"] = {"nameWithOwner": "probe/probe"}
    owned: dict[str, Any] = {"tasks_targeting.return_value": [{"id": "probe"}]}

    def admitted(files: int) -> bool:
        with patch.object(merge_queue, "rest", return_value={"files": [{}] * files}):
            try:
                merge_queue.size_admission("probe", raw, None, Mock())
            except SwarmError:
                return False
        return True

    with patch.object(merge_queue.ledger_client, "LedgerClient", return_value=Mock(**owned)):
        return admitted(3) and not admitted(reported)


def lost_hive_keeps_lease() -> bool:
    """Whether a failed sync keeps the scratch rollout lease of a hive it found serving and left down, and frees it
    when the hive still serves."""
    from scripts.hive import rollout

    def holder(serves: bool) -> str:
        records = {"hive": {"since": 0, "seen": time.time(), "workers": {"worker": 0}}}
        lease: dict[str, Any] = {
            "metadata": {"annotations": {rollout.HIVES_ANNOTATION: json.dumps(records)}},
            "spec": {"holderIdentity": "hive"},
        }

        def request(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
            if "/leases/" in path:
                lease.update(body or {})
                return json.loads(json.dumps(lease))
            counts = dict.fromkeys(("updatedReplicas", "readyReplicas", "availableReplicas"), int(serves))
            return {
                "metadata": {"generation": 1},
                "spec": {"replicas": 1},
                "status": {"observedGeneration": 1, **counts},
            }

        cluster = cast(Any, SimpleNamespace(request=request))
        rollout.abandon(cluster, "default", "lease", "hive", rollout.Hive("hive", workers="worker"))
        return str(lease["spec"]["holderIdentity"])

    return holder(False) == "hive" and holder(True) == ""


def missing_skill_home() -> bool:
    """Whether a live render of a scratch master profile that names a skill nobody ships finishes the home with its
    instruction file, leaves the skill out and warns with its name."""
    import os
    import sys
    from tempfile import TemporaryDirectory

    skill = "skill-nobody-ships"
    manifest = f"name: master\nextends: [package:master]\ndisclosure:\n  skills: [swarm-master, {skill}]\n"
    with TemporaryDirectory() as scratch:
        root = Path(scratch)
        profile, state = root / "bundle" / "profiles" / "master", root / "state"
        profile.mkdir(parents=True)
        (profile / "profile.yml").write_text(manifest)
        kept = {name: value for name, value in os.environ.items() if not name.startswith(("AGENTIHOOKS_", "CLAUDE_"))}
        owned = {"HOME": scratch, "AGENTIHOOKS_HOME": str(state), "AGENTIHOOKS_BUNDLE_PATH": str(root / "bundle")}
        done = subprocess.run(
            [sys.executable, "-m", "scripts.profiles.render", "render", "master"],
            cwd=Path(__file__).resolve().parents[2],
            env={**kept, **owned},
            capture_output=True,
            text=True,
            timeout=60,
        )
        persona = state / "profiles" / "master" / "claude" / "CLAUDE.md"
        text = persona.read_text() if persona.is_file() else ""
    warned = any(line.startswith("WARNING") and skill in line for line in done.stderr.splitlines())
    return done.returncode == 0 and warned and "/swarm-master" in text and skill not in text


def package_fastmcp_doctrine(package: Path | None = None) -> bool:
    """Whether the installed package ships the FastMCP manifesto, the skill that builds a server and a sidecar whose
    every named file is there, the server template among them."""
    from scripts.profiles import sidecar

    root = package or sidecar.PACKAGE
    texts = (root / "manifestos" / "FASTMCP-MANIFESTO.md", root / "skills" / "fastmcp-build" / "SKILL.md")
    if not all(path.is_file() for path in texts):
        return False
    try:
        found = sidecar.load(root, sidecar.registered([root]))
    except sidecar.DoctrineError:
        return False
    section = found.sections.get("skill/fastmcp-build") if found else None
    return section is not None and "skills/fastmcp-build/templates/server.py" in section.assets


def warm_writer_loads_first() -> bool:
    """Whether a warm ledger writer started in an empty folder, with no ledger database, looks for its saved ledgers
    before its socket answers, and answers after it."""
    import threading
    from tempfile import TemporaryDirectory

    from scripts.swarm_ledger import ledger_server, storage, warm_writer
    from scripts.swarm_ledger.repository import host_entries
    from scripts.tick.adapters import database_ledger

    answers: list[bool] = []
    stopped = threading.Event()
    load = warm_writer.load_saved
    with TemporaryDirectory() as folder:
        where = Path(folder) / "w.sock"
        repository: Any = storage.build(Path(folder) / "store" / storage.DATABASE)
        repository.copies = host_entries.Copies(Path(folder) / "entries", "probe")

        def loading(held: Any) -> None:
            answers.append(warm_writer.answered(where))
            load(held)

        def waiting(interval: float, timeout: float | None = None) -> None:
            answers.append(warm_writer.answered(where))
            stopped.set()

        with (
            patch.object(database_ledger, "services", return_value=SimpleNamespace(repository=repository)),
            patch.object(warm_writer, "load_saved", loading),
            patch.object(ledger_server, "scheduled_wait", waiting),
        ):
            return warm_writer.serve(where, stopped) == 0 and answers == [False, True]


HUNG_REFRESH_JOB = """
import re
from scripts.swarm import refresh_job

def never_returns():
    re.search("(a+)+$", "a" * 64 + "b")

refresh_job.connect = refresh_job._logged_step("probe", "hung", never_returns)
refresh_job.LIMIT_S = 1
refresh_job.main(["probe"])
"""


def refresh_job_ends_itself() -> bool:
    """Whether a refresh job with a step that never returns ends itself with that step and its stack in its output, and
    a test line that holds 32,000 blanks is read in under a second."""
    import sys

    from scripts.doctor import ci_read

    command = [sys.executable, "-c", HUNG_REFRESH_JOB]
    root = Path(__file__).resolve().parents[2]
    try:
        job = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return False
    logged, ended, stack = job.stderr.partition("Timeout (0:00:01)!\n")
    named = logged.endswith("probe: step hung started\n") and "in never_returns\n" in stack
    nodeid = f"tests/test_probe.py::test_body[[{' ' * 32_000}]]"
    started = time.thread_time()
    found: list[dict[str, Any]] = cast(Any, ci_read).test_results(f"PASSED {nodeid} \n", "probe")
    read = time.thread_time() - started < 1 and [test["nodeid"] for test in found] == [nodeid]
    return job.returncode == 1 and bool(ended) and named and read


def refresh_job_no_checkout() -> bool:
    """Whether the refresh job hands the test speed, overrun and flaky test steps the repository name its swarm's
    settings hold, and their GitHub reads use that name and no missing checkout folder."""
    from scripts.ci_budget import defects, flakes
    from scripts.swarm import ci_speed, refresh_job, stack
    from scripts.swarm.store import SwarmConfig

    config = SwarmConfig("probe", "/gone", 1, 0, repo_origin="github.com/o/r")
    store: Any = SimpleNamespace(config=Mock(return_value=config))
    steps = [Mock(return_value=[]) for _ in range(3)]
    with (
        patch.object(ci_speed, "refresh", steps[0]),
        patch.object(defects, "refresh", steps[1]),
        patch.object(flakes, "refresh", steps[2]),
    ):
        for refresh in refresh_job.refreshes(store, "probe", Mock(), 0)[1:4]:
            refresh()
    repos = [step.call_args.args[1].repo for step in steps]
    port: Any = stack.located_source_control(repos[0])
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    cast(Any, defects)._log(repos[1], 1, run)
    cast(Any, flakes).read_budget(repos[2], "dev", run)
    named = all("cwd" not in made.kwargs and made.kwargs["env"]["GH_REPO"] == "o/r" for made in run.call_args_list)
    return repos == ["o/r"] * 3 and port.repository == "o/r" and port.root.is_dir() and named


def work_sources_read() -> bool:
    """Whether a work snapshot joins the pages of a subject listing, refuses an answer that names no total, and reads
    one inbox entry as the pending work of its owner."""
    import asyncio

    from scripts.drills import work_sources

    def listed(*pages: dict[str, Any]) -> tuple[dict[str, int], int]:
        request = AsyncMock(side_effect=[SimpleNamespace(data=json.dumps(page).encode()) for page in pages])
        js = SimpleNamespace(_prefix="$JS.API", _nc=SimpleNamespace(request=request))
        return asyncio.run(work_sources.listed(js, "probe", ">"))

    first, second = ({"last_seq": 3, "subjects": {name: 1}} for name in ("one", "two"))
    joined = listed({"total": 2, "state": first}, {"total": 2, "state": second}) == ({"one": 1, "two": 1}, 3)
    try:
        listed({"state": first})
        refused = False
    except KeyError:
        refused = True
    redis = MagicMock()
    redis.hgetall.return_value = {}
    redis.scan_iter.return_value = ["item"]
    pipe = redis.pipeline.return_value.__enter__.return_value
    pipe.execute.return_value = [{"id": "item", "address": "eng-1@probe", "state": "pending"}]
    buckets: dict[str, Any] = {"probe": {"inbox": {}, "hive-presence": {}}}
    rows = work_sources.inbox_work(redis, {"swarms": ["probe"], "all_swarms": False, "buckets": buckets})
    read = [(row["key"], row["swarm"], row["owner"], row["state"]) for row in rows]
    return joined and refused and read == [("item", "probe", "eng-1@probe", "pending")]


def hive_code_names() -> bool:
    """Whether every live hive, its page row and every hive saved in this host's herdr carries its random code."""
    import shutil

    from scripts.hive import code_names
    from scripts.swarm import store as stores

    def run(argv: list[str], timeout: int, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if shutil.which(argv[0]) is None:
            return subprocess.CompletedProcess(argv, 0, "[]", "")
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)

    return not code_names.outside(stores.redis_client(), run)


def hive_image_release() -> bool:
    """Whether a live hive reports 2.17.1582.dev808 or later, the first build whose image holds one version record, and
    none reports the placeholder of the worker base."""
    from packaging.version import Version

    from scripts.hive import registry
    from scripts.swarm import store as stores

    now_ms = int(time.time() * 1000)
    live = [record for record in registry.hives(stores.redis_client()) if registry.live(record, now_ms)]
    texts = [str(record.get("version")) for record in live]
    found = [Version(text) for text in texts if re.fullmatch(r"\d+\.\d+\.\d+(\.dev\d+)?", text)]
    return bool(found) and max(found) >= Version("2.17.1582.dev808") and min(found) > Version("0.0.0")
