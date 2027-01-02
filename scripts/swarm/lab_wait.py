"""Lab waits: a wait on a check run, such as a lab or lab shadow gate's, ends when GitHub reports it completed, and a
wait on a lab grade url ends when the lab closes its grades, or its lint check for an explicit #lint target."""

import json
import re
from typing import Any
from urllib.request import urlopen

from scripts.ci_lab import contract
from scripts.swarm import run_wait

CHECK_URL = re.compile(
    r"https://github\.com/([\w.-]+/[\w.-]+)/(?:runs/([0-9]+)|pull/[0-9]+/checks\?check_run_id=([0-9]+))"
)
GRADE_URL = re.compile(r"https?://[^\s?#]+/grades/[0-9a-f]{40}(?:[0-9a-f]{24})?(?:#lint)?")
TIMEOUT_S = 3
PASSED = ("success", "neutral", "skipped")


def address(url: str) -> str:
    """Where a grade url is read: on the metrics port of the host it names, without its own port and path prefix, since
    a hosted lab closes the lease port its urls name to the swarm; a url naming no valid port raises ValueError."""
    plain = url.removesuffix("#lint")
    return contract.grade_url(plain, plain.rsplit("/", 1)[-1])


def grades(url: str) -> list[dict[str, Any]]:
    """Every grade the lab serves for the head a grade url names, as its GET /grades/<sha> route answers."""
    with urlopen(address(url), timeout=TIMEOUT_S) as reply:
        doc: Any = json.loads(reply.read())
    found: Any = doc.get("grades") if isinstance(doc, dict) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if not isinstance(found, list):
        raise ValueError("lab grades document carries no grades")
    return found  # pyright: ignore[reportUnknownVariableType]


def _lint_resolution(live: list[dict[str, Any]], outcome: str) -> str:
    checks = [grade.get("checks", {}).get("lint", {}) for grade in live]
    completed = [check.get("conclusion") for check in checks if check.get("status") == "completed"]
    if any(conclusion not in (None, "success") for conclusion in completed):
        return f"{outcome}, now red; failed lint"
    if checks and len(completed) == len(checks) and all(conclusion == "success" for conclusion in completed):
        return f"{outcome}, now green"
    return ""


def grade_resolution(target: str) -> str:
    """What ended the wait on the lab grade at target, in plain words, or '' while a live grade of its head is open."""
    outcome = f"lab grade {target}"
    try:
        found = grades(target)
    except (OSError, ValueError):
        return ""
    lint_only = target.endswith("#lint")
    if lint_only:
        head = target.removesuffix("#lint").rsplit("/", 1)[-1]
        found = [grade for grade in found if grade.get("head") == head and grade.get("graded_commit", head) == head]
    live = [grade for grade in found if not (grade.get("superseded") or grade.get("expired"))]
    if any(grade.get("expired") for grade in found) and not live:
        return f"{outcome}, closed; the lab expired its grade state, so read its check runs on GitHub"
    if found and not live:
        return f"{outcome}, superseded; a newer head replaced it"
    if lint_only:
        return _lint_resolution(live, outcome)
    if not live or any(grade.get("conclusion") is None for grade in live):
        return ""
    if all(grade.get("conclusion") == "success" for grade in live):
        return f"{outcome}, now green"
    failed: set[str] = set()
    for grade in live:
        checks: dict[str, dict[str, Any]] = grade.get("checks") or {}
        failed.update(name for name, check in checks.items() if check.get("conclusion") not in PASSED)
    return f"{outcome}, now red; failed {', '.join(sorted(failed)) or 'with no failed check named'}"


def resolution(target: str) -> str:
    """What ended the wait on the check run or lab grade at target, in plain words, or '' while it still holds."""
    if GRADE_URL.fullmatch(target):
        return grade_resolution(target)
    outcome = f"lab check {target}"
    found = CHECK_URL.fullmatch(target)
    if found is None:
        return f"{outcome}, not a check run url; wait on a check run url"
    repo, plain, pulled = found.groups()
    try:
        check = run_wait.read(f"repos/{repo}/check-runs/{plain or pulled}", "waits.lab")
    except run_wait.Unreachable as error:
        return f"{outcome}, missing; GitHub has no such check run" if "HTTP 404" in str(error) else ""
    if check.get("status") != "completed":
        return ""
    if check.get("conclusion") == "success":
        return f"{outcome}, now green"
    gate = str(check.get("name")).split("/", 1)[-1]
    return f"{outcome}, now red; gate {gate} concluded {check.get('conclusion')}"
