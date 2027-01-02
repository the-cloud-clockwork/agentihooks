import json
import time
from pathlib import Path
from typing import Any

from scripts.packaging.failover_evidence import EvidenceError

STAGES = ("recovery", "spare", "no-preference", "headless", "no-preference-headless", "launch", "forced")
WORKERS = ["worker-one", "worker-two"]
SILENT_SECONDS = 20


def validate_stage(row: dict[str, Any], worker_cap: int) -> None:
    candidates = {hive["id"]: hive for hive in row.get("candidates", [])}
    if set(candidates) != {"workstation", "automation", *WORKERS} or any(
        "master" not in candidates[worker]["excluded"] for worker in WORKERS
    ):
        raise EvidenceError("automation: missing registry candidates or worker exclusions")
    if candidates["automation"].get("cap") != worker_cap:
        raise EvidenceError("automation: unexpected worker capacity")
    if row["stage"] in ("headless", "no-preference-headless") and not row.get("fallback"):
        raise EvidenceError("automation: headless fallback was not exercised")
    if row.get("selected") != ["automation"] or row.get("workers") != WORKERS:
        raise EvidenceError(f"automation: {row['stage']} must choose automation once and no worker")


def validate(record: dict[str, Any], worker_cap: int = 0) -> dict[str, str]:
    isolation = record.get("isolation", {})
    if isolation != {"workstation": "killed and disconnected", "writable_mounts": [], "shared": ["cluster", "nats"]}:
        raise EvidenceError("automation: workstation must be lost with no shared writable dependency")
    if record.get("workers") != WORKERS:
        raise EvidenceError("automation: both worker hives must be observed")
    stages = record.get("stages", [])
    if [row["stage"] for row in stages] != list(STAGES):
        raise EvidenceError("automation: missing or duplicate fallback stage")
    for row in stages:
        validate_stage(row, worker_cap)
    unavailable = record.get("unavailable", {})
    if unavailable.get("selected") != [] or not unavailable.get("reason"):
        raise EvidenceError("automation: workers must refuse when automation is unavailable")
    successors = record.get("successors", [])
    if len(successors) != 1 or successors[0].get("hive") != "automation" or not successors[0].get("execution"):
        raise EvidenceError("automation: exactly one successor must run on automation")
    if not record.get("fenced") or len(record.get("moved", [])) != 1:
        raise EvidenceError("automation: predecessor must be fenced and moved once")
    if record.get("repeat") != []:
        raise EvidenceError("automation: repeated recovery moved a master again")
    return {"automation": "passed", "live_login": "unproven"}


def run(network: str, image: str, output: Path) -> None:
    from scripts.packaging.failover_drill import Drill, docker

    drill = Drill(network, image, 0)
    original = drill.command

    def command(host: str, action: str) -> list[str]:
        args = original(host, action)
        args[-2] = "workstation_failover.automation"
        return args

    drill.command = command
    record: dict[str, Any] = {}
    try:
        workstation = drill.start("workstation")
        for host in (*WORKERS, "automation"):
            drill.start(host)
        drill.call("workstation", "seed")
        deadline = time.monotonic() + 15
        while not drill.call("automation", "ready")["ready"]:
            if time.monotonic() >= deadline:
                raise RuntimeError("automation: fixture hives did not register")
            time.sleep(0.1)
        drill.stop(workstation)
        time.sleep(SILENT_SECONDS + 0.2)
        record = drill.call("automation", "prove")
        record["isolation"] = drill.isolation(workstation)
        record["grade"] = validate(record)
    except Exception as error:
        record["error"] = str(error)
        raise
    finally:
        (output / "automation.json").write_text(json.dumps({**record, "steps": drill.steps}, indent=2) + "\n")
        for container in drill.containers:
            docker("rm", "-f", "-v", container, check=False)
    print(json.dumps({"case": "automation", "result": record["grade"]}, sort_keys=True))
