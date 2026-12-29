"""agentihooks hive create: one workstation command brings a new Kubernetes hive live in herdr."""

import json
import re
import secrets
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scripts import openbao_kv
from scripts.hive import (
    auth,
    create_github,
    create_render,
    invite,
    machine,
    member_swarms,
    names,
    nats_grant,
    registry,
    setup,
)
from scripts.hive.bundle_origin import SETTINGS_PATH

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

STATE_FILE = "hive-create.json"
WORKSTATION_RECORD = "k8s/agentihooks-swarm-workstation-hive"
HOST_KEY = "ssh_host_key"
HOST_PUBLIC_KEY = "ssh_host_public_key"
AUTHORIZED_KEYS = "ssh_authorized_keys"
SSH_USER = "worker"
SIGNER_NAMESPACE = "agentihooks-swarm"
SIGNER_SYNC = "agentihooks-swarm-nats-signer"
POLL_S = 15
COMMAND_TIMEOUT_S = 60
STAMP = "%Y-%m-%dT%H:%M:%SZ"
RESERVED = f"{auth.PREFIX}:create:name"
RESERVE_S = 3600
SAVED_MEMBERS = ("member", "resynced", "added")
REPO_SHAPE = re.compile(r"[a-z0-9.-]+/[a-z0-9._-]+/[a-z0-9._-]+")


def report(line: str, clock: Callable[[], float] = time.time) -> None:
    """Write one hive create line to standard output, stamped with its UTC time and flushed at once."""
    sys.stdout.write(f"{time.strftime(STAMP, time.gmtime(clock()))} {line}\n")
    sys.stdout.flush()


def _no_signer() -> "nats_grant.Signer | None":
    """Name no NATS signer, so a resumed create ends a saved member in the swarm's records only."""
    return None


def parse_repos(value: str) -> tuple[str, ...]:
    """Reads a comma separated repo list, each entry the lowercase host/owner/name a hive reports for a checkout."""
    found = tuple(dict.fromkeys(entry.strip().lower() for entry in value.split(",") if entry.strip()))
    for repo in found:
        if not REPO_SHAPE.fullmatch(repo):
            raise auth.HiveError(f"hive create takes repos as host/owner/name, such as github.com/o/r, not {repo!r}")
    return found


@dataclass(frozen=True)
class Options:
    repo: str = "the-cloud-clockwork/antoncore"
    base: str = "dev"
    like: str = WORKSTATION_RECORD
    node: str = "worker-001"
    timeout_s: int = 1800
    dry_run: bool = False
    max_agents: int = create_render.MAX_AGENTS
    repos: tuple[str, ...] = ()


@dataclass
class Tools:
    redis: "StoreClient"
    bao: openbao_kv.OpenBao
    environ: Mapping[str, str]
    local_id: str
    ledger_ca: str | None = None
    run: create_github.Run = subprocess.run
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    out: Callable[[str], None] = report
    state: dict[str, Any] = field(default_factory=dict)
    signer: Callable[[], "nats_grant.Signer | None"] = _no_signer


def create(tools: Tools, options: Options) -> str:
    if options.max_agents < 1:
        raise auth.HiveError(f"hive create takes --max-agents of 1 or more, not {options.max_agents}")
    refused: list[str] = []
    _passed(options, refused, lambda: _placing(tools))
    _passed(options, refused, lambda: _signer_path(tools.environ))
    tools.state = _start(tools, options)
    try:
        return _steps(tools, options, refused)
    finally:
        _release(tools)


def _passed(options: Options, refused: list[str], check: Callable[[], object]) -> object:
    """What a check or step answers; a dry run goes on past a refusal and keeps it for the end."""
    try:
        return check()
    except auth.HiveError as exc:
        if not options.dry_run:
            raise
        refused.append(str(exc))
        return f"a real run would refuse: {exc}"


def _steps(tools: Tools, options: Options, refused: list[str]) -> str:
    name = tools.state["name"]
    if not options.dry_run:
        _save(tools)
        _revoke_unfinished(tools)
    for title, step in STEPS:
        tools.out(f"hive create {name}: {title}: {_passed(options, refused, partial(step, tools, options))}")
        if not options.dry_run:
            _save(tools)
    if options.dry_run:
        done = f"dry run of hive create {name}: nothing written"
        if refused:
            raise auth.HiveError(f"{done}, and a real run would refuse: {'; '.join(dict.fromkeys(refused))}")
        return done
    tools.state["finished"] = True
    _save(tools)
    return f"hive {name} is live in herdr as {_target(tools.state)}"


def _placing(tools: Tools) -> None:
    from scripts.swarm import controller, lease, readable_swarms
    from scripts.swarm.store import RedisStore

    store = RedisStore(tools.redis)
    if not any(
        config.state == "running"
        and (controller.deployment_for(config, tools.environ) != controller.LOCAL or lease.led_elsewhere(store, slug))
        for slug, config in readable_swarms.configs(store).items()
    ):
        raise auth.HiveError(
            "no running swarm places engineers on hives, so the new hive would wait for one forever: "
            "run agentihooks swarm <slug> set hive-placement=on on a running swarm"
        )


def _state_path(tools: Tools) -> Path:
    return registry.home(tools.environ) / STATE_FILE


def _start(tools: Tools, options: Options) -> dict[str, Any]:
    try:
        saved: dict[str, Any] = json.loads(_state_path(tools).read_text())
    except (OSError, ValueError):
        saved = {}
    if saved.get("finished") and _stands(tools, options, saved):
        agents = saved.get("max_agents", create_render.MAX_AGENTS)
        tools.out(f"hive create {saved['name']}: already made on {saved['node']} for {agents} agents; checking it")
        return saved
    if saved.get("name") and not saved.get("finished"):
        tools.out(f"hive create {saved['name']}: resuming the unfinished create")
        return _reclaimed(tools, options, saved)
    token = _token(tools)
    name = _named(tools, options, token)
    reserved: dict[str, str] = {} if options.dry_run else {"reservation": token}
    try:
        services = json.loads(_kubectl(tools, ["get", "service", "-A", "-o", "json"]))["items"]
        lan_ip = create_render.lan_address(services)
        port = create_render.kept_port(services, name) or create_render.next_port(services, lan_ip)
    except BaseException:
        _release(tools, {"name": name, **reserved})
        raise
    found = {"name": name, "record": invite.default_path(name), "ssh_port": port, "lan_ip": lan_ip}
    size = {"node": options.node, "max_agents": options.max_agents}
    return {**found, **size, "repos": list(options.repos), **reserved}


def _stands(tools: Tools, options: Options, saved: Mapping[str, Any]) -> bool:
    """Whether the hive a finished create made is the one asked for: on the same node and still a member."""
    return saved.get("node") == options.node and machine.named_member(tools.redis, str(saved["name"])) is not None


def _token(tools: Tools) -> str:
    return f"{tools.local_id}:{secrets.token_hex(8)}"


def _reclaimed(tools: Tools, options: Options, saved: dict[str, Any]) -> dict[str, Any]:
    """Take the saved run's name reservation back until its pull request exists, refusing one another run holds."""
    if options.dry_run or saved.get("pr"):
        return {key: value for key, value in saved.items() if key != "reservation"}
    name, token = str(saved["name"]), str(saved.get("reservation") or _token(tools))
    if not _reserve(tools, name, token):
        raise auth.HiveError(
            f"hive create cannot resume {name}: another hive create run reserved it; "
            f"remove {STATE_FILE} under the agentihooks home to name a new hive"
        )
    return {**saved, "reservation": token}


def _reserve(tools: Tools, name: str, token: str) -> bool:
    """Reserve a hive name for this run in the store, true when it is now this run's."""
    redis: Any = tools.redis
    key = f"{RESERVED}:{name}"
    return bool(redis.set(key, token, nx=True, ex=RESERVE_S)) or redis.get(key) == token


def _release(tools: Tools, state: Mapping[str, Any] | None = None) -> None:
    """Delete this run's name reservation, leaving one another run holds."""
    from scripts.storage.errors import Changed

    held: Mapping[str, Any] = tools.state if state is None else state
    if not held.get("reservation"):
        return
    redis: Any = tools.redis
    key = f"{RESERVED}:{held['name']}"
    with redis.pipeline() as pipe:
        try:
            pipe.watch(key)
            if pipe.get(key) == held["reservation"]:
                pipe.multi()
                pipe.delete(key)
                pipe.execute()
        except Changed:
            pass


def _named(tools: Tools, options: Options, token: str) -> str:
    held = machine.held_names(tools.redis, tools.run)
    template = create_github.read(tools.run, options.repo, create_render.TEMPLATE_PATH, options.base)
    create_render.check_agents(template, options.max_agents)
    present = create_github.tree(tools.run, options.repo, options.base)
    opened = create_github.open_heads(tools.run, options.repo)

    def taken(name: str) -> bool:
        if name in held or name in opened or create_render.paths(template, name) & present:
            return False
        if options.dry_run:
            return not tools.redis.exists(f"{RESERVED}:{name}")
        return _reserve(tools, name, token)

    tried = set(held)
    while not taken(name := names.fresh(tried)):
        tried.add(name)
    return name


def _save(tools: Tools) -> None:
    path = _state_path(tools)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(tools.state, indent=2) + "\n")


def _saved_member(tools: Tools, member: str) -> None:
    """Save a member id the moment invite mints it, before the hive record names it."""
    tools.state["member"] = member
    _save(tools)


def _revoke_unfinished(tools: Tools) -> None:
    """Revoke every member the saved create state holds that the hive record does not name."""
    from scripts.hive import remove

    saved = {str(tools.state[key]) for key in SAVED_MEMBERS if tools.state.get(key)}
    if not saved:
        return
    current = _member(tools).get(invite.HIVE_ID)
    signer, bus = _signer_path(tools.environ), tools.signer()
    for member in sorted(saved - {current}):
        for line in remove.revoke(tools.redis, member, bus):
            tools.out(f"hive create {tools.state['name']}: resume: {line}")
        if member_swarms.unassign(tools.bao, signer, member):
            tools.out(
                f"hive create {tools.state['name']}: resume: unlisted {member} from the hub signer record {signer}"
            )
    tools.state["member"] = current
    _save(tools)


def _kubectl(tools: Tools, argv: list[str]) -> str:
    return machine.run_checked(tools.run, ["kubectl", *argv], None, COMMAND_TIMEOUT_S)


def _record(tools: Tools) -> dict[str, str]:
    try:
        return openbao_kv.read(tools.bao, tools.state["record"])[0]
    except openbao_kv.OpenBaoError as exc:
        raise auth.HiveError(str(exc)) from None


def _member(tools: Tools) -> dict[str, str]:
    return invite._env(_record(tools).get(invite.CREDENTIAL))


def _invite(tools: Tools, options: Options) -> str:
    listing = Listing(_signer_path(tools.environ), member_swarms.swarms(tools.redis, ()))
    member = _member(tools).get(invite.HIVE_ID)
    where = f"OpenBao {openbao_kv.MOUNT}/{tools.state['record']}"
    if member and auth.member(tools.redis, member) is not None:
        done = f"kept hive member {member} in {where}"
    elif options.dry_run:
        done, member = f"would mint a hive member into {where} like {options.like}", "the new member"
    else:
        name, record = tools.state["name"], tools.state["record"]

        def saved(minted: str) -> None:
            _saved_member(tools, minted)

        request = invite.Request(
            name,
            record,
            options.like,
            ledger_ca=tools.ledger_ca,
            signer_path=listing.path,
            swarms=listing.swarms,
            minted=saved,
        )
        done = invite.invite(tools.redis, tools.bao, request)
        member = _member(tools)[invite.HIVE_ID]
    return f"{done}; {_listed(tools, options, listing, member)}"


@dataclass(frozen=True)
class Listing:
    path: str
    swarms: tuple[str, ...]


def _signer_path(environ: Mapping[str, str]) -> str:
    path = member_swarms.signer_path(environ)
    if path is None:
        raise auth.HiveError(
            "hive create lists the new hive member on the hub NATS signer record, "
            f"so {nats_grant.SIGNER_ENV} must name an OpenBao record under {nats_grant.HUB_PATH}"
        )
    return path


def _listed(tools: Tools, options: Options, listing: Listing, member: str) -> str:
    try:
        listed = openbao_kv.read(tools.bao, listing.path)[0].get(member_swarms.FIELD)
    except openbao_kv.OpenBaoError as exc:
        raise auth.HiveError(str(exc)) from None
    if listed is None:
        raise auth.HiveError(member_swarms.unscoped(listing.path))
    if member in listed and tools.state.get("resynced") == member:
        return f"kept {member} on the hub signer record {listing.path}"
    swarms = ", ".join(listing.swarms)
    if options.dry_run:
        return f"would list {member} on the hub signer record {listing.path} for {swarms} and refresh {SIGNER_SYNC}"
    member_swarms.assign(tools.bao, listing.path, [member], listing.swarms)
    resync = f"force-sync={int(tools.clock() * 1000)}"
    _kubectl(tools, ["-n", SIGNER_NAMESPACE, "annotate", "externalsecret", SIGNER_SYNC, resync, "--overwrite"])
    tools.state["resynced"] = member
    return (
        f"listed {member} on the hub signer record {listing.path} for {swarms} "
        f"and asked the hub's {SIGNER_SYNC} sync to refresh it now"
    )


def _ssh_keys(tools: Tools, options: Options) -> str:
    where = f"OpenBao {openbao_kv.MOUNT}/{tools.state['record']}"
    if _record(tools).get(HOST_KEY):
        return f"kept the SSH host key in {where}"
    keys = sorted((Path(tools.environ.get("HOME") or Path.home()) / ".ssh").glob("*.pub"))
    if not keys:
        raise auth.HiveError("no public key under ~/.ssh to authorize on the hive sshd")
    if options.dry_run:
        return f"would write a new SSH host key and {len(keys)} authorized keys into {where}"
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "host_key"
        argv = ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", tools.state["name"], "-f", str(path)]
        machine.run_checked(tools.run, argv, None, COMMAND_TIMEOUT_S)
        entries = {
            HOST_KEY: path.read_text(),
            HOST_PUBLIC_KEY: path.with_suffix(".pub").read_text().strip(),
            AUTHORIZED_KEYS: "".join(key.read_text() for key in keys),
        }
    try:
        total = openbao_kv.merge(tools.bao, tools.state["record"], entries)
    except openbao_kv.OpenBaoError as exc:
        raise auth.HiveError(str(exc)) from None
    return openbao_kv.summary(tools.state["record"], entries, total)


def _files(tools: Tools, options: Options, cwd: str) -> dict[str, str]:
    state = tools.state
    agents = state.get("max_agents", create_render.MAX_AGENTS)
    hive = create_render.Hive(state["name"], state["record"], state["ssh_port"], state["node"], state["lan_ip"], agents)
    template = create_github.read(tools.run, options.repo, create_render.TEMPLATE_PATH, options.base, cwd)
    return create_render.render(template, hive)


def _manifests(tools: Tools, options: Options) -> str:
    if tools.state.get("pr"):
        return f"kept pull request {tools.state['pr']}"
    with tempfile.TemporaryDirectory() as folder:
        clone = create_github.clone(tools.run, options.repo, folder)
        files = _files(tools, options, clone)
        if options.dry_run:
            for path, text in files.items():
                tools.out(f"--- {path}\n{text}")
            return f"would open a pull request into {options.repo} {options.base} with {', '.join(files)}"
        name = tools.state["name"]
        message = f"Add worker hive {name}\n\nRendered by agentihooks hive create from {create_render.TEMPLATE_PATH}."
        tools.state["pr"] = create_github.open_pr(tools.run, options.repo, options.base, name, files, message, clone)
    return f"opened pull request {tools.state['pr']}"


def _merged(tools: Tools, options: Options) -> str:
    if options.dry_run:
        return "would merge the pull request once its checks pass"
    url = tools.state["pr"]
    found = create_github.pr_state(tools.run, url)
    if found == "CLOSED":
        del tools.state["pr"]
        _save(tools)
        raise auth.HiveError(f"pull request {url} was closed without merging; rerun hive create to open a new one")
    if found != "MERGED":
        _land(tools, options, url)
        _wait(
            tools, options, f"pull request {url} to merge", lambda: create_github.pr_state(tools.run, url) == "MERGED"
        )
    return f"merged {url}"


def _land(tools: Tools, options: Options, url: str) -> None:
    """Merge through the base's queue once its required checks pass, else by auto or squash merge."""
    if create_github.queued(tools.run, options.repo, options.base):
        _required(tools, options, url)
        create_github.enqueue(tools.run, url)
    elif not create_github.merge(tools.run, url):
        _required(tools, options, url)
        create_github.squash(tools.run, url)


def _required(tools: Tools, options: Options, url: str) -> None:
    """Wait until every check the base ruleset requires has passed, ignoring checks it does not require."""
    required = create_github.required_checks(tools.run, options.repo, options.base)
    if required:
        checks = f"pull request {url} checks to pass"
        _wait(tools, options, checks, lambda: create_github.checks_passed(tools.run, url, required))


def _settings(tools: Tools, options: Options) -> str:
    if tools.state.get("finished"):
        return f"kept OpenBao {openbao_kv.MOUNT}/{SETTINGS_PATH}"
    return setup.publish(tools.environ, SETTINGS_PATH, options.dry_run)


def _live(tools: Tools, options: Options) -> str:
    if options.dry_run:
        return "would wait for the hive pod's heartbeat"
    member = _member(tools)[invite.HIVE_ID]

    def beating() -> bool:
        record = registry.show(tools.redis, member)
        return bool(record) and registry.live(record, int(tools.clock() * 1000))

    _wait(tools, options, f"hive {member} to send a heartbeat", beating)
    return f"hive {member} is live"


def _swarm_repos(tools: Tools) -> list[str]:
    """The repos of every swarm the new hive joins, as origin identities where a path has one."""
    from scripts.hive.daemon import origin
    from scripts.swarm import readable_swarms
    from scripts.swarm.store import RedisStore

    configs = readable_swarms.configs(RedisStore(tools.redis)).values()
    repos = [origin(Path(config.repo)) if Path(config.repo).is_absolute() else config.repo for config in configs]
    return sorted(set(filter(None, repos)))


def _registered(tools: Tools, options: Options) -> str:
    if tools.state.get("finished"):
        return f"kept {tools.state['name']} in the hive registry"
    repos = sorted(set(options.repos or tools.state.get("repos", ()))) or _swarm_repos(tools)
    name, listed = tools.state["name"], ", ".join(repos) or "no repos"
    if options.dry_run:
        return f"would record {name} with {listed} in the hive registry"
    member = _member(tools)[invite.HIVE_ID]
    registry.register(tools.redis, member, names.check(name), repos)
    return f"recorded hive {member} as {name} with {listed} in the hive registry"


def _target(state: Mapping) -> str:
    return f"ssh://{SSH_USER}@{state['lan_ip']}:{state['ssh_port']}"


def _trust(tools: Tools) -> None:
    known = Path(tools.environ.get("HOME") or Path.home()) / ".ssh" / "known_hosts"
    line = f"{machine.known_host(_target(tools.state))} {_record(tools)[HOST_PUBLIC_KEY]}"
    lines = known.read_text().splitlines() if known.is_file() else []
    if line not in lines:
        known.parent.mkdir(exist_ok=True)
        known.write_text("".join(f"{entry}\n" for entry in [*lines, line]))


def _herdr(tools: Tools, options: Options) -> str:
    target = _target(tools.state)
    if tools.state.get("added"):
        return f"kept {target} in herdr"
    if options.dry_run:
        return f"would trust the hive host key and save {target} in herdr as {tools.state['name']}"
    _trust(tools)
    machine.save(tools.redis, tools.local_id, target, tools.state["name"], tools.run)
    member = _member(tools)[invite.HIVE_ID]
    tools.state["added"] = member
    return f"added {target} to herdr; its hive member is {member}"


def _engineer(tools: Tools, options: Options) -> str:
    if tools.state.get("finished"):
        return "kept; an engineer worked on the hive when it was made"
    if options.dry_run:
        return "would wait for an engineer working on the hive"
    from scripts.swarm.store import RedisStore

    store = RedisStore(tools.redis)
    hives = {_member(tools)[invite.HIVE_ID], tools.state["added"]}
    found: list[str] = []

    def working() -> bool:
        found[:] = [
            f"{agent.name} in {slug}"
            for slug in store.slugs()
            for agent in store.agents(slug)
            if agent.hive in hives and agent.lane != "master" and agent.state == "working"
        ]
        return bool(found)

    _wait(tools, options, "an engineer working on the hive", working)
    return f"{found[0]} works on the hive"


def _wait(tools: Tools, options: Options, what: str, check: Callable[[], bool]) -> None:
    deadline = tools.clock() + options.timeout_s
    while not check():
        if tools.clock() >= deadline:
            raise auth.HiveError(
                f"timed out after {options.timeout_s}s waiting for {what}; rerun hive create to resume"
            )
        tools.sleep(POLL_S)


STEPS = (
    ("invite", _invite),
    ("ssh keys", _ssh_keys),
    ("manifests", _manifests),
    ("merge", _merged),
    ("settings", _settings),
    ("live", _live),
    ("registry", _registered),
    ("herdr", _herdr),
    ("engineer", _engineer),
)
