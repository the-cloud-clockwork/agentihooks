import argparse
import json
import os
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from scripts.packaging.failover_evidence import SCENARIOS, grade, inventory


def docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], check=check, text=True, capture_output=True, timeout=180)


class Drill:
    def __init__(self, network: str, image: str, database: int, fault: str = "") -> None:
        self.network = network
        self.image = image
        self.database = database
        self.fault = fault
        self.containers: list[str] = []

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
            "-e",
            f"FAILOVER_REDIS=redis://redis:6379/{self.database}",
            "-e",
            f"FAILOVER_FAULT={self.fault}",
            "--entrypoint",
            "python",
            self.image,
            "-m",
            "scripts.packaging.failover_host",
            action,
        ]

    def call(self, host: str, action: str) -> dict[str, Any]:
        command = self.command(host, action)
        result = docker(command[0], "--rm", *command[1:], check=False)
        if result.returncode:
            raise RuntimeError(f"{host} {action}: {result.stderr[-3000:]}")
        return json.loads(result.stdout)

    def start(self, host: str) -> str:
        command = self.command(host, "heartbeat")
        container = docker(command[0], "-d", *command[1:]).stdout.strip()
        self.containers.append(container)
        return container

    def stop(self, container: str) -> None:
        docker("kill", container)
        docker("network", "disconnect", self.network, container)

    def run(self, scenario: str) -> dict[str, Any]:
        try:
            workstation = self.start("workstation")
            vm = self.start("vm")
            self.start("fallback")
            seeded = self.call("workstation", "seed")
            drain = self.call("vm", "drain") if scenario == "drain" else {}
            start = time.monotonic()
            self.stop(workstation)
            time.sleep(1.2)
            recovered = self.call("vm", "recover")
            if scenario == "fallback":
                self.stop(vm)
                time.sleep(1.2)
                recovered = self.call("fallback", "recover")
            host = recovered["host"]
            received = self.call(host, "receive")
            returned = self.call("workstation", "return") if scenario == "stale-return" else {}
            elapsed = time.monotonic() - start
            rows = {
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
                status="passed",
                source="observed",
                output="lease holder dispatched pending occurrences",
                details=recovered,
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
            rows["payloads"].update(
                status="passed",
                source="observed",
                output="all payload files read without workstation mounts",
                details={"receipt": received["receipts"]},
            )
            rows["service:inbox"].update(
                status="passed",
                source="observed",
                output="all delivery replies read from Redis inbox",
                details={"receipt": received["receipts"]},
            )
            for master in recovered["masters"]:
                rows[f"master:{master['seat']}"]["details"] = master
            record = {
                "scenario": scenario,
                "lease_seconds": seeded["lease_seconds"],
                "launch_seconds": 75,
                "elapsed": elapsed,
                "rows": list(rows.values()),
                "drain": drain,
                "return": returned,
                "isolation": {"shared": ["redis"], "writable_mounts": [], "workstation": "killed and disconnected"},
            }
            return {**record, "grade": grade(record)}
        finally:
            for container in self.containers:
                docker("rm", "-f", container, check=False)


def fault_run(network: str, image: str, database: int, fault: str) -> dict[str, str]:
    expected = {
        "local-path": "/workstation/payload.py",
        "stale-lease": "scheduler lost its dispatch lock",
        "missing-receipt": "missing payload receipt",
    }[fault]
    try:
        Drill(network, image, database, fault).run("scheduler-death")
    except RuntimeError as error:
        if expected not in str(error):
            raise
        return {"fault": fault, "result": "red", "reason": str(error)}
    raise RuntimeError(f"{fault} planted fault unexpectedly passed")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    image = os.environ["SWARM_SMOKE_IMAGE"]
    name = f"failover-{uuid.uuid4().hex[:12]}"
    args.output.mkdir(parents=True, exist_ok=True)
    docker("network", "create", "--internal", name)
    service = ""
    try:
        service = docker(
            "run",
            "-d",
            "--network",
            name,
            "--network-alias",
            "redis",
            "--entrypoint",
            "redis-server",
            "mirror.gcr.io/library/redis:7",
            "--save",
            "",
            "--appendonly",
            "no",
        ).stdout.strip()
        deadline = time.monotonic() + 30
        while True:
            ready = docker(
                "run",
                "--rm",
                "--network",
                name,
                "--entrypoint",
                "redis-cli",
                "mirror.gcr.io/library/redis:7",
                "-h",
                "redis",
                "ping",
                check=False,
            )
            if ready.stdout.strip() == "PONG":
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("isolated Redis did not become ready")
            time.sleep(0.2)
        faults = ("local-path", "stale-lease", "missing-receipt")
        with ThreadPoolExecutor(max_workers=8) as pool:
            clean = {
                scenario: pool.submit(Drill(name, image, index).run, scenario)
                for index, scenario in enumerate(SCENARIOS, 1)
            }
            planted = {
                fault: pool.submit(fault_run, name, image, index, fault) for index, fault in enumerate(faults, 6)
            }
            errors = []
            for scenario, future in {**clean, **planted}.items():
                try:
                    result = future.result()
                except Exception as error:
                    result = {"error": str(error)}
                    errors.append(f"{scenario}: {error}")
                (args.output / f"{scenario}.json").write_text(json.dumps(result, indent=2) + "\n")
                print(json.dumps({"case": scenario, "result": result.get("grade", result)}, sort_keys=True), flush=True)
            if errors:
                raise RuntimeError("\n".join(errors))
    finally:
        if service:
            docker("rm", "-f", service, check=False)
        docker("network", "rm", name, check=False)


if __name__ == "__main__":
    main()
