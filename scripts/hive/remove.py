"""agentihooks hive remove: drain a hive, stop its host services, then delete it from the store, herdr, OpenBao and
antoncore."""

import json
import re
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from scripts import openbao_kv
from scripts.hive import (
    auth,
    bus_revocations,
    create,
    create_github,
    create_render,
    join_report,
    machine,
    master_notice,
    member_swarms,
    nats_grant,
    pod_identity,
    registry,
    reports,
)
from scripts.hive.drain_repeat import Repeats
from scripts.hive.handoff_order import ORDER, ROLL, SENDER, is_drain_order
from scripts.hive.purge import FINISHED, forget, hosted, on_hive
from scripts.hive.purge import keys as _keys
from scripts.hive.purge import recorded as _recorded
from scripts.swarm import operator_grace

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient
    from scripts.inbox.store import InboxStore
    from scripts.swarm.store import AgentRecord, RedisStore

T = TypeVar("T")
POLL_S = 15
RECOVERY_S = 180
SAME_POD_MS = 5_000
WITHDRAWN = "hive {hive} stopped draining for its release, so its hand off order no longer applies"
REMOVED = "hive {hive} was removed, so its hand off order no longer applies"
RECOVERY = """## Intent
Continue task {task}; hive {hive} stopped for a release while {name} still worked it.

## Done
unknown: {name} left no handoff document within {wait} seconds of its handoff order; its task folder records its steps and evidence.

## Stopped at
Hive {hive} stopped with {name} still running.{pushed}

## Decisions and promises
unknown: none recorded outside the task folder and the ledger.

## Next
Read the task folder {folder} (steering.md, progress.md, proof.md) and the ledger task {task}, then continue the task.

## Read first
{folder}/progress.md

<!-- handoff complete -->
"""
PREFIXED = "agentihooks-hive-{label}"
MANIFESTS = (
    "k8s/argocd/apps/{release}.yaml",
    "k8s/manifests/{release}/",
    "k8s/values-overlays/{release}/",
)
NO_SIGNER = f"{nats_grant.SIGNER_ENV} names no hub signer record, so no member swarms entry to unlist"
MEMBER_ID = bus_revocations.MEMBER_ID
TREE = 'if .truncated then error("the tree listing is truncated") else .tree[] | select(.type == "blob") | .path end'
STOP_UNITS = (
    'for unit in {units}; do if test -f "$HOME/.config/systemd/user/$unit"; then '
    'systemctl --user disable --now "$unit" || exit 1; echo "$unit"; fi; done'
)


@dataclass(frozen=True)
class Plan:
    hive: str
    label: str
    bao_path: str
    repo: str = create.Options.repo
    base: str = create.Options.base
    wait_s: int = 3600
    merge_s: int = create.Options.timeout_s
    signer: "nats_grant.Signer | None" = None
    dry_run: bool = False
    signer_path: str | None = None
    sync: str | None = None
    made_as: str = ""

    @property
    def release(self) -> str:
        """The name the hive's manifests and create state carry, which its label no longer tells once it has a code."""
        return self.made_as or self.label


class TaskLedger(Protocol):
    """The ledger reads and writes hive remove needs to reopen a released task."""

    def task(self, slug: str, task_id: str) -> dict[str, Any] | None: ...

    def update_task(self, slug: str, task_id: str, fields: dict[str, str], *, if_state: tuple[str, ...]) -> object: ...


def ledger_client() -> TaskLedger:
    """The ledger client hive remove reopens released tasks through."""
    from scripts.swarm.ledger_client import LedgerClient

    return LedgerClient()


def process_namespace() -> str:
    """The boot and process namespace this pod's agents record when they launch."""
    from scripts.swarm_v2.runtime.process import local_namespace

    return local_namespace()


def pod_started() -> int:
    """When this pod started, the time its hive reports carry."""
    from scripts.swarm_v2.runtime.process import started_ms

    return started_ms()


def wip_push(path: Path) -> str:
    """Pushes the worktree's committed and uncommitted work to a wip branch on origin and names that branch."""
    from hooks.lifecycle import act

    return act.snapshot(path)


def unreported(line: str) -> None:
    """Drop a finished step's line, for a caller that reads only what remove returns."""


@dataclass(frozen=True)
class Host:
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    wall: Callable[[], float] = time.time
    known_hosts: Path = field(default_factory=lambda: Path.home() / ".ssh" / "known_hosts")
    home: Path = field(default_factory=registry.home)
    ledger: Callable[[], TaskLedger] = ledger_client
    namespace: Callable[[], str] = process_namespace
    worktrees: Path = field(default_factory=lambda: Path.home() / "dev" / "worktrees")
    rescue: Callable[[Path], str] = wip_push
    started: Callable[[], int] = pod_started
    out: Callable[[str], None] = unreported


@dataclass(frozen=True)
class Leaving:
    """The member a drain stops while another live member keeps its hive open."""

    member: str
    namespace: str
    since_ms: int
    started_ms: int


def resolve(redis: "StoreClient", given: str) -> tuple[str, str]:
    if name := (auth.member(redis, given) or {}).get("name"):
        return _sole(redis, given, name), name
    if member := machine.named_member(redis, given):
        name = str((auth.member(redis, member) or {}).get("name") or given)
        return _sole(redis, member, name), name
    if unsent := bus_revocations.unsent(redis, given):
        return unsent[0], bus_revocations.name_of(redis, unsent[0]) or given
    if registry.show(redis, given) is not None or MEMBER_ID.fullmatch(given):
        raise auth.HiveError(f"hive {given} holds no member record to name it; pass --label")
    return given, given


def _sole(redis: "StoreClient", hive: str, name: str) -> str:
    for other, found in auth.members(redis).items():
        if other != hive and found["name"] == name:
            raise auth.HiveError(
                f"hive {hive} is named {name}, a name hive {other} also holds, so its herdr machine "
                "could be the other hive's; pass --label"
            )
    return hive


def drain(store: "RedisStore", plan: Plan, host: Host) -> list[str]:
    from scripts.inbox.store import InboxStore

    if plan.dry_run:
        names = ", ".join(agent.name for _, agent in hosted(store, plan.hive)) or "no agents"
        return [f"would stop placement on {plan.hive} and wait up to {plan.wait_s} seconds for {names} to hand off"]
    if registry.show(store.redis, plan.hive) is not None:
        deadline_at = int((host.wall() + plan.wait_s) * 1000)
        drained = registry.update(
            store.redis,
            plan.hive,
            ["draining=yes"],
            drain=registry.Drain(registry.drain_owner(), "hive remove", deadline_at),
        )
        master_notice.drained(store, plan.hive, drained)
    inbox = InboxStore(store.redis)
    ordered: dict[tuple[str, str], str] = {}
    repeats = Repeats()
    seen: dict[tuple[str, str], "AgentRecord"] = {}
    deadline = host.clock() + plan.wait_s
    while remaining := hosted(store, plan.hive):
        seen.update(((slug, agent.name), agent) for slug, agent in remaining)
        _order(inbox, ordered, remaining, ORDER, plan.hive)
        repeats.run(inbox, ordered, _undocumented(store, remaining), ORDER, plan.hive, host.clock())
        if host.clock() >= deadline:
            break
        host.sleep(POLL_S)
    _withdraw(inbox, ordered, REMOVED.format(hive=plan.hive))
    _withdraw(inbox, repeats.sent, REMOVED.format(hive=plan.hive))
    handed = sorted(name for (slug, name), agent in seen.items() if agent.task and _handed(store, slug, agent))
    released, retired = release(store, plan.hive, host)
    lines = [
        f"drained {plan.hive}: {len(ordered)} agents ordered to hand off; "
        f"{len(handed)} handed off: {', '.join(handed) or 'none'}; "
        f"{len(released)} claims released: {', '.join(released) or 'none'}; "
        f"{len(retired)} agents retired: {', '.join(retired) or 'none'}"
    ]
    if remaining:
        names = ", ".join(sorted(agent.name for _, agent in remaining))
        lines.append(f"{names} still ran after {plan.wait_s} seconds and were retired")
    return lines


def release(
    store: "RedisStore",
    hive: str,
    host: Host,
    *,
    settled: list[tuple[str, "AgentRecord"]] | None = None,
) -> tuple[list[str], list[str]]:
    """Release unfinished hive agents; settled selects a draining member whose claims release even with handoffs."""
    released: list[str] = []
    retired: list[str] = []
    ledger = host.ledger()
    for slug, agent in on_hive(store, hive) if settled is None else settled:
        if agent.state == FINISHED:
            continue
        if agent.task and (settled is not None or not _handed(store, slug, agent)):
            if _release_claim(store, ledger, slug, agent):
                released.append(agent.task)
        if not store.drop_agent(slug, agent.name):
            raise auth.HiveError(f"{agent.name} on hive {hive} kept its record; run remove again")
        retired.append(agent.name)
    return sorted(released), sorted(retired)


def _release_claim(store: "RedisStore", ledger: TaskLedger, slug: str, agent: "AgentRecord") -> bool:
    """Refund and release the claim ``agent`` holds and reopen its ledger task; return whether it held either."""
    row = ledger.task(slug, agent.task) or {}
    reopen = row.get("state") in ("claimed", "pr") and row.get("claimed_by") == agent.name
    holder: str | None = store.claimant(slug, agent.task)
    held = holder == agent.name
    if reopen or held:
        store.refund_held_claim(slug, agent.task, agent.name, store.claim_generation(slug, agent.task))
    store.release(slug, agent.task, agent.name)
    if reopen:
        ledger.update_task(slug, agent.task, {"state": "open", "claimed_by": ""}, if_state=("claimed", "pr"))
    return reopen or held


def _order(
    inbox: "InboxStore",
    ordered: dict[tuple[str, str], str],
    remaining: list[tuple[str, "AgentRecord"]],
    text: str,
    hive: str,
) -> None:
    for slug, agent in remaining:
        if (slug, agent.name) in ordered:
            continue
        held = next((item for item in inbox.open_mail(agent.name) if is_drain_order(item)), None)
        found = held or inbox.send(SENDER, agent.name, text.format(hive=hive, slug=slug))
        ordered[(slug, agent.name)] = found.id


def settle(store: "RedisStore", hive: str, wait_s: int, host: Host, member: str = "") -> str:
    """Drains hive, or only member while another live member of the hive takes its new agents. A front door another
    master can stand in for gets no order when the whole hive drains, only a recovery handoff. Recovery starts
    RECOVERY_S before the wait ends, once the agents had at least RECOVERY_S, or the whole of a shorter wait. A step
    the store does not answer is tried again until the wait ends, since a drain that fails ends its pod at once."""
    from scripts.inbox.store import InboxStore

    client: Any = store.redis
    end = host.clock() + wait_s
    if _answered(host, end, lambda: registry.show(client, hive)) is None:
        raise auth.HiveError(f"hive {hive} has no record to drain")
    since_ms = int(host.wall() * 1000)
    drain = registry.Drain(registry.drain_owner(), registry.STOPPING, int((host.wall() + wait_s) * 1000))
    own = host.namespace() if member else ""
    leaving = None
    if own and _answered(host, end, lambda: registry.leave(client, hive, member, drain)):
        leaving = Leaving(member, own, since_ms, host.started())
    else:
        record = _answered(host, end, lambda: registry.update(client, hive, ["draining=yes"], drain=drain))
        _answered(host, end, lambda: master_notice.drained(store, hive, record))
    inbox, ordered, repeats = InboxStore(client), dict[tuple[str, str], str](), Repeats()
    handoff_s = max(wait_s - RECOVERY_S, min(wait_s, RECOVERY_S))
    deadline = host.clock() + handoff_s

    staying: list[tuple[str, "AgentRecord"]] = []

    def look() -> list[tuple[str, "AgentRecord"]]:
        found = _unhanded(store, client, hive, leaving, int(host.wall() * 1000))
        staying[:] = [] if leaving else _stood_in_for(store, found, int(host.wall() * 1000))
        found = [pair for pair in found if pair not in staying]
        if found:
            waiting = _undocumented(store, found)
            _order(inbox, ordered, waiting, ROLL, hive)
            repeats.run(inbox, ordered, waiting, ROLL, hive, host.clock())
        return found

    while remaining := _answered(host, end, look):
        if host.clock() >= deadline:
            ended = _recover(store, hive, handoff_s, remaining, host)
            break
        host.sleep(POLL_S)
    else:
        ended = f"hive {hive} drained: every agent handed off, {len(ordered)} ordered to hand off"
    if staying:
        _recover(store, hive, handoff_s, staying, host)
        ended += f"; {staying[0][1].name} stays, another master takes its duties once the hive is silent"

    def finish() -> None:
        listed = _sibling_names(client, hive, leaving) if leaving else frozenset[str]()
        selected = [
            (slug, agent)
            for slug, agent in hosted(store, hive)
            if (slug, agent) not in staying and (leaving is None or _runs_on(client, agent, leaving, listed))
        ]
        release(store, hive, host, settled=selected)

    _answered(host, end, finish)
    _answered(host, end, lambda: _withdraw(inbox, ordered, WITHDRAWN.format(hive=hive)))
    _answered(host, end, lambda: _withdraw(inbox, repeats.sent, WITHDRAWN.format(hive=hive)))
    return f"{ended}; only member {member} drained, the hive stays open for its other members" if leaving else ended


def _answered(host: Host, end: float, step: Callable[[], T]) -> T:
    """What ``step`` returns, tried again every POLL_S while the store misses an answer; from ``end`` on its error
    stands."""
    from scripts.events.bus import StateConflict
    from scripts.hive import daemon_failures
    from scripts.inbox.store import InboxError
    from scripts.storage.errors import StoreError
    from scripts.swarm.store import SwarmError

    missed = (*daemon_failures.lost(), StoreError, StateConflict, SwarmError, InboxError)
    while host.clock() < end:
        try:
            return step()
        except missed as exc:
            print(f"hive drain: no answer ({type(exc).__name__}: {exc}); trying again in {POLL_S} s", file=sys.stderr)
            daemon_failures.reopen(exc)
        host.sleep(POLL_S)
    return step()


def _withdraw(inbox: "InboxStore", ordered: dict[tuple[str, str], str], reason: str) -> None:
    worlds = inbox.worlds()
    for item_id in ordered.values():
        for world in worlds:
            world.settle(item_id, SENDER, "cancel", reason)


def _unhanded(
    store: "RedisStore", client: Any, hive: str, leaving: Leaving | None, now_ms: int
) -> list[tuple[str, "AgentRecord"]]:
    """The hive's running agents still to hand off, or that did while the operator talks to them; with leaving, only
    those that run on that member."""
    listed = _sibling_names(client, hive, leaving) if leaving else frozenset[str]()
    return [
        (slug, agent)
        for slug, agent in hosted(store, hive)
        if agent.task
        and _running(client, agent, now_ms)
        and (not _handed(store, slug, agent) or operator_grace.keeps(store, slug, agent, True, now_ms))
        and (leaving is None or _runs_on(client, agent, leaving, listed))
    ]


def _stood_in_for(
    store: "RedisStore", found: list[tuple[str, "AgentRecord"]], now_ms: int
) -> list[tuple[str, "AgentRecord"]]:
    """The front door masters of ``found`` with no handoff yet whose duties another master takes from its own seat."""
    from scripts.swarm_v2 import takeover

    return [
        (slug, agent)
        for slug, agent in _undocumented(store, found)
        if takeover.stands_ready(store, slug, agent, now_ms)
    ]


def _sibling_names(client: Any, hive: str, leaving: Leaving) -> frozenset[str]:
    """The agents another live member of the hive lists in the hive's last report; none when leaving wrote it."""
    report: dict[str, Any] = reports.Reports(client).read(hive) or {}
    if told := reports.pods(report):
        return frozenset(name for pod, part in told.items() if pod != leaving.member for name in part["names"])
    if abs(report.get("started_at", 0) - leaving.started_ms) <= SAME_POD_MS:
        return frozenset()
    return frozenset(report.get("names") or ())


def _runs_on(client: Any, agent: "AgentRecord", leaving: Leaving, listed: frozenset[str]) -> bool:
    """Whether agent runs on leaving: by its recorded process namespace, else by the member of its join report. One
    with neither counts as leaving's unless a sibling lists it or it launched after leaving stopped taking agents. A
    record that names its pod decides first."""
    if named := pod_identity.named({pod_identity.FIELD: agent.member}):
        return named == leaving.member
    if namespace := agent.runtime_target.get("process_namespace"):
        return namespace == leaving.namespace
    if member := join_report.read(client, agent).get("member"):
        return member == leaving.member
    return agent.name not in listed and max(agent.launched_at, agent.started_at) < leaving.since_ms


def _running(client: Any, agent: "AgentRecord", now_ms: int) -> bool:
    """Whether ``agent`` still runs on its hive: its join report for this generation has not ended, it launched under
    one heartbeat ago or at no recorded time and has not reported yet, or it has no execution id and so never reports
    joins."""
    if not agent.execution_id:
        return True
    if report := join_report.read(client, agent):
        return "ended_at" not in report
    launched = max(agent.launched_at, agent.started_at)
    return not launched or now_ms - launched < join_report.HEARTBEAT_MS


def _handed(store: "RedisStore", slug: str, agent: "AgentRecord") -> bool:
    return (store.handoff_envelope(slug, agent.task) or {}).get("agent") == agent.name


def _undocumented(store: "RedisStore", remaining: list[tuple[str, "AgentRecord"]]) -> list[tuple[str, "AgentRecord"]]:
    """The agents of ``remaining`` without an accepted handoff; the others are masters the operator still talks to."""
    return [(slug, agent) for slug, agent in remaining if not _handed(store, slug, agent)]


def _recover(
    store: "RedisStore", hive: str, wait_s: int, remaining: list[tuple[str, "AgentRecord"]], host: Host
) -> str:
    from scripts.handoff import envelope, transfers
    from scripts.swarm_ledger.ledger_workspace import folder

    at, end = int(host.wall() * 1000), host.clock() + (RECOVERY_S if wait_s > RECOVERY_S else POLL_S)
    left = _answered(host, end, lambda: _undocumented(store, remaining))
    if not left:
        return f"hive {hive} stops after {wait_s} seconds; the operator still talked to a master that had handed off"
    for slug, agent in left:
        text = RECOVERY.format(
            name=agent.name,
            task=agent.task,
            hive=hive,
            wait=wait_s,
            folder=folder(slug, agent.task),
            pushed=_pushed(agent, host),
        )

        def save(slug: str = slug, agent: "AgentRecord" = agent, text: str = text) -> None:
            built = envelope.build(store, slug, agent, "exit", None, at, run=host.run)
            store.put_handoff(slug, agent.task, text, seat=agent.seat, envelope=envelope.orders_unread(built, agent))

        def note(slug: str = slug, agent: "AgentRecord" = agent, text: str = text) -> None:
            transfers.record(store, slug, agent, "exit", text, at)

        _answered(host, end, save)
        _answered(host, end, note)
    names = ", ".join(agent.name for _, agent in left)
    return (
        f"hive {hive} stops after {wait_s} seconds; {names} did not hand off, "
        "so each got a recovery handoff and its task reopens once the swarm retires it"
    )


def _pushed(agent: "AgentRecord", host: Host) -> str:
    """Pushes each worktree of agent holding unpushed work to a wip branch and names those branches."""
    from hooks.lifecycle import gitstate

    own = re.compile(rf"{re.escape(agent.name.replace('@', '-'))}(?:-\d+)?")
    refs = [
        _rescued(path, host)
        for path in sorted(host.worktrees.glob("*/*"))
        if own.fullmatch(path.name)
        and (state := gitstate.inspect(path, host.wall())) is not None
        and (state.dirty or state.unpushed)
    ]
    return f"\nIts unpushed work: {', '.join(refs)}; continue from there." if refs else ""


def _rescued(path: Path, host: Host) -> str:
    """The wip branch now holding the worktree's work, or why its push failed, so one failure spares the rest."""
    from hooks.lifecycle.act import ActionError

    try:
        return f"pushed to {host.rescue(path)}"
    except (ActionError, OSError, subprocess.TimeoutExpired) as error:
        return f"left in worktree {path} because its push failed ({error})"


def stop_services(redis: "StoreClient", plan: Plan, host: Host) -> list[str]:
    """Stop and disable the hive and scheduler user services over the herdr SSH route of every terminal of the plan's
    hive, one per pod, so a removed hive's host stops reaching the swarm; an unreachable host is named and the later
    steps still run."""
    saved = machine.targets(host.run)
    pods = any(machine.pod_hive(label) == plan.label for label in saved)
    own = machine.carried([*registry.hives(redis), *auth.members(redis).values()]) if pods else set[str]()
    targets = [
        saved[label]
        for label in sorted(saved)
        if label == plan.label or machine.terminal_hive(label, own) == plan.label
    ]
    if not targets:
        return [f"herdr holds no machine {plan.label}, so there is no SSH route to stop its services on"]
    return [_stop_services_on(target, plan, host) for target in targets]


def _stop_services_on(target: str, plan: Plan, host: Host) -> str:
    from scripts.hive.daemon import UNIT
    from scripts.scheduler.service import UNIT as SCHEDULER

    if plan.dry_run:
        return f"would stop and disable {UNIT} and {SCHEDULER} where installed on {target}"
    argv = ["ssh", "-o", "BatchMode=yes", target, STOP_UNITS.format(units=f"{UNIT} {SCHEDULER}")]
    try:
        answer = machine.run_checked(host.run, argv, None, machine.SSH_TIMEOUT_S)
    except auth.HiveError as error:
        return (
            f"could not stop the services on {target} ({error}); stop and disable {UNIT} and {SCHEDULER} there by hand"
        )
    stopped = [line for line in answer.splitlines() if line in (UNIT, SCHEDULER)]
    if not stopped:
        return f"{target} has no agentihooks user service to stop"
    return f"stopped and disabled {', '.join(stopped)} on {target}"


def revoke(
    redis: "StoreClient",
    hive: str,
    signer: "nats_grant.Signer | None" = None,
    dry_run: bool = False,
    bao: openbao_kv.OpenBao | None = None,
) -> list[str]:
    gone = f"{hive} holds no member credential"
    if dry_run:
        held = auth.member(redis, hive) is not None
        ending = (held and signer is not None) or bus_revocations.unsent(redis, hive)
        bus = [f"would revoke the NATS credential of {hive}"] if ending else []
        return [*bus, f"would revoke member {hive}" if held else gone]
    try:
        done, found = nats_grant.retire(redis, signer, hive, lambda: auth.revoke(redis, hive, bao))
    except auth.NoMember:
        return [gone]
    return [*done, f"revoked member {hive}" if found else gone]


def unlist(store: "RedisStore | None", bao: openbao_kv.OpenBao | None, plan: Plan, host: Host) -> list[str]:
    """Drop the plan's hive from the hub signer record's member swarms, naming what it found."""
    if plan.signer_path is None:
        return [NO_SIGNER]
    if plan.dry_run:
        return [f"would unlist {plan.hive} from the hub signer record {plan.signer_path}"]
    if bao is None:
        raise auth.HiveError(f"no OpenBao client to unlist {plan.hive} from {plan.signer_path}")
    if member_swarms.unassign(bao, plan.signer_path, plan.hive):
        return [
            f"unlisted {plan.hive} from the hub signer record {plan.signer_path}",
            *member_swarms.sync(plan.sync, host.run),
        ]
    return [f"the hub signer record {plan.signer_path} lists no member swarms for {plan.hive}"]


def unregister(redis: "StoreClient", plan: Plan, home: Path) -> list[str]:
    nodes = sorted(node for node, name in redis.hgetall(machine.MACHINES).items() if name == plan.label)
    state = home / create.STATE_FILE
    created = _created(state) == plan.release
    if plan.dry_run:
        held = redis.exists(*_keys(redis, plan.hive)) + _recorded(redis, plan.hive)
        lines = [f"would delete {held} registry records of {plan.hive}"]
    else:
        machine.removal(redis, plan.label, "hive removed")
        lines = forget(redis, plan.hive)
        if nodes:
            redis.hdel(machine.MACHINES, *nodes)
        if created:
            state.unlink()
    verb = "would release" if plan.dry_run else "released"
    lines += [f"{verb} the hive name {plan.label} of node {node}" for node in nodes]
    if created:
        lines.append(f"{'would delete' if plan.dry_run else 'deleted'} the hive create state of {plan.label}")
    return lines


def _created(state: Path) -> str | None:
    try:
        return json.loads(state.read_text()).get("name")
    except (OSError, ValueError, AttributeError):
        return None


def unbank(bao: openbao_kv.OpenBao | None, path: str, dry_run: bool = False) -> list[str]:
    if dry_run:
        return [f"would delete OpenBao {openbao_kv.MOUNT}/{path}"]
    try:
        openbao_kv.delete(bao, path)
    except openbao_kv.OpenBaoError as exc:
        raise auth.HiveError(str(exc)) from None
    return [f"deleted OpenBao {openbao_kv.MOUNT}/{path}"]


def unmanifest(
    plan: Plan,
    run: create_github.Run,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> list[str]:
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", plan.release):
        raise auth.HiveError("hive removal requires a whole valid release name")
    template = create_github.read(run, plan.repo, create_render.TEMPLATE_PATH, plan.base)
    written = create_render.paths(template, plan.release)
    owned = [
        pattern.format(release=release)
        for release in (plan.release, PREFIXED.format(label=plan.release))
        for pattern in MANIFESTS
    ]
    tree = create_github.gh(run, ["api", f"repos/{plan.repo}/git/trees/{plan.base}?recursive=1", "--jq", TREE])
    paths = [
        path
        for path in tree.splitlines()
        if path in written or any(path == own or own.endswith("/") and path.startswith(own) for own in owned)
    ]
    if not paths:
        return [f"{plan.repo} {plan.base} holds no manifests of hive {plan.label}"]
    listed = ", ".join(paths)
    if plan.dry_run:
        return [
            f"would open a pull request into {plan.repo} {plan.base} deleting {listed} and merge it once its checks pass"
        ]
    message = f"Remove worker hive {plan.label}\n\nOpened by agentihooks hive remove."
    url = create_github.open_pr(run, plan.repo, plan.base, f"remove-{plan.release}", dict.fromkeys(paths), message)
    if create_github.merge(run, url):
        return [f"opened pull request {url} deleting {listed}; it merges once its checks pass"]
    required = create_github.required_checks(run, plan.repo, plan.base)
    checks = f"pull request {url} checks to pass"
    _until(sleep, clock, plan.merge_s, checks, lambda: create_github.checks_passed(run, url, required, "hive remove"))
    create_github.squash(run, url)
    _until(sleep, clock, plan.merge_s, f"pull request {url} to merge", lambda: _merged(run, url))
    return [f"opened pull request {url} deleting {listed} and merged it"]


def _merged(run: create_github.Run, url: str) -> bool:
    state = create_github.pr_state(run, url)
    if state == "CLOSED":
        raise auth.HiveError(f"pull request {url} was closed without merging; rerun hive remove to open a new one")
    return state == "MERGED"


def _until(
    sleep: Callable[[float], None], clock: Callable[[], float], limit_s: int, what: str, check: Callable[[], bool]
) -> None:
    deadline = clock() + limit_s
    while not check():
        if clock() >= deadline:
            raise auth.HiveError(f"timed out after {limit_s}s waiting for {what}; rerun hive remove to resume")
        sleep(POLL_S)


STEPS = (
    ("drain", lambda store, bao, plan, host: drain(store, plan, host)),
    ("host", lambda store, bao, plan, host: stop_services(store.redis, plan, host)),
    ("member", lambda store, bao, plan, host: revoke(store.redis, plan.hive, plan.signer, plan.dry_run, bao)),
    ("signer", unlist),
    ("herdr", lambda store, bao, plan, host: machine.forget(plan.label, host.known_hosts, host.run, plan.dry_run)),
    ("registry", lambda store, bao, plan, host: unregister(store.redis, plan, host.home)),
    ("manifests", lambda store, bao, plan, host: unmanifest(plan, host.run, host.sleep, host.clock)),
    ("openbao", lambda store, bao, plan, host: unbank(bao, plan.bao_path, plan.dry_run)),
)


def _parts(redis: "StoreClient", plan: Plan) -> list[Plan]:
    """The plan of each masters member the plan's hive has."""
    from scripts.hive import invite

    plans: list[Plan] = []
    for part in (part for part, hive in auth.parts(redis).items() if hive == plan.hive):
        name = str((auth.member(redis, part) or registry.show(redis, part) or {}).get("name") or part)
        made_as = machine.made_as(redis, part, name)
        path = invite.default_path(made_as)
        plans.append(replace(plan, hive=part, label=name, bao_path=path, made_as=made_as if made_as != name else ""))
    return plans


def remove(store: "RedisStore", bao: openbao_kv.OpenBao | None, plan: Plan, host: Host) -> list[str]:
    """Run every step for each masters member of the hive, then for the hive itself, reporting each as it ends."""
    lines: list[str] = []
    for each in (*_parts(store.redis, plan), plan):
        for title, step in STEPS:
            for line in step(store, bao, each, host):
                lines.append(f"{title}: {line}")
                host.out(f"hive remove {each.label}: {title}: {line}")
        if not plan.dry_run:
            auth.link(store.redis, {each.hive: ""})
    if plan.dry_run:
        return [*lines, f"dry run of hive remove {plan.label}: nothing written"]
    return lines
