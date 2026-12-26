"""Live check that every job of the release gate that downloads the commit may run longer than the slowest measured
download and the slowest measured work of that job together, read from the workflows of this checkout."""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
SLOWEST_CHECKOUT_SECONDS = 323
WORK_SECONDS = {
    "install-smoke": 130,
    "semgrep / feature-tests": 59,
    "semgrep / charts": 61,
    "hierarchy-cpu / input-key": 25,
    "hierarchy-cpu / grade": 26,
    "worker-image / worker-image-compare": 27,
    "tick-pattern-tree": 18,
    "kind-due": 23,
    "coverage-baseline": 46,
    "mutation-replan": 68,
    "flake-budget": 23,
    "brain-smoke / smoke": 165,
    "reuse": 25,
    "writer-lock / inputs": 13,
}
FEW_FILES = frozenset({"select", "test-summary"})
NOT_IN_A_GATE = frozenset({"ledger-load / compare-grade"})
PINNED_BY_THE_RELEASED_GRADER = frozenset({"gate-required"})


def _jobs(root: Path, file: str, prefix: str = "") -> Iterator[tuple[str, dict[str, Any]]]:
    workflow = yaml.safe_load((root / ".github/workflows" / file).read_text())
    for name, job in workflow["jobs"].items():
        called = str(job.get("uses", ""))
        if called.startswith("./"):
            yield from _jobs(root, Path(called).name, f"{prefix}{name} / ")
        else:
            yield prefix + name, job


def short(root: Path = ROOT) -> list[str]:
    """Name the gate jobs at the root whose limit one slow download of the commit and their work use up."""
    exempt = FEW_FILES | NOT_IN_A_GATE | PINNED_BY_THE_RELEASED_GRADER
    return [
        name
        for name, job in _jobs(root, "test.yml")
        if name not in exempt
        and (minutes := re.findall(r"\b\d+\b", str(job.get("timeout-minutes", ""))))
        and any(str(step.get("uses", "")).startswith("actions/checkout@") for step in job.get("steps", ()))
        and min(map(int, minutes)) * 60 <= SLOWEST_CHECKOUT_SECONDS + WORK_SECONDS.get(name, 0)
    ]


def held(root: Path = ROOT) -> bool:
    """Whether no gate job at the root is cut by its own limit during one slow download of the commit."""
    return not short(root)
