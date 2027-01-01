import json
import shlex
import subprocess
import sys
import time
from collections.abc import Iterator
from functools import cached_property
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from hooks.secrets import redact
from scripts.hive import machine, registry
from scripts.inbox.cli import SWARM
from scripts.scheduler import pane_probe
from scripts.scheduler.pane_watch import Watch
from scripts.swarm.health.pane_watch import KEY, UNNAMED, fresh
from scripts.swarm_v2.herdr import publications

TIMEOUT = 8


def run(argv: list[str], environ: dict[str, str], incoming: str | None = None) -> str:
    done = subprocess.run(
        argv,
        input=incoming,
        stdin=subprocess.DEVNULL if incoming is None else None,
        capture_output=True,
        text=True,
        timeout=30,
        env=environ,
    )
    if done.returncode:
        said = redact(done.stderr.strip(), mode="strict")[-500:]
        raise RuntimeError(f"{Path(argv[0]).name} did not complete successfully ({done.returncode}): {said}")
    return done.stdout


def ssh(target: str) -> list[str]:
    parsed = urlsplit(target if "://" in target else f"ssh://{target}")
    if parsed.scheme != "ssh" or not parsed.hostname or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("unsupported machine SSH target")
    destination = f"{parsed.username}@{parsed.hostname}" if parsed.username else parsed.hostname
    return [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"ConnectTimeout={TIMEOUT}",
        "-p",
        str(parsed.port or 22),
        destination,
    ]


def ssh_pods(names: set[str], pods: list[dict[str, Any]]) -> Iterator[tuple[dict[str, Any], str, int | None]]:
    """The running pods of these names with the one container that serves ssh, and its port."""
    for pod in pods:
        meta, spec, status = pod.get("metadata", {}), pod.get("spec", {}), pod.get("status", {})
        if meta.get("name", "") not in names or meta.get("deletionTimestamp") or status.get("phase") != "Running":
            continue
        ports = [
            (container.get("name", ""), port.get("containerPort"))
            for container in spec.get("containers", [])
            for port in container.get("ports", [])
            if port.get("name") == "ssh"
        ]
        if len(ports) == 1:
            yield pod, *ports[0]


def pod_targets(
    hive: dict[str, Any], pods: list[dict[str, Any]], services: list[dict[str, Any]], user: str, now_ms: int
) -> dict[str, str]:
    live = set(registry.live_members(hive, now_ms))
    result: dict[str, str] = {}
    for pod, _, port in ssh_pods(live, pods):
        meta, status = pod["metadata"], pod["status"]
        name, address = meta["name"], status.get("podIP")
        for service in services:
            service_meta, service_spec = service.get("metadata", {}), service.get("spec", {})
            selector = service_spec.get("selector", {})
            if (
                service_meta.get("namespace") != meta.get("namespace")
                or selector.get("statefulset.kubernetes.io/pod-name") != name
            ):
                continue
            selected = [entry for entry in service_spec.get("ports", []) if entry.get("name") == "ssh"]
            if len(selected) == 1 and selected[0].get("nodePort"):
                address, port = status.get("hostIP"), selected[0]["nodePort"]
        ordinal = name.rsplit("-", 1)[-1]
        if not address or not port or not ordinal.isdecimal():
            continue
        host = f"[{address}]" if ":" in address else address
        result[f"{hive['name']}-{ordinal}"] = f"ssh://{user}@{host}:{port}"
    return result if len(result) == len(live) and live else {}


def pod_commands(hives: list[dict[str, Any]], pods: list[dict[str, Any]]) -> dict[str, list[str]]:
    """The start of a command in each pod of a hive, by the label of its saved machine."""
    return {
        f"{hive['name']}-{pod['metadata']['name'].rsplit('-', 1)[-1]}": [
            "kubectl",
            "exec",
            "--namespace",
            pod["metadata"]["namespace"],
            pod["metadata"]["name"],
            "--container",
            container,
            "--",
        ]
        for hive in hives
        for pod, container, _ in ssh_pods(set(hive.get("members", {})), pods)
    }


class Hosts:
    def __init__(self, environ: dict[str, str]) -> None:
        self.environ = environ
        self.catalog: dict[str, dict[str, Any]] = {}
        self.retire_after_refresh: set[str] = set()

    def machines(self) -> list[str]:
        rows: list[dict[str, Any]] = json.loads(run(["herdr", "machine", "list", "--json"], self.environ))
        self.catalog = {row["id"]: row for row in rows if row.get("enabled", True)}
        return ["local", *self.catalog]

    def _cluster(self, kinds: str) -> list[dict[str, Any]]:
        listed = run(
            ["kubectl", "get", kinds, "--all-namespaces", "-o", "json", "--request-timeout=8s"],
            self.environ,
        )
        return cast(list[dict[str, Any]], json.loads(listed).get("items", []))

    @cached_property
    def _pods(self) -> tuple[dict[str, list[str]], str]:
        """The command start of each hive pod, and why the cluster could not be read."""
        try:
            hives = registry.hives(publications.connect(self.environ).redis)
            return pod_commands(hives, self._cluster("pods")), ""
        except Exception as error:
            return {}, f"{type(error).__name__}: {error}"

    def _probe(self, machine_id: str, command: str) -> list[str]:
        return ["agentihooks-pane-probe", command, "--session", self.catalog[machine_id].get("session") or "default"]

    def _remote(self, machine_id: str, command: str, incoming: str | None = None) -> str:
        path_prefix = 'PATH="$PATH:$HOME/.local/bin"'
        remote = f"{path_prefix} {shlex.join(self._probe(machine_id, command))}"
        return run([*ssh(self.catalog[machine_id]["target"]), remote], self.environ, incoming)

    def _read(self, machine_id: str) -> str:
        label = self.catalog[machine_id].get("label", "")
        if machine.pod_hive(label) is None:
            return self._remote(machine_id, "probe")
        pods, unread = self._pods
        if label in pods:
            return run([*pods[label], *self._probe(machine_id, "probe")], self.environ)
        try:
            return self._remote(machine_id, "probe")
        except RuntimeError as refused:
            if not unread:
                raise
            raise RuntimeError(f"{refused}; the cluster did not name its pod: {unread}") from refused

    def observe(self, machine_id: str) -> list[dict[str, Any]]:
        if machine_id == "local":
            return json.loads(run([sys.executable, "-m", "scripts.scheduler.pane_probe", "probe"], self.environ))
        rows: object = json.loads(machine.last_line(self._read(machine_id)))
        if not isinstance(rows, list):
            raise ValueError("the probe answered without a list of panes")
        return cast(list[dict[str, Any]], rows)

    def act(self, machine_id: str, row: dict[str, Any], action: str) -> None:
        if machine_id == "local":
            pane_probe.act(row, action, self.environ)
        else:
            self._remote(machine_id, action, json.dumps(row))

    def notify(self, slug: str, reason: str) -> None:
        run(
            ["agentihooks", "msg", "send", f"master@{slug}", reason],
            {**self.environ, "AGENTIHOOKS_AGENT_NAME": SWARM},
        )

    def slugs(self) -> list[str]:
        return publications.connect(self.environ).slugs()

    def current_targets(self, machine_id: str) -> dict[str, str] | None:
        if machine_id == "local":
            return None
        entry = self.catalog[machine_id]
        label = entry.get("label", "")
        store = publications.connect(self.environ)
        hives = registry.hives(store.redis)
        hive = next((hive for hive in hives if label == hive["name"] or machine.pod_hive(label) == hive["name"]), None)
        now = int(time.time() * 1000)
        if hive is None or not registry.live(hive, now):
            return None
        objects = self._cluster("pods,services")
        pods = [obj for obj in objects if obj.get("kind") == "Pod"]
        services = [obj for obj in objects if obj.get("kind") == "Service"]
        user = urlsplit(str(entry["target"])).username or "worker"
        targets = pod_targets(hive, pods, services, user, now)
        for target in targets.values():
            run([*ssh(target), "herdr status server"], self.environ)
        self.retire_after_refresh = {machine_id} if targets and label not in targets else set()
        return targets or None

    def refresh(self, targets: dict[str, str]) -> None:
        for target in targets.values():
            run([*ssh(target), "herdr status server"], self.environ)
        for label, target in targets.items():
            old = next((entry for entry in self.catalog.values() if entry.get("label") == label), None)
            if old is not None and old.get("target") == target:
                continue
            run([*ssh(target), "herdr status server"], self.environ)
            if old is not None:
                run(["herdr", "machine", "remove", old["id"]], self.environ)
            try:
                run(["herdr", "machine", "add", "--label", label, "--remote-session", "default", target], self.environ)
            except Exception:
                if old is not None:
                    run(
                        [
                            "herdr",
                            "machine",
                            "add",
                            "--label",
                            label,
                            "--remote-session",
                            old.get("session") or "default",
                            old["target"],
                        ],
                        self.environ,
                    )
                raise
        for source in self.retire_after_refresh:
            listed = json.loads(run(["herdr", "machine", "list", "--json"], self.environ))
            current = next((entry for entry in listed if entry["id"] == source), None)
            if current is not None and current.get("target") == self.catalog[source].get("target"):
                run(["herdr", "machine", "remove", source], self.environ)
        self.retire_after_refresh.clear()


def root(environ: dict[str, str]) -> Path:
    return Path(environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks") / "swarm-terminal" / "pane-watch"


def once(environ: dict[str, str]) -> int:
    backend = Hosts(environ)
    watch = Watch(root(environ), backend)
    watch.run_pass()
    at = time.time()
    own = {
        "at": at,
        "findings": [finding.as_dict() | {"measure": finding.measure} for finding in watch.findings()],
    }

    def keep(pipe: Any) -> None:
        """Every machine writes this one key, the only one a hive member's login may, so the others' parts stay."""
        machines = fresh(pipe.get(KEY), at)
        machines.pop(UNNAMED, None)
        pipe.multi()
        pipe.set(KEY, json.dumps({"machines": {**machines, registry.member_name(): own}}), ex=86400)

    publications.connect(environ).redis.transaction(keep, KEY)
    return 0


def evidence(environ: dict[str, str]) -> int:
    for row in Watch(root(environ), Hosts(environ)).last_day():
        print(json.dumps(row))
    return 0
