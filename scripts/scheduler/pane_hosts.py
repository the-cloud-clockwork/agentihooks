import json
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from hooks.secrets import redact
from scripts.hive import machine, registry
from scripts.inbox.cli import SWARM
from scripts.scheduler import pane_probe
from scripts.scheduler.pane_watch import Watch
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


def pod_targets(
    hive: dict[str, Any], pods: list[dict[str, Any]], services: list[dict[str, Any]], user: str, now_ms: int
) -> dict[str, str]:
    live = set(registry.live_members(hive, now_ms))
    result: dict[str, str] = {}
    for pod in pods:
        meta, spec, status = pod.get("metadata", {}), pod.get("spec", {}), pod.get("status", {})
        name = meta.get("name", "")
        if name not in live or meta.get("deletionTimestamp") or status.get("phase") != "Running":
            continue
        ports = [
            port
            for container in spec.get("containers", [])
            for port in container.get("ports", [])
            if port.get("name") == "ssh"
        ]
        if len(ports) != 1:
            continue
        address, port = status.get("podIP"), ports[0].get("containerPort")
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


class Hosts:
    def __init__(self, environ: dict[str, str]) -> None:
        self.environ = environ
        self.catalog: dict[str, dict[str, Any]] = {}
        self.retire_after_refresh: set[str] = set()

    def machines(self) -> list[str]:
        rows: list[dict[str, Any]] = json.loads(run(["herdr", "machine", "list", "--json"], self.environ))
        self.catalog = {row["id"]: row for row in rows if row.get("enabled", True)}
        return ["local", *self.catalog]

    def _remote(self, machine_id: str, command: str, incoming: str | None = None) -> str:
        entry = self.catalog[machine_id]
        argv = [
            "agentihooks-pane-probe",
            command,
            "--session",
            entry.get("session") or "default",
        ]
        path_prefix = 'PATH="$PATH:$HOME/.local/bin"'
        return run([*ssh(entry["target"]), f"{path_prefix} {shlex.join(argv)}"], self.environ, incoming)

    def observe(self, machine_id: str) -> list[dict[str, Any]]:
        if machine_id == "local":
            return json.loads(run([sys.executable, "-m", "scripts.scheduler.pane_probe", "probe"], self.environ))
        rows: object = json.loads(machine.last_line(self._remote(machine_id, "probe")))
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
        objects = json.loads(
            run(
                ["kubectl", "get", "pods,services", "--all-namespaces", "-o", "json", "--request-timeout=8s"],
                self.environ,
            )
        ).get("items", [])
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
    store = publications.connect(environ)
    payload = json.dumps(
        {
            "at": time.time(),
            "findings": [finding.as_dict() | {"measure": finding.measure} for finding in watch.findings()],
        }
    )
    store.redis.set("swarm:pane-watch", payload, ex=86400)
    return 0


def evidence(environ: dict[str, str]) -> int:
    for row in Watch(root(environ), Hosts(environ)).last_day():
        print(json.dumps(row))
    return 0
