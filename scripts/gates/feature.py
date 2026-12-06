"""The feature gate: swarm done on work proved live names the feature-map.json entry it proved, and that entry lists tests.

The map is read from dev and from the merged pull request head, so a feature mapped in the task's own pull request counts.
"""

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from scripts import feature_map
from scripts.gates.enforcement import FEATURE
from scripts.swarm_ledger import ledger_kinds

GATE = FEATURE
REPO = "the-cloud-clockwork/agentihooks"
MAP = "feature-map.json"
BASE = "dev"
LIVE_KINDS = ("troubleshoot", "ops", "tune")
PROTECTIONS = ("semgrep_rule", "smoke", "regression")
MISSING = f"this task is done only with the feature it proved: give --feature <id in {MAP}>"


def required(task: dict) -> bool:
    """Whether swarm done must name a feature for this task."""
    flagged = (task.get("contract") or {}).get("feature") == "yes"
    return flagged or ledger_kinds.regression(task) or ledger_kinds.after(task) or ledger_kinds.kind(task) in LIVE_KINDS


def refusal(task: dict, feature: str, maps: Callable[[], list[dict | None]]) -> str:
    """Why swarm done must refuse this task's feature, or '' when it may close; an unread map is never an unmapped id."""
    if not required(task):
        return ""
    wanted = feature.strip()
    if not wanted:
        return MISSING
    found = maps()
    entries = [entry for read in found if read is not None for entry in _features(read) if entry.get("id") == wanted]
    lacking = _lacking(task, entries)
    if [] in lacking:
        return ""
    if None in found:
        return f"could not read {MAP} from GitHub; run swarm done again when it answers"
    if not entries:
        return f"feature {wanted} is not in {MAP} on {BASE} or the merged pull request head; map it there first"
    if lacking:
        return (
            f"feature {wanted} names no {', '.join(min(lacking, key=len))} in {MAP}; a regression task closes only"
            " with a Semgrep rule, a smoke test and a regression test mapped"
        )
    return f"feature {wanted} lists no test in {MAP}; map its tests first"


def refs(head: str) -> list[str]:
    """The revisions whose feature map counts: dev, and the merged pull request head when there is one."""
    return [BASE, *([head] if head else [])]


def read_map(
    ref: str, run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run, path: str = MAP
) -> dict[str, Any] | None:
    """The feature map at a revision on GitHub, or None when it cannot be read."""
    try:
        done = run(
            ["gh", "api", "-H", "Accept: application/vnd.github.raw", f"repos/{REPO}/contents/{path}?ref={ref}"],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return {} if path != MAP and "HTTP 404" in done.stderr else None
    try:
        found = json.loads(done.stdout)
    except ValueError:
        return None
    return found if isinstance(found, dict) else None


def read_feature(ref: str, feature: str) -> dict[str, Any] | None:
    """Read one requested fragment while preserving completion against legacy revisions."""
    data = read_map(ref)
    if data is None or not data.get("fragments") or any(entry.get("id") == feature for entry in _features(data)):
        return data
    path = feature_map.entry_path(Path(MAP), feature).as_posix()
    entry = read_map(ref, path=path)
    if entry == {}:
        return data
    if entry is None or entry.get("id") != feature:
        return None
    return {"features": [entry]}


def _features(found: dict) -> list[dict]:
    entries = found.get("features")
    return [entry for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []


def _lacking(task: Any, entries: Any) -> list[list[str]]:
    flagged = ledger_kinds.regression(task)
    tested: list[dict[str, Any]] = [entry for entry in entries if entry.get("tests")]
    return [[field for field in PROTECTIONS if not entry.get(field)] if flagged else [] for entry in tested]
