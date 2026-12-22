import json
import re
from pathlib import Path
from typing import Any

import yaml

from scripts.ci_executor import CARRIERS
from scripts.ci_executor.carriers import JOBS
from scripts.ci_runner_trust import EXECUTOR_CALL

ROOT = Path(__file__).resolve().parents[1]
EXPORT = "Export the job environment"


def context(job: dict[str, Any]) -> dict[str, Any]:
    return json.loads(re.sub(r"\$\{\{.*?\}\}", "null", job["with"]["command"]))


def is_carried(job: dict[str, Any]) -> bool:
    return job.get("uses") == EXECUTOR_CALL and job["with"].get("recipe") in CARRIERS


def composite(job: dict[str, Any]) -> dict[str, Any]:
    return yaml.safe_load((ROOT / JOBS / context(job)["job"] / "action.yml").read_text())


def exports(steps: list[dict[str, Any]]) -> dict[str, Any]:
    return steps[0].get("env", {}) if steps[0].get("name") == EXPORT else {}


def view(job: dict[str, Any]) -> dict[str, Any]:
    steps: list[dict[str, Any]] = composite(job)["runs"]["steps"]
    env = exports(steps)
    held = {"env": env, "steps": steps[1:]} if env else {"steps": steps}
    return job | held | {"timeout-minutes": context(job)["minutes"]}


def carried(workflow: dict[Any, Any]) -> dict[Any, Any]:
    jobs = {name: view(job) if is_carried(job) else job for name, job in workflow["jobs"].items()}
    return workflow | {"jobs": jobs}
