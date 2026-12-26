"""Tests flaky in two runs within seven days, by the newest dev flake budget and the flake rows of the CI lab, each added
once as a ledger follow up.

The tick calls it each pass; CI runners cannot reach the ledger, so the follow up is filed from the machine that can.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import zipfile
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from scripts.ci_budget import defects, seconds
from scripts.swarm import github_reads, lab_control
from scripts.swarm.store import SwarmError

if TYPE_CHECKING:
    from scripts.swarm.ledger_client import LedgerClient
    from scripts.swarm.store import RedisStore, SwarmConfig

ARTIFACT = "flake-budget"
RAISED_TTL_S = 7 * 24 * 3600
BUDGET_RUNS = 2
PLANTED = "tests/ci_lab/test_lab_fail_once.py"
PARAMETERS = re.compile(r"\[.*\]$")
READ_ERRORS = (*defects.READ_ERRORS, zipfile.BadZipFile)


def _newest(repo: str, branch: str, run: Callable) -> str:
    jq = f'[.artifacts[] | select((.expired | not) and .workflow_run.head_branch == "{branch}")][0].id // empty'
    return run(
        ["gh", "api", f"repos/{{owner}}/{{repo}}/actions/artifacts?name={ARTIFACT}&per_page=100", "--jq", jq],
        **github_reads.location(repo),
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.strip()


def read_budget(repo: str, branch: str, run: Callable) -> dict | None:
    artifact = _newest(repo, branch, run)
    if not artifact:
        return None
    archive = run(
        ["gh", "api", f"repos/{{owner}}/{{repo}}/actions/artifacts/{artifact}/zip"],
        **github_reads.location(repo),
        capture_output=True,
        check=True,
        timeout=60,
    ).stdout
    return json.loads(zipfile.ZipFile(io.BytesIO(archive)).read(f"{ARTIFACT}.json"))


def with_lab(found: dict[str, Any], rows: list[dict[str, str]]) -> dict[str, Any]:
    """The Actions budget ``found`` with the runs of the lab's flake rows counted in it, each named lab in the sources
    of its test and each known time of a lab run in its times. A planted row never counts: it fails on purpose."""
    rows = [row for row in rows if row["test"].split("::")[0] != PLANTED]
    if not rows:
        return found
    tests = {test["test"]: test for name in ("over_budget", "retried") for test in found.get(name, [])}
    for row in rows:
        name = PARAMETERS.sub("", row["test"])
        test = tests.get(name, {"test": name, "runs": []})
        sources = {**dict.fromkeys(test["runs"], "actions"), **test.get("sources", {}), row["run"]: "lab"}
        tests[name] = {**test, "count": len(sources), "runs": sorted(sources), "sources": sources}
        if row.get("at"):
            tests[name]["times"] = {**test.get("times", {}), row["run"]: row["at"]}
    retried = list(tests.values())
    over = [test for test in retried if len(test["runs"]) >= BUDGET_RUNS]
    return {**found, "flaky_tests": len(retried), "over_budget": over, "retried": retried}


def dev_budget(config: SwarmConfig, branch: str, run: Callable) -> dict[str, Any]:
    """The flake budget the tick acts on: the newest artifact of the branch with the flake rows of the swarm's lab
    counted in it, or the artifact alone when the lab cannot be read."""
    found = read_budget(config.repo, branch, run) or {}
    try:
        return with_lab(found, lab_control.flakes(config.lab_url, os.environ))
    except (lab_control.LabError, *READ_ERRORS) as exc:
        defects._skipped("reading the lab flake rows", exc)
        return found


def text(test: dict) -> str:
    path, *_, name = test["test"].split("::")
    function = name.removeprefix("test_").replace("_", " ").lower()
    folders = PurePosixPath(path).parent.parts[1:]
    module = " ".join([*folders, PurePosixPath(path).stem.removeprefix("test_")]).replace("_", " ").lower()
    return (
        f"The test {function} in the {module} tests passed only on a retry in {len(test['runs'])} dev runs "
        "within seven days. Proposed fix: make it pass on the first run."
    )


def _github(repo: str, endpoint: str, jq: str, run: Callable) -> str:
    return run(
        ["gh", "api", f"repos/{{owner}}/{{repo}}/{endpoint}", "--jq", jq],
        **github_reads.location(repo),
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.strip()


def _since_fix(repo: str, branch: str, test: dict[str, Any], run: Callable) -> tuple[list[str], list[str]]:
    query = urlencode({"sha": branch, "path": test["test"].split("::")[0], "per_page": 1})
    commit = _github(repo, f"commits?{query}", ".[0].sha // empty", run)
    if not commit:
        return test["runs"], []
    merged = _github(
        repo,
        f"commits/{commit}/pulls",
        f"[.[] | select(.base.ref == {json.dumps(branch)} and .merged_at != null) | .merged_at] | max // empty",
        run,
    )
    repaired = merged or _github(repo, f"commits/{commit}", ".commit.committer.date", run)
    sources: dict[str, str] = test.get("sources") or {}
    times: dict[str, str] = test.get("times") or {}
    current, before = [], []
    for run_id in test["runs"]:
        lab = sources.get(run_id) == "lab"
        if lab and run_id not in times:
            current.append(run_id)
            continue
        created = times[run_id] if lab else _github(repo, f"actions/runs/{run_id}", ".created_at", run)
        (before if seconds(created) < seconds(repaired) else current).append(run_id)
    return current, before


def refresh(
    slug: str,
    config: SwarmConfig,
    store: RedisStore,
    ledger: LedgerClient,
    now_ms: int,
    run: Callable = subprocess.run,
    branch: str = "dev",
) -> list[str]:
    redis = store.redis
    if now_ms - int(redis.get(defects.key(slug, "flakes")) or 0) < defects.REFRESH_MS:
        return []
    redis.set(defects.key(slug, "flakes"), now_ms)
    try:
        found = dev_budget(config, branch, run)
    except READ_ERRORS as exc:
        defects._skipped("reading the flake budget", exc)
        return []
    actions = []
    for test in found.get("over_budget", []):
        raised = defects.key(slug, "flaky", test["test"])
        if redis.exists(raised):
            continue
        try:
            current, before = _since_fix(config.repo, branch, test, run)
            if before:
                actions.append(f"{len(before)} retry passes were before the newest test change")
            if not current:
                continue
            sent = ledger.followup(slug, text({**test, "runs": current}))
        except (*READ_ERRORS, SwarmError) as exc:
            defects._skipped("one flaky test", exc)
            continue
        redis.set(raised, now_ms, ex=RAISED_TTL_S)
        if sent is not False:
            actions.append(f"filed a ledger follow up for a test flaky in {len(current)} dev runs within seven days")
    return actions
