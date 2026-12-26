"""Live check that the lab's plant command proves a planted test fault, played on a stand in repository and stand in
checks, since a session's machine holds neither the catalog nor a lab."""

import json
import subprocess
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from scripts.ci_lab import plant_grade, plant_proofs
from scripts.ci_lab.digests import GradeInputs, grade_key

REPOSITORY = "https://github.com/acme/widgets"
NAME = "unit.stand-in"
MODULE = "tests/ci_lab/test_stand_in.py"
HEALTHY = "def test_one() -> None:\n    pass\n"
BROKEN = "raise SystemExit\n"
PLANT = {
    "gate": "unit/stand-in",
    "also": ["test-count"],
    "reason": "no worker finished collecting",
    "twin": [{"path": MODULE, "before": "", "after": HEALTHY}],
    "edits": [{"path": MODULE, "before": HEALTHY, "after": BROKEN}],
}
GREEN = {"unit": "success", "test-count": "success"}
RED = {"unit": "failure", "test-count": "failure"}
REFUSED = (
    ({"test-count": "success"}, RED),
    ({"unit": "success"}, RED),
    (GREEN, {**RED, "test-count": "success"}),
    (GREEN, {**RED, "lint": "failure"}),
)
COUNTS = "Units: 0 failed, 0 lost, 1 passed\n"
RETRIED = "- passed only on its retry test `test-v1-stand-in`\n"
RETRY_PLANT: dict[str, object] = {**{key: value for key, value in PLANT.items() if key != "also"}, "retry": True}
PASSED = {"unit": "success"}
NAMED = (False, True)
RETRY_REFUSED: tuple[tuple[dict[str, str], dict[str, str], tuple[bool, bool]], ...] = (
    (PASSED, PASSED, (False, False)),
    (PASSED, PASSED, (True, True)),
    (PASSED, {"unit": "failure"}, NAMED),
    ({}, PASSED, NAMED),
)


def proven() -> bool:
    """Whether a pair whose twin runs its test and whose plant fails on each named gate is proven, and one with a
    missing twin verdict, a named gate that stays green or a failed gate it does not name is refused."""
    with _planted(PLANT) as root:
        return graded(root, GREEN, RED) and not any(graded(root, green, red) for green, red in REFUSED)


def retry_proven() -> bool:
    """Whether a pair whose plant passes only on its retry is proven, and one whose lab names no retry, names one on
    the twin, fails the plant or gives the twin no verdict is refused."""
    with _planted(RETRY_PLANT) as root:
        return graded(root, PASSED, PASSED, NAMED) and not any(graded(root, *answer) for answer in RETRY_REFUSED)


@contextmanager
def _planted(plant: Mapping[str, object]) -> Generator[Path]:
    """A repository that holds the plant in its catalog."""
    with TemporaryDirectory() as folder:
        root = Path(folder)
        catalog = root / plant_proofs.CATALOG
        catalog.mkdir(parents=True)
        (catalog / f"{NAME}.json").write_text(json.dumps(plant))
        _git(root, "init", "-q")
        _git(root, "add", ".")
        _git(root, "commit", "-qm", "Seed")
        yield root


def graded(
    root: Path, green: Mapping[str, str], red: Mapping[str, str], retried: tuple[bool, bool] = (False, False)
) -> bool:
    """Whether the pair is proven by a lab that answers the twin and the plant with these verdicts, and whose checks
    name a retry on the twin and on the plant as `retried` says."""
    base = _git(root, "rev-parse", "HEAD").strip()

    def fetch(path: str, timeout_s: float) -> Mapping[str, Any]:
        head = path.split("/")[4]
        module = _git(root, "ls-tree", "--name-only", head, "--", MODULE).strip()
        planted = bool(module) and _git(root, "show", f"{head}:{MODULE}") == BROKEN
        gates: Mapping[str, str] = red if planted else green if module else {}
        run = grade_key(GradeInputs(REPOSITORY, head, base, "pull_request", base))
        rows = {**gates, "required": "failure" if "failure" in gates.values() else "success"}
        summary = COUNTS + (RETRIED if retried[planted] else "")
        return {"check_runs": [_check(name, conclusion, run, summary) for name, conclusion in rows.items()]}

    def push(root: Path, pair: plant_proofs.Pair, head: str, repository: str) -> None:
        """The stand in checks read each commit from the repository itself."""

    ports = plant_grade.Ports(fetch, lambda seconds: None, lambda: 0.0, push)
    try:
        plant_grade.prove(root, NAME, "HEAD", REPOSITORY, ports)
    except (ValueError, KeyError):
        return False
    return True


def _check(name: str, conclusion: str, run: str, summary: str) -> dict[str, Any]:
    return {
        "name": f"lab/{name}",
        "conclusion": conclusion,
        "external_id": run,
        "status": "completed",
        "output": {"text": PLANT["reason"], "summary": summary},
        "html_url": f"{REPOSITORY}/runs/{name}",
    }


def _git(root: Path, *arguments: str) -> str:
    identity = ("-c", "user.name=Check", "-c", "user.email=check@example.invalid", "-c", "commit.gpgsign=false")
    command = ["git", "-C", str(root), *identity, *arguments]
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=60).stdout
