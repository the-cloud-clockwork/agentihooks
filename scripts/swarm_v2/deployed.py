import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any, cast

from scripts.hive import fold, placement
from scripts.routing import aggregate
from scripts.routing.slots import account_key
from scripts.swarm import local_slots
from scripts.swarm.host_budget import UNKNOWN, Room
from scripts.swarm.probe import ROOT
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.status import readable_hives
from scripts.swarm.store import RedisStore, SwarmError, store_errors
from scripts.swarm_v2 import image_tag, masters, proof_swarm
from scripts.swarm_v2.accounts import AccountCapacity, fleet_held
from scripts.swarm_v2.auth_context import Registration
from scripts.swarm_v2.herdr.capabilities import Qualifier
from scripts.swarm_v2.herdr.endpoints import Clients
from scripts.swarm_v2.herdr.target import DELIVERIES, Router
from scripts.swarm_v2.herdr.viewer import Viewer
from scripts.swarm_v2.kubernetes.adapter import KubernetesRuntime
from scripts.swarm_v2.kubernetes.approved import INDEX, AccountRoute, FleetAccounts, HarnessRoutes, SecretKeys
from scripts.swarm_v2.kubernetes.cleanup import Cleanup
from scripts.swarm_v2.kubernetes.client import ApiRefused, KubeHttp, PodApi, PodClient
from scripts.swarm_v2.kubernetes.completion import Completion
from scripts.swarm_v2.kubernetes.diagnostics import retain as retain_startup
from scripts.swarm_v2.kubernetes.failures import AccountSlot, Recovery, restore_directive
from scripts.swarm_v2.kubernetes.grants import PodGrants, Supervision
from scripts.swarm_v2.kubernetes.pool import WorkerPool
from scripts.swarm_v2.kubernetes.pool import reading as pool_reading
from scripts.swarm_v2.kubernetes.prompts import TerminalPrompts
from scripts.swarm_v2.kubernetes.replacement import Replacements, TaskLedger
from scripts.swarm_v2.kubernetes.runtime import KubernetesTransport
from scripts.swarm_v2.kubernetes.spec import PodSpecRefused, PodTemplate, load_policy
from scripts.swarm_v2.kubernetes.terminal import Exposure, HostKeys, TerminalObjects, TerminalTemplate
from scripts.swarm_v2.kubernetes.terminal_views import TerminalViews
from scripts.swarm_v2.kubernetes.unschedulable import Unschedulable
from scripts.swarm_v2.kubernetes.watch import OWNER_LABEL, CursorExpired, owner_for
from scripts.swarm_v2.launch import DistributedLaunch, LaunchTerms
from scripts.swarm_v2.operator_auth import OPERATOR
from scripts.swarm_v2.quota import QuotaObservations
from scripts.swarm_v2.registry import FleetRegistry
from scripts.swarm_v2.runtime.base import SpawnRequest
from scripts.swarm_v2.runtime.routed import RoutedRuntime, routed
from scripts.swarm_v2.supervision import Budgets

if TYPE_CHECKING:
    from scripts.swarm_v2.auth_context import LaunchAuthority
    from scripts.swarm_v2.control_service import ControlService
    from scripts.swarm_v2.controller import Controller

API_URL_ENV = "AGENTIHOOKS_CONTROL_API_URL"
POLICY_ENV = "AGENTIHOOKS_POD_POLICY_FILE"
IMAGE_TAG_ENV = "AGENTIHOOKS_WORKER_IMAGE_TAG"
PROFILE_ENV = "AGENTIHOOKS_WORKER_PROFILE"
CAP_ENV = "AGENTIHOOKS_LAUNCH_CAP"
PROJECTS_ENV = "AGENTIHOOKS_LAUNCH_PROJECTS"
BRAIN_ENV = "AGENTIHOOKS_LAUNCH_BRAIN"
EXPORTER_ENV = "AGENTIHOOKS_WORKER_EXPORTER"
DEFAULT_EXPORTER = ("python", "-m", "scripts.swarm_v2.session_export")
TERMINAL_ENV = "AGENTIHOOKS_WORKER_TERMINAL"
AGGREGATION_ENV = "AGENTIHOOKS_TERMINAL_AGGREGATION"
REQUIRED = (POLICY_ENV, IMAGE_TAG_ENV, PROFILE_ENV, CAP_ENV, PROJECTS_ENV, BRAIN_ENV)
RESERVATION_MS = 300_000
WORKERS_OFF = (
    "host room off: the Kubernetes runtime is not configured on this deployed controller, "
    "so the worker pool cannot be read and spawns pass"
)
HARNESS = "claude"


from scripts.swarm_v2.checkpoints import runtime as checkpoint_runtime


class WorkerSettingsRefused(SwarmError):
    pass


KUBERNETES_PROOF_ENV = "AGENTIHOOKS_CONTROL_KUBERNETES_PROOF"
SCALED_LANES = (("eng", ("engineer",)), ("ci", ("cicd",)), ("plan", ("planner",)))
NO_HIVE_TAKES_SCALED_LANES = "hive admission room: no live hive takes eng, ci or plan"


def _hive_read_errors() -> tuple[type[BaseException], ...]:
    return (SwarmError, ValueError, KeyError, TypeError, AttributeError, *store_errors())


def kubernetes_proof(slug: str, environ: Mapping[str, str]) -> bool:
    """Whether this is the one proof swarm scripts.swarm.controller.FencedRuntime pins to real Kubernetes worker
    Pods; every other deployed swarm starts its agents on hives and reads their admission room instead."""
    return slug.startswith("proof-") and environ.get(KUBERNETES_PROOF_ENV) == slug


def _unreadable_note(unreadable: dict[str, str]) -> str:
    return "; ".join(f"hive {hive_id} unreadable: {reason}" for hive_id, reason in sorted(unreadable.items()))


def _with_note(reason: str, unreadable: dict[str, str]) -> str:
    return reason if not unreadable else f"{reason}; {_unreadable_note(unreadable)}"


def _root_bound(store: RedisStore, slug: str, hive: dict) -> int:
    """The root (workstation) hive's room, bound by its local slot limit (local_max_agents and the hive's own
    agent cap) less the slots this swarm already holds there; every other hive's room is reported as is. The
    hive's id, never hive_id(), finds the root entry: this controller runs in the cluster, where hive_id() never
    answers root. hive["room"] already has the hive's running agents taken off (scripts.hive.admission.capped),
    so the local limit is read against the swarm's own local_max_agents, never against that already-net room, or
    the running agents would be subtracted a second time."""
    if hive["id"] != ROOT:
        return cast(int, hive["room"])
    limit = local_slots.maximum(store, slug, store.config(slug).local_max_agents)
    _, held = local_slots.occupancy(store, ROOT)
    free = max(0, limit - held)
    return max(0, min(cast(int, hive["room"]), free))


def _hive_pool_room(store: RedisStore, slug: str) -> Room | None:
    hives, unreadable = readable_hives(store)
    if not hives:
        if not unreadable:
            return None
        return Room(0, _with_note("hive admission room: no live hive could be read", unreadable), "hive admission")
    taking = [hive for hive in hives if any(placement.hosts(role, hive, aliases) for role, aliases in SCALED_LANES)]
    if not taking:
        return Room(0, _with_note(NO_HIVE_TAKES_SCALED_LANES, unreadable), "hive admission")
    inside = fold.owners(store.redis, hives)
    ids = [str(hive["id"]) for hive in taking]
    names = ", ".join(dict.fromkeys(inside.get(hive_id, hive_id) for hive_id in ids))
    total = sum(_root_bound(store, slug, hive) for hive in taking)
    return Room(total, _with_note(f"hive admission room across {names}", unreadable), "hive admission")


class HivePoolRoom:
    """The host room for a deployed swarm that is not the Kubernetes proof swarm: the admission room of its live
    hives taking eng, ci or plan, the worker pool reading when no hive is live at all. Falls back to the worker
    pool reading when the hive reading itself fails too, naming the failure and its limit in the reason so status
    shows it."""

    def __init__(self, store: RedisStore, slug: str, pool: Callable[[], Room]) -> None:
        self.store, self.slug, self.pool = store, slug, pool

    def __call__(self) -> Room:
        try:
            room = _hive_pool_room(self.store, self.slug)
        except _hive_read_errors() as error:
            fallback = self.pool()
            reason = (
                f"hive admission unreadable ({type(error).__name__}: {error}); {fallback.reason}; "
                f"limit {fallback.limit}"
            )
            return replace(fallback, reason=reason)
        return room if room is not None else self.pool()


def pod_api(environ: Mapping[str, str], namespace: str) -> PodApi:
    try:
        http = KubeHttp.in_cluster(environ)
    except KeyError as missing:
        raise WorkerSettingsRefused(f"the Kubernetes runtime needs {missing.args[0]}") from None
    except OSError as error:
        raise WorkerSettingsRefused(f"the service account CA is unreadable: {error.strerror}") from None
    return PodClient(http, namespace)


def pod_policy(path: str) -> dict:
    try:
        policy = load_policy(path)
    except PodSpecRefused as refused:
        raise WorkerSettingsRefused(str(refused)) from None
    if policy["provider_accounts"]:
        raise WorkerSettingsRefused(
            f"the Pod policy must name no provider account: the approved accounts are the keys of Secret {INDEX}"
        )
    return policy


def _exporter(value: str | None) -> tuple[str, ...]:
    if not value:
        return DEFAULT_EXPORTER
    refused = WorkerSettingsRefused(f"{EXPORTER_ENV} must be a JSON list of command words")
    try:
        words = json.loads(value)
    except ValueError:
        raise refused from None
    if not isinstance(words, list) or not words or not all(isinstance(w, str) and w and "\0" not in w for w in words):
        raise refused
    return tuple(words)


def _terminal(value: str | None) -> Exposure | None:
    if not value:
        return None
    try:
        setting = json.loads(value)
        return Exposure(Clients(**setting["clients"]), setting["user_ca"])
    except (ValueError, TypeError, KeyError, AttributeError):
        raise WorkerSettingsRefused(
            f"{TERMINAL_ENV} must be a JSON object naming the terminal clients and user CA"
        ) from None


@dataclass(frozen=True)
class Workers:
    terms: LaunchTerms
    policy: dict
    image_tag: str
    profile: str
    exporter: tuple[str, ...]
    terminal: Exposure | None

    @classmethod
    def from_environ(cls, environ: Mapping[str, str], slug: str) -> "Workers | None":
        api_url = environ.get(API_URL_ENV)
        if not api_url:
            return None
        if missing := [name for name in REQUIRED if not environ.get(name)]:
            raise WorkerSettingsRefused(f"the Kubernetes runtime needs {', '.join(missing)}")
        cap = environ[CAP_ENV]
        if not (cap.isascii() and cap.isdigit()) or int(cap) < 1:
            raise WorkerSettingsRefused(f"{CAP_ENV} must be a whole number above zero")
        if not image_tag.is_tag(environ[IMAGE_TAG_ENV]):
            raise WorkerSettingsRefused(f"{IMAGE_TAG_ENV} must be an image tag, never a digest")
        policy, profile = pod_policy(environ[POLICY_ENV]), environ[PROFILE_ENV]
        if profile not in policy["profiles"]:
            raise WorkerSettingsRefused(f"the Pod policy has no {profile} profile")
        projects = tuple(project.strip() for project in environ[PROJECTS_ENV].split(",") if project.strip())
        if not projects:
            raise WorkerSettingsRefused(f"{PROJECTS_ENV} names no project")
        terms = LaunchTerms("", int(cap), RESERVATION_MS, projects, environ[BRAIN_ENV], api_url, "bundle" in policy)
        exporter, terminal = _exporter(environ.get(EXPORTER_ENV)), _terminal(environ.get(TERMINAL_ENV))
        return cls(terms, policy, environ[IMAGE_TAG_ENV], profile, exporter, terminal)

    @property
    def requested(self) -> dict:
        profile = self.policy["profiles"][self.profile]
        cpu = profile.get("requests", profile["limits"])["cpu_millis"]
        return {"memory_mib": profile["limits"]["memory_mib"], "cpu_millis": cpu}

    def launch(self, request: SpawnRequest) -> dict:
        task: dict[str, Any] = request.task
        shape = self.requested
        return {
            "task_id": task["id"],
            "swarm_id": request.config.slug,
            "seat_id": task["seat"],
            "grant_ref": f"grant-{task['execution_id']}",
            "controller_epoch": task["controller_epoch"],
            "project_id": self.terms.project_ids[0],
            "harness": task.get("harness", HARNESS),
            "image_digest": image_tag.resolve(self.policy["image_repository"], self.image_tag),
            "profile": self.profile,
            "memory_mib": shape["memory_mib"],
            "cpu_millis": shape["cpu_millis"],
            "provider_account": task["account"],
            "task_payload": {
                "task_id": task["id"],
                "lane": request.lane,
                "name": request.name,
                "profile": task["profile"],
                "endpoints": task["endpoints"],
                **({"checkpoint": task["checkpoint"]} if task.get("checkpoint") else {}),
            },
        }

    def target(self, request: SpawnRequest) -> dict:
        return {"pod_namespace": self.policy["namespace"], "pod_name": f"swarm-{request.task['id']}"}

    def transport(self, environ: Mapping[str, str], slug: str) -> KubernetesTransport:
        api = pod_api(environ, self.policy["namespace"])
        template = PodTemplate(self.policy, owner_for(slug), SecretKeys(api), codex_accounts=SecretKeys(api, "codex"))
        mounted = template if self.terminal is None else TerminalTemplate(template)
        return KubernetesTransport(api, slug, mounted)

    def grants(
        self, environ: Mapping[str, str], slug: str, verify: Callable[[str], Registration], store: RedisStore
    ) -> PodGrants:
        supervision = Supervision(
            HARNESS,
            self.exporter,
            self.terms.api_url,
            budgets=Budgets(checkpoint=40),
            checkpoint_remote=bool(environ.get("AGENTIHOOKS_CHECKPOINT_BUCKET")),
        )
        api = pod_api(environ, self.policy["namespace"])
        terminal = None if self.terminal is None else TerminalObjects(api, self.terminal, HostKeys(store))
        return PodGrants(
            api,
            slug,
            verify,
            supervision,
            terminal,
            partial(restore_directive, store, slug),
            partial(retain_startup, store, slug),
        )


def tick_runtime(service: "ControlService", workers: Workers, environ: Mapping[str, str]) -> RoutedRuntime:
    controller, grants = service.controller, service.grants
    slug = controller.slug

    def verify(token: str):
        return grants.verify(slug, token)

    capacity, fleet = AccountCapacity(controller.store, slug, verify), FleetRegistry(controller.store, slug, verify)
    launcher = DistributedLaunch(
        controller, grants, capacity, fleet, None, workers.grants(environ, slug, verify, controller.store)
    )
    api = pod_api(environ, workers.policy["namespace"])
    quota, held = QuotaObservations(controller.store, slug, verify), partial(_held, capacity)
    route = HarnessRoutes(
        {harness: AccountRoute(SecretKeys(api, harness), quota, held, harness) for harness in ("claude", "codex")}
    )
    launcher.accounts = route.choose
    prompts = None if controller.terminals is None else TerminalPrompts(controller.terminals.terminal.router())
    kubernetes = KubernetesRuntime(controller.execute, workers.launch, prompts)
    runtime = routed(
        environ,
        herdr=HerdrRuntime(defer_master_canary=True),
        kubernetes=kubernetes,
        launch=partial(launcher.from_tick, terms=workers.terms, target=workers.target),
    )

    def seats() -> frozenset[str]:
        owners = masters.MasterSeats(controller.store.redis).hive_owners(slug)
        return frozenset(
            owner.partition("@")[0] for hive, owner in owners.items() if hive == f"hives/{controller.owner}"
        )

    runtime.router.placement = replace(runtime.router.placement, master_seats=seats)
    runtime.herdr_runtime.quota_accounts = FleetAccounts(route, workers.terms.cap)
    pool = WorkerPool(api, workers.policy.get("worker_pool"), workers.requested)
    host_pool: Callable[[], Room] = (
        pool if kubernetes_proof(slug, environ) else HivePoolRoom(controller.store, slug, pool)
    )
    runtime.herdr_runtime.host = host_pool
    launcher.planned = runtime.herdr_runtime.planned_account
    launcher.planned_harness = partial(_planned_harness, runtime.herdr_runtime)
    launcher.router = runtime.router
    runtime.relaunch = partial(launcher.relaunch, terms=workers.terms)
    return runtime


def worker_host(environ: Mapping[str, str], slug: str, store: RedisStore | None = None) -> Callable[[], Room]:
    try:
        workers = Workers.from_environ(environ, slug)
        if workers is not None:
            api = pod_api(environ, workers.policy["namespace"])
            pool: Callable[[], Room] = WorkerPool(api, workers.policy.get("worker_pool"), workers.requested)
        else:
            pool = partial(Room, None, WORKERS_OFF, UNKNOWN)
    except WorkerSettingsRefused as refused:
        pool = partial(Room, None, f"{WORKERS_OFF}: {refused}", UNKNOWN)
    if store is None or kubernetes_proof(slug, environ):
        return pool
    return HivePoolRoom(store, slug, pool)


def worker_pools(environ: Mapping[str, str], slug: str) -> Callable[[], list[dict] | None] | None:
    try:
        workers = Workers.from_environ(environ, slug)
        if workers is None or "worker_pool" not in workers.policy:
            return None
        namespace = workers.policy["namespace"]
        return partial(pool_reading, pod_api(environ, namespace), namespace, workers.policy["worker_pool"])
    except WorkerSettingsRefused:
        return None


def terminal_views(controller: "Controller", environ: Mapping[str, str]) -> TerminalViews:
    terminal = controller.terminals.terminal
    registrations, journal = terminal.registrations, terminal.home.terminals / DELIVERIES
    qualifier = Qualifier.machine(terminal.run)
    router = Router(registrations.store, registrations.catalog, qualifier, terminal.run, journal, mutations=False)
    aggregation = environ.get(AGGREGATION_ENV) != "off"
    viewer = Viewer(router, terminal.run, OPERATOR, aggregation=aggregation)
    return TerminalViews(controller.store, controller.slug, viewer)


def _held(capacity: AccountCapacity) -> dict[str, int]:
    """Per account, the larger of its Kubernetes account reservations and the sessions live hives report, since a
    worker pod's hive reports the same session its reservation holds."""
    now = capacity.clock()
    held: dict[str, int] = {}
    for account, count in fleet_held(capacity.store, now).items():
        held[account_key(account)] = held.get(account_key(account), 0) + count
    for account, count in aggregate.sessions(getattr(capacity.store, "redis"), now / 1000).items():
        held[account] = max(held.get(account, 0), count)
    return held


def _planned_harness(herdr: HerdrRuntime, task_id: str) -> str | None:
    """The harness the tick's quota plan placed the task on, read as the hive launcher reads it."""
    return getattr(herdr, "_quota_tasks", {}).get(task_id)


class GrantRelease:
    def __init__(self, grants: "LaunchAuthority", slug: str) -> None:
        self.grants, self.slug = grants, slug

    def release(self, execution_id: str) -> None:
        self.grants.revoke(self.slug, execution_id)


class AttachRelease:
    """Herdr upkeep attaches only to attempts with a recorded host key, so forgetting the key releases the attach."""

    def __init__(self, keys: HostKeys, slug: str) -> None:
        self.keys, self.slug = keys, slug

    def release(self, execution_id: str) -> None:
        self.keys.forget(self.slug, execution_id)


class RecoveryPass:
    """Each pass lists first, then watches from the previous listing's version, so consecutive watches overlap and
    leave no gap; when the watch fails, Pods missing since the last listing stand in for its deletions."""

    def __init__(self, recovery: Recovery, api: PodApi, selector: str) -> None:
        self.recovery, self.api, self.selector = recovery, api, selector
        self.version, self.listed = "", {}
        self.replacements: Replacements | None = None
        self.choose: Callable[[], list[str]] | None = None
        self.completion: Completion | None = None
        self.ending: Unschedulable | None = None

    def __call__(self) -> dict[str, str]:
        pods, version = self.api.snapshot(self.selector)
        gone = self._deleted()
        self.version = version
        live = {_uid(pod) for pod in pods}
        for uid, pod in self.listed.items():
            if uid not in live:
                gone.setdefault(uid, pod)
        self.listed = {_uid(pod): pod for pod in pods}
        seen = self.recovery.reconcile(pods, self.api.ready_nodes(), list(gone.values()))
        if self.choose is not None:
            for line in self.choose():
                print(line, flush=True)
        if self.ending is not None:
            self.ending(pods)
        if self.replacements is not None:
            self.replacements()
        if self.completion is not None:
            self.completion(pods)
        return seen

    def _deleted(self) -> dict[str, dict]:
        if not self.version:
            return {}
        try:
            events = self.api.watch_pods(self.selector, self.version)
        except (CursorExpired, ApiRefused, ConnectionError, TimeoutError) as error:
            print(f"controller: the Pod watch failed with {type(error).__name__}; using the last listing", flush=True)
            return {}
        return {_uid(pod): pod for kind, pod in events if kind == "DELETED"}


def _uid(pod: dict) -> str:
    return pod["metadata"]["uid"]


def recovery_pass(
    service: "ControlService",
    workers: Workers,
    api: PodApi,
    ledger: TaskLedger | None = None,
    environ: Mapping[str, str] | None = None,
) -> RecoveryPass:
    controller, grants = service.controller, service.grants
    slug = controller.slug

    def verify(token: str):
        return grants.verify(slug, token)

    capacity = AccountCapacity(controller.store, slug, verify)
    releases = {"grant": GrantRelease(grants, slug), "account": AccountSlot(controller.store, slug, capacity)}

    def registered(execution_id: str):
        registration = grants.registration(slug, execution_id)
        journal = service.tasks.journal(registration.task_id) if registration is not None else []
        return checkpoint_runtime.historical(registration, journal)

    def execution_generation(execution_id: str):
        registration = grants.registration(slug, execution_id)
        return registration.generation if registration is not None else None

    checkpoints = checkpoint_runtime.Checkpoints(
        checkpoint_runtime.configured(environ or {}), registered, workers.image_tag, execution_generation
    )
    recovery = Recovery(controller.store, slug, controller, checkpoints, releases, workers.image_tag)
    recovering = RecoveryPass(recovery, api, f"{OWNER_LABEL}={owner_for(slug)}")
    attach = AttachRelease(HostKeys(controller.store), slug)
    cleanup = Cleanup(controller.store, slug, api, controller.require, attach, releases["grant"])
    recovering.completion = Completion(controller.store, slug, cleanup)
    if ledger is not None:
        recovering.replacements = Replacements(recovery, cast(Any, service.runtime).relaunch, ledger, placed=True)
        recovering.ending = Unschedulable(controller.store, slug, controller, ledger)
    if environ is not None:
        recovering.choose = partial(proof_swarm.choose_fresh, environ, recovery)
    return recovering
