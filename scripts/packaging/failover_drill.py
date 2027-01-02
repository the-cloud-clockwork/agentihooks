import argparse
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Thread
from typing import Any

from scripts.packaging.failover_evidence import SCENARIOS, EvidenceError, crons, grade, inventory

FAULTS = ("local-path", "stale-lease", "missing-receipt", "fixture-live", "missing-duty")
PORT = 4222
STORES = (
    f"for port in $(seq {PORT} {PORT + len(SCENARIOS) + len(FAULTS)}); do "
    'nats-server --jetstream --port "$port" --store_dir "/tmp/$port" & done; wait'
)
HALTED = Event()
SYSTEM = Path("/proc")
LONGEST_SECONDS = 660
DRAIN_SECONDS = 10
DUE_SECONDS = 60
HOLDER_SECONDS = 90
HOLDER_LOOKS = 3
FOLLOWED: list[tuple[str, subprocess.Popen[bytes], Path]] = []


def docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    if HALTED.is_set():
        raise SystemExit(143)
    return subprocess.run(["docker", *args], check=check, text=True, capture_output=True, timeout=180)


def due_wait(recovered: dict[str, Any], phase: float) -> float:
    waited = recovered.get("due_wait")
    if (
        isinstance(waited, bool)
        or not isinstance(waited, int | float)
        or not 0 <= waited <= DUE_SECONDS
        or waited > phase
    ):
        raise EvidenceError(f"impossible wait for a due minute: {waited!r} in a recovery of {phase:.1f}s")
    return waited


class Drill:
    def __init__(self, network: str, image: str, case: int, fault: str = "") -> None:
        self.network, self.image, self.case, self.fault = network, image, case, fault
        self.containers: list[str] = []
        self.steps: list[str] = []
        self.dispatches: list[dict[str, Any]] = []
        self.slowest: dict[str, Any] = {"seconds": 0.0, "step": ""}

    def heard(self, step: str, said: str) -> dict[str, Any]:
        reading: dict[str, Any] = json.loads(said)
        seconds = reading.pop("slowest_answer", 0.0)
        if seconds > self.slowest["seconds"]:
            self.slowest = {"seconds": seconds, "step": step}
        return reading

    def command(self, host: str, action: str) -> list[str]:
        return [
            "run",
            "--network",
            self.network,
            "--hostname",
            host,
            "--read-only",
            "--tmpfs",
            "/tmp",
            "--label",
            f"agentihooks.failover={self.network}",
            "-e",
            "AGENTIHOOKS_BUS=nats",
            "-e",
            f"AGENTIHOOKS_BUS_URL=nats://nats:{PORT + self.case}",
            "-e",
            "AGENTIHOOKS_SWARM_STORE=records",
            "-e",
            "AGENTIHOOKS_SWARM_STORE_CREATE=1",
            "-e",
            f"FAILOVER_FAULT={self.fault}",
            "--entrypoint",
            "python",
            self.image,
            "-m",
            "workstation_failover.host",
            action,
        ]

    def call(self, host: str, action: str) -> dict[str, Any]:
        command = self.command(host, action)
        start = time.monotonic()
        result = docker(command[0], "--rm", *command[1:], check=False)
        self.steps.append(f"{host} {action} {time.monotonic() - start:.1f}s")
        if result.returncode:
            raise RuntimeError(f"{host} {action}: {result.stderr[-3000:]}")
        reading = self.heard(f"{host} {action}", result.stdout)
        if action in ("dispatch", "recover", "resume"):
            self.dispatches.append({"host": host, "action": action, "result": reading})
        return reading

    def start(self, host: str, action: str = "heartbeat") -> str:
        command = self.command(host, action)
        container = docker(command[0], "-d", *command[1:]).stdout.strip()
        self.containers.append(container)
        return container

    def stop(self, container: str) -> None:
        killed = docker("kill", container, check=False)
        if killed.returncode:
            last = docker("logs", "--tail", "50", container, check=False)
            raise RuntimeError(f"cannot kill {container}: {killed.stderr.strip()}; it said: {last.stderr[-3000:]}")
        docker("network", "disconnect", self.network, container)

    def restart(self, container: str, action: str) -> dict[str, Any]:
        docker("network", "connect", self.network, container)
        docker("start", container)
        result = docker("exec", container, "python", "-m", "workstation_failover.host", action, check=False)
        if result.returncode:
            raise RuntimeError(f"returning {action}: {result.stderr[-3000:]}")
        return self.heard(f"returning {action}", result.stdout)

    def isolation(self, workstation: str) -> dict[str, Any]:
        hosts: list[dict[str, Any]] = json.loads(docker("inspect", *self.containers).stdout)
        mounts = [mount for host in hosts for mount in host["Mounts"] if mount["RW"]]
        sources = [mount["Source"] for mount in mounts]
        source = next(host for host in hosts if host["Id"] == workstation)
        running, connected = source["State"]["Running"], self.network in source["NetworkSettings"]["Networks"]
        states = {(True, True): "reachable", (False, False): "killed and disconnected"}
        services = docker(
            "ps",
            "--filter",
            f"label=agentihooks.failover={self.network}",
            "--filter",
            "label=agentihooks.failover.service",
            "--format",
            '{{.Label "agentihooks.failover.service"}}',
        )
        return {
            "shared": sorted(services.stdout.split()),
            "writable_mounts": sorted(
                {mount["Source"] for mount in mounts if mount["Type"] == "bind" or sources.count(mount["Source"]) > 1}
            ),
            "workstation": states.get((running, connected), f"running {running}, connected {connected}"),
        }

    def holder(self) -> tuple[str, dict[str, Any]]:
        holder = self.start("workstation", "hold")
        before = len(self.steps)
        deadline = time.monotonic() + HOLDER_SECONDS
        while not (ready := self.call("vm", "ready"))["holder"]:
            looks = self.steps[before:]
            if len(looks) >= HOLDER_LOOKS and time.monotonic() >= deadline:
                raise RuntimeError(
                    f"scheduler holder never acquired its lease in {len(looks)} looks: {', '.join(looks)}"
                )
            time.sleep(0.1)
        return holder, ready["holder"]

    def exercise(self, scenario: str) -> dict[str, Any]:
        workstation, vm = self.start("workstation"), self.start("vm")
        self.start("fallback")
        seeded = self.call("workstation", "seed")
        holder, lease_receipt = self.holder()
        drain: dict[str, Any] = {}
        start = time.monotonic()
        if scenario == "drain":
            drain = {**self.call("vm", "drain"), **self.call("workstation", "graceful")}
            docker("stop", "--time", "5", holder)
            recovered = self.call("vm", "resume")
            drain["source_reachable"] = (
                docker("inspect", "--format", "{{.State.Running}}", workstation).stdout.strip() == "true"
            )
        else:
            self.stop(holder)
            if scenario != "scheduler-death":
                self.stop(workstation)
                time.sleep(1.2)
            recovered = self.call("vm", "dispatch" if scenario == "scheduler-death" else "recover")
        phases = [time.monotonic() - start]
        due_waits = [due_wait(recovered, phases[0])]
        if scenario == "fallback":
            self.call("vm", "receive")
            start = time.monotonic()
            self.stop(vm)
            time.sleep(1.2)
            recovered = self.call("fallback", "recover")
            phases.append(time.monotonic() - start)
            due_waits.append(due_wait(recovered, phases[1]))
        target = "fallback" if scenario == "fallback" else "vm"
        received = self.call(target, "receive")
        isolation = self.isolation(workstation)
        returned = self.restart(workstation, "return") if scenario == "stale-return" else {}
        death = {
            "container": holder,
            "lease": lease_receipt,
            "running": docker("inspect", "--format", "{{.State.Running}}", holder).stdout.strip() == "true",
        }
        return {
            "target": target,
            "isolation": isolation,
            "seeded": seeded,
            "recovered": recovered,
            "received": received,
            "drain": drain,
            "return": returned,
            "death": death,
            "phases": phases,
            "due_waits": due_waits,
        }

    def evidence(self, scenario: str, observed: dict[str, Any]) -> dict[str, Any]:
        recovered, received = observed["recovered"], observed["received"]
        host = observed["target"]
        rows: dict[str, dict[str, Any]] = {
            duty: {
                "duty": duty,
                "host": host,
                "source": "fixture",
                "status": "unproven",
                "command": "independent container contract",
                "output": "live activation observation required",
                "at": time.time(),
                "details": {},
            }
            for duty in inventory()
        }
        rows["scheduler"].update(
            status="passed", source="observed", output="lease holder dispatched pending occurrences", details=recovered
        )
        for receipt in received["receipts"]:
            rows[f"cron:{receipt['duty']}"].update(
                status="passed",
                source="observed",
                output="independent host read payload and replied through inbox",
                details={
                    **receipt,
                    "occurrence": receipt["delivery"].split(":")[0],
                    "disposition": "isolated equivalent occurrence; live duty execution remains required",
                },
            )
        for duty in ("payloads", "service:inbox"):
            rows[duty].update(
                status="passed",
                source="observed",
                output="independent payload replies retained",
                details={"receipt": received["receipts"]},
            )
        for service, receipt in self.call(host, "services").items():
            if service in ("host", "at"):
                continue
            rows[f"service:{service}"].update(
                status="passed", source="observed", output="independent service answered", details=receipt
            )
        for master in recovered["masters"]:
            rows[f"master:{master['seat']}"]["details"] = master
        if self.fault == "fixture-live":
            rows["service:brain"].update(
                status="passed", output="fixture answer offered as live", details={"receipt": "fixture-only"}
            )
        if self.fault == "missing-duty":
            del rows[f"cron:{crons()[0]}"]
        return {
            "scenario": scenario,
            "lease_seconds": observed["seeded"]["lease_seconds"],
            "launch_seconds": 45,
            "elapsed": max(
                phase - waited for phase, waited in zip(observed["phases"], observed["due_waits"], strict=True)
            ),
            "phases": observed["phases"],
            "due_waits": observed["due_waits"],
            "rows": list(rows.values()),
            "drain": observed["drain"],
            "return": observed["return"],
            "death": observed["death"],
            "seat_replies": received["replies"],
            "isolation": observed["isolation"],
        }

    def run(self, scenario: str) -> dict[str, Any]:
        try:
            record = self.evidence(scenario, self.exercise(scenario))
            record["slowest_answer"] = self.slowest
            try:
                return {**record, "grade": grade(record)}
            except EvidenceError as error:
                phases = ", ".join(f"{phase:.1f}s" for phase in record["phases"])
                waits = ", ".join(f"{waited:.1f}s" for waited in record["due_waits"])
                late = f"slowest answer {self.slowest['seconds']:.1f}s in {self.slowest['step']}; "
                raise EvidenceError(
                    f"{error}; phases {phases}; steps {', '.join(self.steps)}; waited for a due minute {waits}; "
                    f"{late if self.slowest['step'] else ''}counted {record['elapsed']:.1f}s"
                ) from error
        except Exception as error:
            error.add_note(
                json.dumps({"steps": self.steps, "dispatches": self.dispatches, "slowest_answer": self.slowest})
            )
            raise
        finally:
            for container in self.containers:
                docker("rm", "-f", "-v", container, check=False)


def fault_run(network: str, image: str, case: int, fault: str) -> dict[str, str]:
    expected = {
        "local-path": "/workstation/payload.py",
        "stale-lease": "scheduler lost its dispatch lock",
        "missing-receipt": "missing payload receipt",
        "fixture-live": "fixture cannot prove live",
        "missing-duty": "missing, duplicate or unknown inventory row",
    }[fault]
    try:
        Drill(network, image, case, fault).run("scheduler-death")
    except (RuntimeError, EvidenceError) as error:
        if expected not in str(error):
            raise
        return {"fault": fault, "result": "red", "reason": str(error)}
    raise RuntimeError(f"{fault} planted fault unexpectedly passed")


def finish_logs() -> None:
    while FOLLOWED:
        container, follower, kept = FOLLOWED[-1]
        try:
            try:
                subprocess.run(["docker", "kill", container], check=False, capture_output=True, timeout=DRAIN_SECONDS)
                follower.wait(timeout=DRAIN_SECONDS)
            except subprocess.TimeoutExpired:
                follower.kill()
                follower.wait(timeout=DRAIN_SECONDS)
                print("the kept message server log may miss its last lines", file=sys.stderr)
            from hooks.secrets import redact

            redacted = kept.with_suffix(".redacted")
            redacted.write_text(redact(redact(kept.read_text(), mode="strict"), mode="memory"))
            redacted.replace(kept)
        except Exception:
            try:
                kept.unlink(missing_ok=True)
            except OSError:
                kept.write_bytes(b"")
            print("message server log removed: could not safely retain its contents", file=sys.stderr)
        FOLLOWED.pop()


def cleanup_resources(name: str) -> None:
    finish_logs()
    label = f"label=agentihooks.failover={name}"
    for kind in ("container", "network"):
        found = subprocess.run(
            ["docker", kind, "ls", "-q", *(["-a"] if kind == "container" else []), "--filter", label],
            text=True,
            capture_output=True,
            timeout=20,
        )
        identifiers = found.stdout.split()
        if identifiers:
            command = ["docker", kind, "rm", *(["-f", "-v"] if kind == "container" else []), *identifiers]
            subprocess.run(command, check=False, capture_output=True, timeout=30)


def install_cleanup(name: str) -> None:
    def terminate(signum: int, frame: Any) -> None:
        HALTED.set()
        cleanup_resources(name)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)


def follow_log(container: str, kept: Path) -> None:
    with kept.open("w") as log:
        follower = subprocess.Popen(
            ["docker", "logs", "--follow", "--timestamps", container], stdout=log, stderr=subprocess.STDOUT
        )
    FOLLOWED.append((container, follower, kept))


def machine_load() -> dict[str, str]:
    load: dict[str, str] = {}
    for source in ("loadavg", "pressure/cpu", "pressure/io", "pressure/memory"):
        try:
            load[source] = (SYSTEM / source).read_text().strip()
        except OSError as error:
            load[source] = f"unreadable: {error.strerror}"
    return load


def watch_load(kept: Path, stopped: Callable[[float], bool]) -> None:
    with kept.open("w", buffering=1) as readings:
        for _ in range(LONGEST_SECONDS):
            readings.write(json.dumps({"at": time.time(), **machine_load()}) + "\n")
            if stopped(1):
                return


@contextmanager
def watched_load(kept: Path) -> Generator[None]:
    stopped = Event()
    watcher = Thread(target=watch_load, args=(kept, stopped.wait), name="machine-load", daemon=True)
    watcher.start()
    try:
        yield
    finally:
        stopped.set()
        watcher.join()


def start_services(name: str, image: str, output: Path) -> None:
    server_log = output / "message-server.log"
    server_log.touch()
    common = ["run", "-d", "--network", name, "--label", f"agentihooks.failover={name}"]
    nats = docker(
        *common,
        "--label",
        "agentihooks.failover.service=nats",
        "--network-alias",
        "nats",
        "--entrypoint",
        "sh",
        "mirror.gcr.io/library/nats:2.15.4-alpine",
        "-c",
        STORES,
    )
    follow_log(nats.stdout.strip(), server_log)
    cluster = docker(
        *common,
        "--label",
        "agentihooks.failover.service=cluster",
        "--network-alias",
        "cluster",
        "--hostname",
        "cluster",
        "--tmpfs",
        "/data:mode=1777",
        "--tmpfs",
        "/tmp",
        "-e",
        "AGENTIHOOKS_DEPLOYMENT=local",
        "-e",
        "LEDGER_DIR=/data",
        "-e",
        "LEDGER_HOST=0.0.0.0",
        "-e",
        "LEDGER_PORT=8765",
        "-e",
        "SWARM_RELOAD=0",
        "-e",
        "SWARM_ALLOWED_HOSTS=cluster:8765",
        "-e",
        "AGENTIHOOKS_BUS=nats",
        "-e",
        f"AGENTIHOOKS_BUS_URL=nats://nats:{PORT}",
        "-e",
        "AGENTIHOOKS_SWARM_STORE=records",
        "-e",
        "AGENTIHOOKS_SWARM_STORE_CREATE=1",
        "--entrypoint",
        "python",
        image,
        "-m",
        "workstation_failover.services",
    )
    deadline = time.monotonic() + 30
    while True:
        running = docker("inspect", "--format", "{{.State.Running}}", cluster.stdout.strip()).stdout.strip()
        if running != "true":
            logs = docker("logs", cluster.stdout.strip(), check=False)
            raise RuntimeError(f"isolated cluster exited: {logs.stdout[-3000:]} {logs.stderr[-3000:]}")
        probe = docker(
            "run",
            "--rm",
            "--network",
            name,
            "--label",
            f"agentihooks.failover={name}",
            "--entrypoint",
            "python",
            image,
            "-c",
            "import urllib.request; urllib.request.urlopen('http://cluster:8765/healthz', timeout=2).read()",
            check=False,
        )
        if probe.returncode == 0:
            return
        if time.monotonic() >= deadline:
            logs = docker("logs", cluster.stdout.strip(), check=False)
            raise RuntimeError(f"isolated services did not become ready: {logs.stdout[-3000:]} {logs.stderr[-3000:]}")
        time.sleep(0.2)


def suite(name: str, image: str, output: Path) -> None:
    with ThreadPoolExecutor(max_workers=len(SCENARIOS) + len(FAULTS)) as pool:
        clean = {
            scenario: pool.submit(Drill(name, image, index).run, scenario)
            for index, scenario in enumerate(SCENARIOS, 1)
        }
        planted = {fault: pool.submit(fault_run, name, image, index, fault) for index, fault in enumerate(FAULTS, 6)}
        errors: list[str] = []
        for scenario, future in {**clean, **planted}.items():
            try:
                result: dict[str, Any] = future.result()
            except Exception as error:
                result = {"error": str(error)}
                if hasattr(error, "__notes__"):
                    result["diagnostics"] = error.__notes__
                errors.append(f"{scenario}: {error}")
            (output / f"{scenario}.json").write_text(json.dumps(result, indent=2) + "\n")
            print(json.dumps({"case": scenario, "result": result.get("grade", result)}, sort_keys=True))
        if errors:
            raise RuntimeError("\n".join(errors))


def cleanup_proof(image: str, output: Path) -> None:
    name = f"failover-interrupt-{uuid.uuid4().hex[:12]}"
    module = "scripts.packaging.failover_drill"
    try:
        result = subprocess.run(
            [sys.executable, "-m", module, "--output", str(output), "--interrupt-proof"],
            env={**os.environ, "FAILOVER_DRILL_NAME": name},
            text=True,
            capture_output=True,
            timeout=45,
        )
        if result.returncode != 143:
            raise RuntimeError(f"interruption proof exited {result.returncode}: {result.stderr[-2000:]}")
        for kind in ("container", "network"):
            scope = ["-a"] if kind == "container" else []
            if docker(kind, "ls", "-q", *scope, "--filter", f"label=agentihooks.failover={name}").stdout.strip():
                raise RuntimeError(f"interruption leaked a {kind}")
    finally:
        cleanup_resources(name)
    (output / "interruption.json").write_text(json.dumps({"signal": "SIGTERM", "exit": 143, "remaining": 0}) + "\n")


def automation_proof(name: str, image: str, output: Path) -> None:
    from scripts.packaging.automation_drill import run

    run(name, image, output)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--interrupt-proof", action="store_true")
    args = parser.parse_args()
    image = os.environ["SWARM_SMOKE_IMAGE"]
    name = os.environ.get("FAILOVER_DRILL_NAME") or f"failover-{uuid.uuid4().hex[:12]}"
    args.output.mkdir(parents=True, exist_ok=True)
    install_cleanup(name)
    docker("network", "create", "--internal", "--label", f"agentihooks.failover={name}", name)
    try:
        if args.interrupt_proof:
            Drill(name, image, 0).start("workstation")
            os.kill(os.getpid(), signal.SIGTERM)
        else:
            with watched_load(args.output / "machine-load.jsonl"):
                start_services(name, image, args.output)
                suite(name, image, args.output)
                automation_proof(name, image, args.output)
    finally:
        cleanup_resources(name)
    if not args.interrupt_proof:
        cleanup_proof(image, args.output)


if __name__ == "__main__":
    main()
