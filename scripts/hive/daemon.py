import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from pathlib import Path
from time import perf_counter_ns
from typing import TYPE_CHECKING, Any

from hooks.context import account_sessions, broadcast, profile_chain, quota_usage
from hooks.lifecycle import codex_take_over_kick
from hooks.observability import agent_count
from scripts import claude_quota_balancer as balancer
from scripts import codex_router, dependency_environment, github_app_cli, master_claude_login, session_bands, updater
from scripts.ci_lab.remote import checkout
from scripts.claude_config import claude_home
from scripts.events.bus import StateConflict
from scripts.hive import (
    bundle_refresh,
    dispatch,
    master_login_recovery,
    master_services,
    placement,
    pod_identity,
    quota_refresh,
    registry,
)
from scripts.hive.process_table import TABLE
from scripts.routing import claude_api, codex_api
from scripts.scheduler.process_interval import Interval
from scripts.scheduler.process_timer import wait as scheduled_wait
from scripts.scheduler.service import revision
from scripts.swarm import seat_words_smoke, typed_time
from scripts.swarm.commands import hive_id

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient
    from scripts.swarm.runtime import HerdrRuntime
    from scripts.swarm.store import AgentRecord
    from scripts.swarm_v2.runtime.local import LocalHerdrRuntime

BEAT_SECONDS = registry.BEAT_SECONDS
HEARTBEAT_WRITTEN: ContextVar[bool] = ContextVar("heartbeat_written", default=False)
JOINED: set[str] = set()
RESTORE: dict[str, dict[str, Any]] = {}
CONFIG_READS: dict[str, Exception | None] = {}
TTL_SECONDS = BEAT_SECONDS * 3
# A launch inside a beat can run for minutes, so headroom and the heartbeat publish on their own thread well
# inside their stale windows.
HEADROOM_SECONDS = 10
RECONNECT_ENV = "AGENTIHOOKS_HIVE_RECONNECT_SECONDS"
RECONNECT_SECONDS = 120
RETRY_SECONDS = (1, 2, 4, 8, 16, 30)
WAKE_SLACK_S = 2
UNIT = "agentihooks-hive.service"
MEMBERS_ENV = "HIVE_MEMBERS"
CURRENT_LOGIN = "master_login_current"
ORIGIN = re.compile(r'\[remote "origin"\][^\[]*?\burl\s*=\s*(\S+)')
REMOTE = re.compile(r"(?:[a-z+]+://)?(?:[^@/]+@)?([^/:]+)[:/](.+?)(?:\.git)?/?")
ROOT = Path(__file__).resolve().parents[2]


def beat(redis: "StoreClient", local_id: str) -> None:
    from scripts.hive import machine, parts, reports, starts
    from scripts.hive.orders import Consumer, alive
    from scripts.hive.run_consumer import RunConsumer

    alive(redis, local_id)
    consumer = Consumer.local(redis, local_id)
    fenced = fence(redis, local_id, consumer.runtime)
    with TABLE.anew():
        processes = TABLE.read()
    executions = _executions(redis, local_id, processes)
    key = registry.key(local_id)
    member = local_id == os.environ.get("AGENTIHOOKS_HIVE_ID")
    with quota_usage.one_reading():
        report = observe(processes=processes)
        adopt_caps(redis, report)
        if executions:
            report["sessions"]["_executions"] = executions
        if not member:
            _index_hive(redis, local_id)
        fields = {name: report[name] for name in ("slots", "interactive", "repos")}
        master_claude_login.prune_all()
        fields.update(_kept_login(redis, local_id))
        logins = _pod_logins(redis, local_id, _master_login_inventory())
        quota_usage.clear_ended(time.time(), broadcast._load_sessions())
    fields["master_logins"] = logins
    fields["master_login"] = {"claude": logins[0]["account"] if logins else master_claude_login.signed_in()}
    fields["master_login_enabled"] = "yes"
    fields.update(wanted_pods())
    fields["version"] = updater.installed_version()
    fields[placement.CLASS_LOGINS] = placement.class_login_mark(fields["version"])
    ping_started = perf_counter_ns()
    redis.ping()
    fields["link_rtt_ms"] = (perf_counter_ns() - ping_started) / 1_000_000
    beat_ms = int(time.time() * 1000)
    fields["heartbeat_at"] = beat_ms
    fields.update(starts.reported())
    if local_id not in JOINED:
        fields["daemon_write_failures"] = []
    RESTORE[local_id] = registry.settings(registry.beat(redis, local_id, fields, RESTORE.get(local_id)))
    HEARTBEAT_WRITTEN.set(True)
    from scripts.codex_authority import remember_machine

    remember_machine(RESTORE[local_id])
    if member:
        _rejoin(redis, local_id)
    elif RESTORE[local_id]["name"] == local_id:
        _name_hive(redis, local_id)
    release = fields["version"] if pod_identity.enabled() else ""
    pod = registry.member_name()
    registry.join(
        redis, local_id, pod, beat_ms, started=local_id not in JOINED, version=release, target=machine.pod_target(pod)
    )
    JOINED.add(local_id)
    sessions = parts.joined(redis, local_id, f"{key}:sessions", report["sessions"], parts.summed)
    with redis.pipeline() as pipe:
        for field, counted in (("sessions", sessions), ("quota", report["quota"])):
            pipe.set(f"{key}:{field}", json.dumps(counted), ex=TTL_SECONDS)
        pipe.execute()
    from scripts.hive import headroom, join_report

    headroom.publish(redis, local_id, beat_ms)
    if not member:
        _refresh_launch_slots(redis, executions)
    adopt_capabilities(redis, local_id)
    if not fenced and not registry.member_draining(redis, local_id, registry.member_name()):
        RunConsumer(redis, local_id).poll()
    consumer.poll_commands()
    consumer.sync_workspaces(TTL_SECONDS)
    join_report.heartbeat(redis, local_id, int(time.time() * 1000))
    hosted = execution_report(redis, local_id, consumer.runtime.herdr)
    whole = parts.joined(redis, local_id, reports.key(local_id), hosted, reports.joined)
    redis.set(reports.key(local_id), json.dumps(whole), ex=TTL_SECONDS)
    from scripts.hive.execution_events import observe as publish_executions

    publish_executions(local_id, hosted)
    from scripts.hive import account_slots

    try:
        session_bands.adopt_ceiling(os.environ, account_slots.publish(local_id, report, hosted))
    except _slot_errors() as exc:
        print(f"hive account slot heartbeat failed ({type(exc).__name__}: {exc}); retrying next beat", file=sys.stderr)
    publish_config(redis, local_id, report["repos"])
    close_dead_tabs(set(hosted["names"]), redis)
    from scripts.hive import login_screens

    login_screens.beat(redis, consumer.runtime.herdr, time.time())
    registry.finished(redis, local_id, int(time.time() * 1000))


def _offered_logins() -> dict[int, str]:
    return {**master_login_recovery.logins(), **master_claude_login.logins()}


def _kept_login(redis: "StoreClient", local_id: str) -> dict[str, Any]:
    """The record field for the current master login slot every pod of this hive shares, only when it is new or moved, so
    a pod with an older quota reading never writes a left slot back. The slot is mirrored for this machine's launches."""
    record: dict[str, Any] = registry.show(redis, local_id) or {}
    shared: dict[str, Any] = record.get(CURRENT_LOGIN, {})
    listed = {row["account"] for row in record.get("master_logins", [])}
    found = master_claude_login.settle(_offered_logins(), shared, listed, time.time())
    if found:
        master_claude_login.keep_current(found)
    return {} if found == shared else {CURRENT_LOGIN: found}


def _master_login_inventory() -> list[dict[str, Any]]:
    from scripts import master_logins
    from scripts.routing import login_clock, login_clock_holders

    offered, now, read = _offered_logins(), time.time(), master_claude_login.readers()
    observed = login_clock_holders.snapshot()
    return [
        {
            "harness": "claude",
            "account": offered[number],
            "slot": number,
            "week_left": master_logins.left(offered[number], now),
            **login_clock.shown(number, read, observed),
        }
        for number in master_claude_login.in_order(offered, now)
    ]


def _pod_logins(redis: "StoreClient", local_id: str, own: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The master logins of every live pod, each row naming its pod: the best of each pod first, then the second ones, so
    both pods write the same order, and a pod whose best is the current login before the others. Only this pod's own
    rows while the switch is off."""
    from scripts.hive import pod_owner

    pod = pod_identity.name()
    if not pod:
        return own
    record: dict[str, Any] = registry.show(redis, local_id) or {}
    rows = {pod: [{**row, pod_identity.FIELD: pod} for row in own]}
    for sibling in pod_owner.siblings(redis, local_id):
        rows[sibling] = [row for row in record.get("master_logins", []) if row.get(pod_identity.FIELD) == sibling]
    current = master_claude_login.kept().get("account")
    ranked = [
        (place > 0 or row["account"] != current, place, name, row)
        for name, held in rows.items()
        for place, row in enumerate(held)
    ]
    return [row for *_, row in sorted(ranked, key=lambda entry: entry[:3])]


def wanted_pods() -> dict[str, int]:
    """The record field for the pods the chart gives this hive, one when it names none; no field while the switch is
    off."""
    if not pod_identity.enabled():
        return {}
    named = os.environ.get(MEMBERS_ENV, "")
    return {registry.WANTED: int(named) if named.isascii() and named.isdigit() else 1}


def with_hosted_secret(hive: str, apply: Callable[[], None]) -> None:
    """Runs apply under the hosted ledger's secret where there is one; a joined hive never reads it."""
    from scripts.swarm_ledger import authority_context

    secret = None if hive == os.environ.get("AGENTIHOOKS_HIVE_ID") else authority_context.hosted()
    if not secret:
        apply()
        return
    kept = os.environ.get("SWARM_SECRET")
    try:
        with authority_context.bound(secret):
            apply()
    finally:
        if kept is not None:
            os.environ["SWARM_SECRET"] = kept


def fill_operator_env() -> None:
    from scripts import operator_env

    if hive_id() != os.environ.get("AGENTIHOOKS_HIVE_ID"):
        operator_env.fill(os.environ)


def _index_hive(redis: "StoreClient", local_id: str) -> None:
    """Index the hive as the controller. A member taken for one may not write the index or the launch slots, and that is
    never fatal, since the hub indexes a member at join, refresh and revoke."""
    from scripts.events.bus import StateRefused
    from scripts.hive import hive_state
    from scripts.storage.errors import NotPermitted

    try:
        hive_state.indexed(redis, local_id, True)
    except (NotPermitted, StateRefused):
        pass


def _name_hive(redis: "StoreClient", local_id: str) -> None:
    """Names a hive without a name; a member taken for the controller may not read who holds one and keeps its id."""
    from scripts.events.bus import StateRefused
    from scripts.storage.errors import NotPermitted

    with contextlib.suppress(NotPermitted, StateRefused):
        registry.name_once(redis, local_id)


def _rejoin(redis: "StoreClient", local_id: str) -> None:
    from scripts.hive import auth, cli, hive_state
    from scripts.storage.errors import StoreGone

    try:
        if local_id in hive_state.index(redis):
            return
        with cli.refresh_lock(os.environ):
            if local_id in hive_state.index(redis):
                return
            cli.refresh_env(os.environ)
    except (auth.HiveError, OSError, LookupError, ValueError, TypeError) as exc:
        print(f"hive {local_id} is missing from the hive index and its refresh failed ({exc})", file=sys.stderr)
        return
    raise StoreGone(f"hive {local_id} rejoined the hive index; reconnecting with its refreshed credential")


def _refresh_launch_slots(redis: "StoreClient", executions: dict) -> None:
    from scripts.routing.reservation import LaunchSlots
    from scripts.storage.errors import NotPermitted

    try:
        LaunchSlots(redis).refresh([execution for ids in executions.values() for execution in ids])
    except NotPermitted:
        pass


def _slot_errors() -> tuple[type[Exception], ...]:
    """Evaluated only once a publish raised, so a hive without the nats extra never imports it."""
    from nats.errors import Error as NatsError

    from scripts.hive import account_slots

    return NatsError, TimeoutError, account_slots.Unavailable


def adopt_capabilities(redis: "StoreClient", local_id: str) -> None:
    """Launches inherit the daemon environment, so a render sees the capabilities this hive's record declares."""
    os.environ.pop(profile_chain.HIVE_CAPABILITIES, None)
    try:
        declared = (registry.show(redis, local_id) or {}).get("capabilities", [])
    except registry.HiveError as exc:
        raise ValueError(str(exc)) from exc
    os.environ[profile_chain.HIVE_CAPABILITIES] = ",".join(declared)


def adopt_caps(redis: "StoreClient", report: dict) -> None:
    """A subscription slot takes the cap of a newer reading another live hive published, since quota is per account."""
    now = int(time.time() * 1000)
    for hive in registry.hives(redis):
        if not registry.live(hive, now):
            continue
        quotas = json.loads(redis.get(f"{registry.key(hive['id'])}:quota") or "{}")
        caps = {f"{slot['harness']}:{slot['account']}": slot["cap"] for slot in hive["slots"] if "cap" in slot}
        for slot in report["slots"]:
            name = f"{slot['harness']}:{slot['account']}"
            reading = quotas.get(name)
            if slot["kind"] == "subscription" and name in caps and _newer(reading, report["quota"][name]):
                slot["cap"] = caps[name]
                report["quota"][name] = reading


def _newer(reading: dict | None, mine: dict) -> bool:
    if mine.get("expired") or reading is None or reading["observed_at"] is None:
        return False
    return mine["observed_at"] is None or reading["observed_at"] > mine["observed_at"]


def publish_config(redis: "StoreClient", local_id: str, repos: list[str]) -> None:
    from scripts import openbao_kv
    from scripts.hive import config

    try:
        config.publish(redis, local_id, repos)
        CONFIG_READS[local_id] = None
    except (openbao_kv.OpenBaoError, registry.HiveError) as exc:
        CONFIG_READS[local_id] = exc
        print(f"hive config snapshot unpublished ({type(exc).__name__}: {exc}); retrying next beat", file=sys.stderr)


def fence(redis: "StoreClient", local_id: str, runtime: "LocalHerdrRuntime") -> bool:
    """Terminate the superseded executions the controller fenced on this hive, leaving those a live sibling pod owns to
    that pod; True while any other may still run."""
    from scripts.hive import pod_owner
    from scripts.swarm import master_move
    from scripts.swarm.store import RedisStore, SwarmError

    store, key = RedisStore(redis), master_move.fenced(local_id)
    left: set[str] = set()
    for execution_id, raw in redis.hgetall(key).items():
        slug = json.loads(raw)["slug"]
        try:
            agent = store.execution(slug, execution_id)
        except SwarmError:
            redis.hdel(key, execution_id)
            continue
        if pod_owner.elsewhere(redis, local_id, agent.member, runtime, agent.name):
            left.add(execution_id)
        elif pod_owner.nowhere(redis, local_id, slug, agent, runtime):
            redis.hdel(key, execution_id)
    return bool(set(redis.hgetall(key)) - left)


def publish_headroom(redis: "StoreClient", waiter: "StoreClient", local_id: str, stop: threading.Event) -> None:
    from scripts.hive import front_beat, headroom, orders
    from scripts.hive.daemon_failures import lost
    from scripts.storage.errors import StoreError

    while not stop.is_set():
        try:
            scheduled_wait(HEADROOM_SECONDS, timeout=HEADROOM_SECONDS + WAKE_SLACK_S)
        except (StoreError, OSError, StateConflict) as exc:
            _headroom_wait_failed(exc, stop)
            continue
        if stop.is_set():
            return
        try:
            now_ms = int(time.time() * 1000)
            with TABLE.anew():
                headroom.publish(redis, local_id, now_ms)
            registry.touch(redis, local_id, now_ms)
            orders.alive(redis, local_id)
            refresh_ready()
        except (StoreError, ValueError, KeyError, StateConflict, *lost()) as exc:
            print(f"hive headroom publish failed ({type(exc).__name__}: {exc})", file=sys.stderr)
            continue
        try:
            front_beat.renew(redis, local_id)
        except (StoreError, OSError, RuntimeError, ValueError, KeyError, TypeError, StateConflict, *lost()) as exc:
            print(f"hive front door lease not renewed ({type(exc).__name__}: {exc})", file=sys.stderr)
        try:
            emit_presence(redis, local_id, now_ms)
        except Exception as exc:
            print(f"hive presence emit failed ({type(exc).__name__}: {exc})", file=sys.stderr)


def emit_presence(redis: "StoreClient", local_id: str, now_ms: int) -> None:
    """Marks this hive seen over OpenTelemetry with its name, headed flag, release and agent processes by harness, then
    exports the agent sessions seen on this home and their last token fill and burn rate."""
    from hooks.observability import presence, token_monitor

    shown = registry.show(redis, local_id) or {}
    agents = {harness: len(pids) for harness, pids in TABLE.read().items()}
    presence.hive(
        local_id,
        str(shown.get("name") or local_id),
        shown.get("ui") == "yes",
        updater.installed_version(),
        agents,
        now_ms / 1000,
        **pod_identity.own(),
    )
    presence.export_agents(now_ms / 1000)
    token_monitor.export_tokens(now_ms / 1000)


def _headroom_wait_failed(exc: Exception, stop: threading.Event) -> None:
    """Logs a failed headroom wait and holds one headroom interval, so only the stop event ends the thread."""
    print(f"hive headroom wait failed ({type(exc).__name__}: {exc})", file=sys.stderr)
    stop.wait(HEADROOM_SECONDS)


def publish_herdr_stats(redis: "StoreClient", waiter: "StoreClient", local_id: str, stop: threading.Event) -> None:
    """Only the hive that hosts the operator's interface runs the master herdr client, so only it publishes."""
    from scripts.hive import herdr_stats
    from scripts.storage.errors import StoreError

    while not stop.is_set():
        try:
            scheduled_wait(herdr_stats.EVERY_S, timeout=herdr_stats.EVERY_S + WAKE_SLACK_S)
        except (StoreError, OSError, StateConflict) as exc:
            print(f"hive herdr stats wait failed ({type(exc).__name__}: {exc})", file=sys.stderr)
            stop.wait(herdr_stats.EVERY_S)
            continue
        if stop.is_set():
            return
        try:
            if (registry.show(redis, local_id) or {}).get("ui") == "yes":
                herdr_stats.publish(redis, local_id, int(time.time() * 1000))
        except (StoreError, ValueError, KeyError, StateConflict) as exc:
            print(f"hive herdr stats publish failed ({type(exc).__name__}: {exc})", file=sys.stderr)


def refresh_ready() -> None:
    """Keep the rollout readiness marker fresh once a successful beat has created it; never create it."""
    if (marker := os.environ.get("HIVE_READY_FILE")) and (path := Path(marker)).is_file():
        path.touch()


def _reconnect_seconds() -> int:
    try:
        return max(1, int(os.environ.get(RECONNECT_ENV, RECONNECT_SECONDS)))
    except ValueError:
        return RECONNECT_SECONDS


def _check_deadline(
    deadline: float, now: float, redis: "StoreClient", waiter: "StoreClient", stop: threading.Event
) -> None:
    from scripts.storage.errors import StoreSilent

    if now >= deadline:
        stop.set()
        redis.close()
        waiter.close()
        raise StoreSilent("hive heartbeat deadline expired")


def _persist_deployment() -> None:
    from scripts.hive import join
    from scripts.swarm.probe import ROOT as ROOT_HIVE

    if os.environ.get("SWARM_HIVE_ID") == ROOT_HIVE:
        return
    try:
        join.persist_deployment(registry.home())
    except OSError as exc:
        print(f"hive could not save the member deployment ({exc.strerror})", file=sys.stderr)


def hold_repositories() -> None:
    """The workstation is what the list is written from, so every hive but that one clones what it lacks."""
    from scripts.hive import repositories
    from scripts.swarm.probe import ROOT as ROOT_HIVE

    if hive_id() == ROOT_HIVE:
        return
    repositories.hold()
    carry_lab(os.environ)


def start_holding() -> None:
    threading.Thread(target=hold_repositories, name="hold-repositories", daemon=True).start()


def start_counting() -> None:
    """Tell which agents run here from a thread of its own, which goes on while the store is out."""
    Interval(agent_count.Turn(), every=agent_count.PASS_S, at_once=True).start()


def run(connect: Callable[[], tuple["StoreClient", "StoreClient"]]) -> None:
    from scripts.hive.daemon_failures import RecoveryWait, WriteFailures, lost, reopen

    _persist_deployment()
    writes = WriteFailures()
    loaded = revision(ROOT)
    fill_operator_env()
    reconnect = _reconnect_seconds()
    carry_lab(os.environ)
    start_holding()
    start_counting()
    quota_refresh.refresh(os.environ)
    worker, attempted_at = None, time.time()
    recovery, renewing = (None, -master_login_recovery.RETRY_SECONDS), False
    renewed = bundled = time.time()
    failures = 0
    while True:
        stop = threading.Event()
        try:
            redis, waiter = connect()
            local_id = hive_id()
            helpers = {}
            deadline = None
            while True:
                started = time.monotonic()
                if deadline is None:
                    deadline = started + reconnect
                _check_deadline(deadline, started, redis, waiter, stop)
                _keep_helpers(helpers, (redis, waiter, local_id, stop))
                worker, attempted_at = quota_refresh.start(os.environ, worker, attempted_at)
                recovery = recovery if renewing else master_login_recovery.start(os.environ, *recovery)
                renewed = github_app_cli.renew(renewed, time.time())
                bundled = bundle_refresh.refresh(bundled, time.time(), os.environ)
                codex_take_over_kick.kick()
                HEARTBEAT_WRITTEN.set(False)
                writes.step("typed time", lambda: typed_time.resend(redis))
                writes.step("seat words smoke", lambda: seat_words_smoke.after_update(redis, time.time()))
                beaten = writes.step("beat", lambda: beat(redis, local_id))
                if writes.transport is not None:
                    raise writes.transport
                marker = os.environ.get("HIVE_READY_FILE")
                if beaten and marker and not master_services.pending(os.environ):
                    Path(marker).touch()
                if local_id in CONFIG_READS:
                    writes.settle("config", CONFIG_READS.pop(local_id))
                # Important operator order. Do not change. Nothing of ours may stop a login renewal while it runs: a key
                # sent twice makes Claude revoke the whole login.
                renewing = master_login_recovery.running(*recovery)
                if not renewing and not _launching() and _moved(loaded) and not (_unit_renewed() and _launching()):
                    return
                now = time.monotonic()
                if beaten or HEARTBEAT_WRITTEN.get():
                    deadline = now + reconnect
                _check_deadline(deadline, now, redis, waiter, stop)
                elapsed = now - started
                remaining = deadline - now
                delay = min(remaining, max(0, BEAT_SECONDS - max(WAKE_SLACK_S, elapsed)))
                timeout = min(remaining, max(delay, BEAT_SECONDS - elapsed - WAKE_SLACK_S / 2))
                writes.step(
                    "timer",
                    lambda: scheduled_wait(delay, timeout=timeout),
                    RecoveryWait(stop, min(deadline, started + BEAT_SECONDS)),
                )
                if writes.transport is not None:
                    raise writes.transport
                writes.publish(redis, local_id)
                if beaten:
                    failures = 0
        except lost() as exc:
            stop.set()
            reopen(exc)
            _back_off(exc, failures)
            failures += 1
        finally:
            stop.set()


def _launching() -> bool:
    from scripts.hive import starts

    return dispatch.busy() or starts.busy()


def _moved(loaded: str) -> bool:
    """Say on stderr and return True when the checkout this hive loaded its code from now sits at another revision."""
    current = revision(ROOT)
    if not current or current == loaded:
        return False
    print(
        f"the hive {os.getpid()} restarts on the new code: the checkout moved from {loaded} to {current}",
        file=sys.stderr,
    )
    return True


def _unit_renewed() -> bool:
    """Run the checkout's own hive install where this machine has the unit, and return whether it was run."""
    if not (Path.home() / ".config" / "systemd" / "user" / UNIT).exists():
        return False
    argv = [sys.executable, "-m", "scripts.entry", "hive", "install"]
    try:
        done = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=60)
        failed = done.stderr.strip()[-300:] or f"exit code {done.returncode}" if done.returncode else ""
    except (OSError, subprocess.SubprocessError) as exc:
        failed = str(exc)
    if failed:
        print(f"hive unit not renewed: {failed}", file=sys.stderr)
    return True


def _keep_helpers(helpers: dict, args: tuple) -> None:
    for target in (publish_headroom, publish_herdr_stats):
        if target not in helpers or not helpers[target].is_alive():
            helpers[target] = threading.Thread(target=target, args=args, daemon=True)
            helpers[target].start()


def _back_off(exc: Exception, failures: int) -> None:
    delay = min(_reconnect_seconds(), RETRY_SECONDS[min(failures, len(RETRY_SECONDS) - 1)])
    print(f"hive store connection lost ({type(exc).__name__}: {exc}); reconnecting in {delay}s", file=sys.stderr)
    time.sleep(delay)


def clients(source: "StoreClient") -> tuple["StoreClient", "StoreClient"]:
    """Two clients of the swarm's records that share nothing already read, so a loop that starts again opens them anew."""
    from scripts.inbox.record_client import StoreClient

    return StoreClient(source.opens), StoreClient(source.opens)


def unit(binary: str) -> str:
    return (
        "[Unit]\nDescription=agentihooks hive heartbeat\n\n"
        "[Service]\nType=simple\n"
        f"Environment={json.dumps('PATH=' + dependency_environment.service_path(binary).replace('%', '%%'))}\n"
        "EnvironmentFile=-%h/.agentihooks/.env\n"
        "EnvironmentFile=-%h/.agentihooks/hive.env\n"
        "EnvironmentFile=-%h/.agentihooks/root-bus/bus.env\n"
        f'ExecStart="{binary}" hive run\n'
        "KillMode=process\nTimeoutStopSec=90\nRestart=always\nRestartSec=5\n\n"
        "[Install]\nWantedBy=default.target\n"
    )


def install(
    binary: str | None = None,
    unit_dir: Path | None = None,
    run: Callable[..., "subprocess.CompletedProcess[str]"] = subprocess.run,
) -> bool:
    from scripts.swarm import timer

    binary = binary or shutil.which("agentihooks")
    if not binary:
        raise registry.HiveError("agentihooks executable not found")
    unit_dir = unit_dir or Path.home() / ".config" / "systemd" / "user"
    if refusal := timer.worktree_run(unit_dir, "hive units"):
        print(refusal, file=sys.stderr)
        return False
    unit_dir.mkdir(parents=True, exist_ok=True)
    writer = "agentihooks-ledger-writer.service"
    units = {UNIT: unit(binary), writer: timer.units(binary)[writer]}
    changed = False
    for name, text in units.items():
        path = unit_dir / name
        if not path.exists() or path.read_text() != text:
            path.write_text(text)
            changed = True
    if changed:
        run(["systemctl", "--user", "daemon-reload"], capture_output=True, text=True, timeout=30, check=True)
    results = [
        run(["systemctl", "--user", "enable", "--now", name], capture_output=True, text=True, timeout=30)
        for name in units
    ]
    return all(result.returncode == 0 for result in results)


def restart(run: Callable[..., "subprocess.CompletedProcess[str]"] = subprocess.run) -> bool:
    """Restart the hive user service so it loads its env files again."""
    result = run(["systemctl", "--user", "restart", UNIT], capture_output=True, text=True, timeout=30)
    return result.returncode == 0


def _reading(five: balancer.QuotaWindow, week: balancer.QuotaWindow, observed_at: float | None) -> dict:
    return {
        "five_hour": {"used": five.used, "resets_at": five.resets_at},
        "seven_day": {"used": week.used, "resets_at": week.resets_at},
        "observed_at": observed_at,
    }


def _claude_snapshots(observed: dict) -> None:
    from hooks.context import quota_usage

    live = account_sessions.live_sessions()
    for session, info in broadcast._load_sessions().items():
        account = live.get(info.get("pid"))
        if account is None:
            continue
        try:
            data = json.loads(quota_usage._snapshot_path(session).read_text())
            if data.get("strayed"):
                continue
            at = float(data["updated_at"])
            windows = data["rate_limits"]
            five = windows.get("five_hour", {})
            week = windows.get("seven_day", {})
            result = balancer.ProbeResult(
                account,
                "allowed",
                "UNKNOWN",
                None,
                balancer.QuotaWindow(five.get("used_percentage"), five.get("resets_at")),
                balancer.QuotaWindow(week.get("used_percentage"), week.get("resets_at")),
            )
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if at > observed.get(account, (0, None))[0]:
            observed[account] = (at, result)


_CLAUDE_STATUS: tuple[tuple[Path, int, int, int], bool, float | None] | None = None


def claude_signed_in() -> bool:
    global _CLAUDE_STATUS
    login = claude_home() / ".credentials.json"
    try:
        metadata = login.stat()
    except OSError:
        _CLAUDE_STATUS = None
        return False
    identity = (login, metadata.st_mtime_ns, metadata.st_size, metadata.st_ino)
    if _CLAUDE_STATUS is not None:
        previous, signed_in, retry_at = _CLAUDE_STATUS
        if previous == identity and (retry_at is None or time.monotonic() < retry_at):
            return signed_in
    signed_in, answered = False, False
    try:
        result = subprocess.run(["claude", "auth", "status", "--json"], capture_output=True, text=True, timeout=5)
        status = json.loads(result.stdout)
        if isinstance(status, dict):
            logged_in = status.get("loggedIn")
            answered = (result.returncode == 0 and isinstance(logged_in, bool)) or (
                result.returncode == 1 and logged_in is False
            )
            signed_in = result.returncode == 0 and logged_in is True and status.get("authMethod") == "claude.ai"
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    _CLAUDE_STATUS = (identity, signed_in, None if answered else time.monotonic() + 600)
    return signed_in


def _subscriptions(environ: Mapping[str, str], counts: dict, now: float) -> tuple[list, dict]:
    observed = {result.account: (at, result) for at, result in balancer.cached_observations(environ=environ)}
    _claude_snapshots(observed)
    claude = {credential.account for credential in balancer.discover_credentials(environ)}
    claude.update(_native_accounts(environ, observed))
    claude.update(counts["claude"])
    claude.discard(account_sessions.API_ACCOUNT)
    if claude_signed_in():
        claude.add(account_sessions.UNROUTED)
    slots, quota = [], {}
    for account in sorted(claude):
        at, result = observed.get(account, (None, None))
        cap = balancer.account_cap(result, now, environ=environ) if result and session_bands.fresh(at, now) else None
        kind = "interactive" if account == account_sessions.UNROUTED else "subscription"
        slots.append({"harness": "claude", "account": account, "kind": kind, "cap": cap or 0})
        quota[f"claude:{account}"] = (
            _reading(result.five_hour, result.seven_day, at)
            if result
            else _reading(balancer.QuotaWindow(), balancer.QuotaWindow(), None)
        )
        if result and balancer.refused(result):
            quota[f"claude:{account}"]["refused"] = True
    pool = codex_router.routed(
        [
            account
            for account in codex_router.accounts(environ)
            if account.signed_in and not codex_router.refusal(account, environ)
        ],
        environ,
    )
    readings = codex_router.quotas(pool, environ)
    for account in pool:
        reading = readings.get(account.name)
        cap = codex_router.account_cap(reading, now)
        slots.append(
            {
                "harness": "codex",
                "account": account.name,
                "kind": "subscription" if account.is_token else "interactive",
                "cap": cap or 0,
            }
        )
        quota[f"codex:{account.name}"] = (
            _reading(reading.five_hour, reading.seven_day, reading.observed_at)
            if reading
            else _reading(balancer.QuotaWindow(), balancer.QuotaWindow(), None)
        )
        if reading and reading.expired:
            quota[f"codex:{account.name}"]["expired"] = True
    return slots, quota


def _native_accounts(environ, observed: dict) -> set[str]:
    from hooks.context import quota_usage
    from scripts.routing import master_account

    accounts = {account for account in master_claude_login.logins().values() if account}
    declared = master_account.load(environ).get("claude")
    if declared:
        accounts.add(declared.slug)
    for account in accounts:
        snapshot = quota_usage.latest_snapshot(account)
        if not snapshot:
            continue
        at, windows = snapshot
        if at <= observed.get(account, (0, None))[0]:
            continue
        five, week = windows.get("five_hour") or {}, windows.get("seven_day") or {}
        observed[account] = (
            at,
            balancer.ProbeResult(
                account,
                "allowed",
                "UNKNOWN",
                None,
                balancer.QuotaWindow(five.get("used_percentage"), five.get("resets_at")),
                balancer.QuotaWindow(week.get("used_percentage"), week.get("resets_at")),
            ),
        )
    return accounts


def repositories() -> list[str]:
    checkouts = _checkouts()
    identities = {origin(path) for path in checkouts} - {""}
    return sorted(identities | {str(path) for path in checkouts})


def local_checkout(repo: str) -> str:
    matches = sorted(str(path) for path in _checkouts() if origin(path) == repo)
    return matches[0] if matches else repo


def carry_lab(environ: Mapping[str, str]) -> list[Path]:
    """Give each hive checkout whose origin the lab remote serves the lab remote; return the checkouts that carry it."""
    return [path for path in _checkouts() if _carried(path, environ)]


def _carried(path: Path, environ: Mapping[str, str]) -> bool:
    """Give one checkout the lab remote; a git that fails or hangs there leaves it without one and is said on stderr."""
    try:
        return checkout.carry(checkout.at(path), environ)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"hive: the lab remote was not set in {path}: {exc}", file=sys.stderr)
        return False


def checkout_root() -> Path:
    return Path(os.environ.get("HIVE_REPO_ROOT") or Path.home() / "dev").expanduser()


def _checkouts() -> list[Path]:
    root = checkout_root()
    if not root.is_dir():
        return []
    candidates = list(root.iterdir())
    nested = [
        child
        for parent in candidates
        if parent.is_dir() and not (parent / ".git").exists()
        for child in parent.iterdir()
    ]
    return [path for path in candidates + nested if (path / ".git").exists()]


def origin(checkout: Path) -> str:
    """The checkout's origin remote as a lowercase host/owner/name, the name a hosted swarm gives its repo."""
    try:
        found = ORIGIN.search((common_gitdir(checkout) / "config").read_text())
    except OSError:
        return ""
    return identity(found.group(1).strip()) if found else ""


def identity(address: str) -> str:
    remote = REMOTE.fullmatch(address)
    return f"{remote.group(1)}/{remote.group(2)}".lower() if remote else ""


def common_gitdir(checkout: Path) -> Path:
    git = checkout / ".git"
    if git.is_file():
        git = checkout / git.read_text().removeprefix("gitdir:").strip()
        if (git / "commondir").is_file():
            git = git / (git / "commondir").read_text().strip()
    return git


def observe(processes: dict[str, dict[int, str]] | None = None) -> dict:
    from collections import Counter

    environ = os.environ
    now = time.time()
    if processes is None:
        counts = {
            "claude": account_sessions.sessions_by_account(local=True),
            "codex": account_sessions.codex_sessions_by_account(local=True),
        }
    else:
        counts = {harness: dict(Counter(found.values())) for harness, found in processes.items()}
    slots, quota = _subscriptions(environ, counts, now)
    for source in (claude_api.ClaudeApiSource(counts["claude"]), codex_api.CodexApiSource(counts["codex"])):
        for slot in source.slots(environ, now):
            slots.append(
                {
                    "harness": slot.harness,
                    "account": slot.account,
                    "kind": slot.kind,
                    "cap": slot.cap,
                    "provider": slot.provider,
                }
            )
    interactive = {
        harness: next(
            (slot["account"] for slot in slots if slot["harness"] == harness and slot["kind"] == "interactive"), ""
        )
        for harness in counts
    }
    sessions = {
        f"{slot['harness']}:{slot['account']}": counts[slot["harness"]].get(slot["account"], 0) for slot in slots
    }
    from scripts.routing import reservation

    for slot in slots:
        count = reservation.interactive_sessions(slot["harness"], slot["account"])
        if count:
            sessions[f"interactive:{slot['harness']}:{slot['account']}"] = count
    return {"slots": slots, "interactive": interactive, "repos": repositories(), "sessions": sessions, "quota": quota}


def _process_account(processes: dict[str, dict[int, str]], harness: str, pid: int, account: str) -> str | None:
    """The process's own spelling of the agent's account, when the process runs on that account under either."""
    from scripts.routing.slots import account_key

    running = processes.get(harness, {}).get(pid)
    return running if running is not None and account_key(running) == account_key(account) else None


def _executions(redis: "StoreClient", local_id: str, processes: dict[str, dict[int, str]]) -> dict[str, list[str]]:
    from scripts.hive import pod_owner
    from scripts.swarm import live_binding
    from scripts.swarm.store import RedisStore
    from scripts.swarm_v2.registry import CLOSED, decode
    from scripts.terminate_agent import sessions

    store = RedisStore(redis)
    local = sessions()
    found: dict[str, list[str]] = {}
    counted: set[tuple[str, int]] = set()
    for swarm in store.slugs():
        agents = {agent.execution_id: agent for agent in store.agents(swarm) if not pod_owner.named_other(agent.member)}
        for raw in redis.hvals(store.key(swarm, "fleet-sessions")):
            record = decode(raw)
            agent = agents.get(record.execution_id)
            if record.state == CLOSED or agent is None or (agent.hive or record.scope.host) != local_id:
                continue
            identity = record.harness, record.pid
            if identity in counted or record.generation != agent.generation:
                continue
            account = _process_account(processes, record.harness, record.pid, agent.account)
            if account is None:
                continue
            counted.add(identity)
            found.setdefault(f"{record.harness}:{account}", []).append(record.execution_id)
        for agent in agents.values():
            if not agent.execution_id or (agent.hive or agent.runtime_target.get("host_id")) != local_id:
                continue
            session = live_binding.bound_session(agent, local)
            if session is None or session.target != agent.harness:
                continue
            identity = session.target, session.process.pid
            account = _process_account(processes, session.target, session.process.pid, agent.account)
            if identity in counted or account is None:
                continue
            counted.add(identity)
            found.setdefault(f"{agent.harness}:{account}", []).append(agent.execution_id)
    return _standalone_executions(processes, local_id, counted, found)


def _standalone_executions(
    processes: dict[str, dict[int, str]], local_id: str, counted: set[tuple[str, int]], found: dict[str, list[str]]
) -> dict[str, list[str]]:
    from scripts.hive.account_slots import ADMITTED_EXECUTION, ADMITTED_HIVE
    from scripts.terminate_agent import agent_environ

    for harness, local_processes in processes.items():
        for pid, account in local_processes.items():
            if (harness, pid) in counted:
                continue
            machine, execution = agent_environ(pid, (ADMITTED_HIVE, ADMITTED_EXECUTION))
            if machine == local_id and execution:
                observed = found.setdefault(f"{harness}:{account}", [])
                if execution not in observed:
                    observed.append(execution)
    return found


def _pane_ids(herdr: "HerdrRuntime") -> list[str] | None:
    try:
        return [pane["pane_id"] for pane in herdr.herdr(["pane", "list"])["panes"]]
    except (RuntimeError, OSError, subprocess.SubprocessError, KeyError, TypeError):
        return None


def execution_report(redis: "StoreClient", local_id: str, herdr: "HerdrRuntime") -> dict:
    from scripts import terminate_agent
    from scripts.swarm import agent_reads, master_start
    from scripts.swarm.store import RedisStore

    store = RedisStore(redis)
    slugs: list[str] = store.slugs()
    listed = {slug: store.agents(slug) for slug in slugs}
    for slug in slugs:
        if master_start.complete(store, slug, listed[slug], herdr, local_id):
            listed[slug] = store.agents(slug)
    records = [(slug, agent) for slug in slugs for agent in listed[slug] if agent.execution_id]
    with terminate_agent.one_scan(), agent_reads.one_listing():
        return _reported(redis, local_id, herdr, records)


def _reported(
    redis: "StoreClient", local_id: str, herdr: "HerdrRuntime", records: "list[tuple[str, AgentRecord]]"
) -> dict[str, Any]:
    from dataclasses import asdict

    from scripts.hive import pod_owner
    from scripts.swarm import downscale_work, live_binding
    from scripts.swarm_v2.runtime.process import local_namespace, started_ms

    report = {"names": sorted(herdr.live_names(others=False)), "panes": {}, "executions": {}}
    report["observed_at"] = int(time.time() * 1000)
    report["started_at"] = started_ms()

    def runs(agent: "AgentRecord") -> bool:
        return pod_owner.runs(redis, local_id, agent.member, lambda: agent.name in report["names"])

    placed = [(slug, agent) for slug, agent in records if agent.runtime_target.get("host_id") == local_id]
    hosted = [(slug, agent) for slug, agent in placed if runs(agent)]
    admitted = [
        (slug, agent) for slug, agent in records if not agent.runtime_target and agent.hive == local_id and runs(agent)
    ]
    if admitted:
        bound = live_binding.observed(herdr.bindings([agent for _, agent in admitted]))
        report["admitted"] = {
            agent.execution_id: {
                "generation": agent.generation,
                "pane": asdict(herdr.observe(agent)),
                "binding": bound.get(agent.name),
                **downscale_work.reported(redis, slug, agent),
            }
            for slug, agent in admitted
        }
    if not hosted:
        return report
    report["process_namespace"] = local_namespace()
    report["pane_ids"] = _pane_ids(herdr)
    facts = live_binding.observed(herdr.bindings([agent for _, agent in hosted]))
    report["panes"] = herdr.conversations() or {}
    for slug, agent in hosted:
        report["executions"][agent.execution_id] = {
            "slug": slug,
            "name": agent.name,
            "generation": agent.generation,
            "reported": herdr.reported(agent),
            "binding": facts.get(agent.name),
            "pane": asdict(herdr.observe(agent)),
            **downscale_work.reported(redis, slug, agent),
        }
    return report


def close_dead_tabs(live: set[str], redis: Any) -> list[str]:
    from scripts import herdr_gc, herdr_host

    environ = dict(os.environ)
    if not herdr_host.binary() or not herdr_host.server_running(environ):
        return []
    try:
        now_ms, herdr = int(time.time() * 1000), herdr_gc.Herdr(environ)
        return herdr_gc.close_dead_tabs(environ, now_ms, herdr, live, recorded_panes(redis))
    except herdr_gc.READ_ERRORS:
        return []


def recorded_panes(redis: Any) -> frozenset[str]:
    """The herdr pane ids recorded on every unfinished swarm agent, the panes a reboot resume reopens its agent in."""
    from scripts.swarm.execution import TERMINAL_STATES
    from scripts.swarm.store import RedisStore

    store = RedisStore(redis)
    held: set[str] = set()
    slugs: list[str] = store.slugs()
    for slug in slugs:
        agents = store.execution_registry.agents(slug)
        held.update(agent.pane_id for agent in agents if agent.pane_id and agent.state not in TERMINAL_STATES)
    return frozenset(held)
