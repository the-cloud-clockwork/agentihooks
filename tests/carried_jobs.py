import json
import re
from copy import deepcopy
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from scripts import ci_tests_file
from scripts.ci_executor import CARRIERS
from scripts.ci_executor.carriers import JOBS
from scripts.ci_runner_trust import EXECUTOR_CALL

ROOT = Path(__file__).resolve().parents[1]
EXPORT = "Export the job environment"


@cache
def views() -> dict[str, dict[Any, Any]]:
    folder = ROOT / ".github/workflows"
    workflows = {path.name: yaml.safe_load(path.read_text()) or {} for path in sorted(folder.glob("*.y*ml"))}
    return ci_tests_file.view(workflows, json.loads((folder / "trusted-actors.json").read_text()))


def viewed(file: str) -> dict[Any, Any]:
    """Return a workflow with each job it calls in a home lab jobs file read in place of the call."""
    return deepcopy(views()[file])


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
