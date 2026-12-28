"""Warn of a landing that changes a list one test reads whole, the fresh session checks first, while GitHub holds no
green run of that test.

The run counts when it is of the landing's branch, ran the whole test file and held the change to the list the landing
makes. The change is compared, not the files: a rebase on a dev that registered another check keeps the proof."""

import argparse
import hashlib
import io
import json
import shlex
import subprocess
import time
import zipfile
from collections.abc import Callable, Iterable, Sequence
from fnmatch import fnmatchcase
from functools import cache, partial
from pathlib import Path
from typing import Any, NamedTuple, cast
from urllib.parse import quote

from scripts import locked_tests
from scripts.ci_budget import rate_limit
from scripts.ci_proof_legs import covers, normalized
from scripts.ci_proof_outcome import RECORD

CHECKS = (
    "scripts/swarm/fresh_proof.py",
    "scripts/swarm/fresh_checks.py",
    "scripts/swarm/*_check.py",
    "scripts/feature_checks/*",
)
TEST = "tests/swarm/test_fresh_proof.py"
REPORT = "proof-reports"
RUNS = 30
READ_S = 30
LIMIT_WAIT_S = 60
HOLDS = (
    "hooks/context/approval_guard.py",
    "hooks/context/blocker_window.py",
    "hooks/context/branch_guard.py",
    "hooks/context/conditions.py",
    "hooks/context/local_test_guard.py",
    "hooks/context/master_coding.py",
    "hooks/context/master_question.py",
    "hooks/context/prepush_guard.py",
    "hooks/context/swarm_wait_nudge.py",
    "hooks/context/venv_guard.py",
    "hooks/hook_manager.py",
    "scripts/ci_prepush/__init__.py",
    "scripts/gates/catalog.py",
    "scripts/gates/enforcement.py",
    "scripts/gates/entry.py",
    "scripts/hub/admission.py",
    "scripts/review/record.py",
    "scripts/swarm/admission_view.py",
    "scripts/swarm/claim_hold.py",
    "scripts/swarm/cli.py",
    "scripts/swarm/done_gate.py",
    "scripts/swarm/hold_expiry.py",
    "scripts/swarm/idle.py",
    "scripts/swarm/limits.py",
    "scripts/swarm/publish.py",
    "scripts/swarm/publish_queue.py",
    "scripts/swarm/readiness.py",
    "scripts/swarm/ready.py",
    "scripts/swarm/staged_compatibility.py",
    "scripts/swarm/trace_plan.py",
    "scripts/swarm/waits.py",
    "scripts/swarm_ledger/ledger_hook.py",
    "scripts/swarm_ledger/ledger_tasks.py",
    "scripts/tick/steps/claims.py",
)
HOLD_LINES = (
    r'raise [A-Z_]|return f?"[^"]* |return [A-Z][A-Z_]+|^ +or [a-z_]|refusal\(|_steps?\(|HoldSpec\(|Enforcement\('
)
TICK_STEPS = (
    "scripts/tick/steps/*",
    "scripts/tick/catalogue.py",
    "scripts/tick/registry.py",
    "scripts/tick/step.py",
    "docs/reference/tick-step-catalogue.md",
)
LOCKED = ("scripts/locked_tests.py", locked_tests.MANIFEST.as_posix(), *locked_tests.LOCKED)


class Listed(NamedTuple):
    """A list one test reads whole: what a landing changes, the test, the files that hold it and, where those files hold
    much else, the lines that are part of it."""

    what: str
    test: str
    places: tuple[str, ...]
    lines: str = ""


FRESH = Listed("a fresh session check", TEST, CHECKS)
LISTS = (
    FRESH,
    Listed("a hold", "tests/swarm/test_hold_registry.py", HOLDS, HOLD_LINES),
    Listed("a tick step", "tests/test_docs_tick.py", TICK_STEPS),
    Listed("a locked test", "tests/test_locked_tests.py", LOCKED),
    Listed(
        "a ledger task field",
        "tests/swarm_ledger/test_task_state_guard.py",
        ("scripts/swarm_ledger/ledger_tasks.py",),
        '^    "[a-z_]+",$',
    ),
)


def touches(names: Iterable[str], places: tuple[str, ...] = CHECKS) -> bool:
    """Whether one of these files is one of the places, by default the register of the checks or the code of one."""
    return any(fnmatchcase(name, pattern) for name in names for pattern in places)


def needed(root: Path, base: str, names: Sequence[str]) -> list[str]:
    """Return the test of each list the changed files of HEAD are part of."""
    touched = [listed for listed in LISTS if touches(names, listed.places)]
    return [listed.test for listed in touched if not listed.lines or change(root, base, "HEAD", listed)]


def command(branch: str, tests: Sequence[str] = (TEST,)) -> str:
    chosen = shlex.quote(" ".join(tests))
    return f"gh workflow run proofs.yml --ref {branch or 'BRANCH'} -f proof=tests -f tests={chosen}"


def notice(branch: str, tests: Sequence[str]) -> str:
    """Return what the landing changes and the one command that runs these tests."""
    changed = " and ".join(listed.what for listed in LISTS if listed.test in tests)
    return f"changes {changed}, run and land on green: {command(branch, tests)}"


def change(root: Path, base: str, commit: str, listed: Listed = FRESH) -> str:
    """Return the hash of the change commit makes to the list since it left base, whatever lines moved around it, or
    nothing when this clone does not hold the commit or it changes none."""
    options = ["--no-ext-diff", "--no-color", "--no-renames", "--unified=0"]
    if listed.lines:
        options.append(f"-G{listed.lines}")
    command = ["git", "-C", str(root), "diff", *options, f"{base}...{commit}", "--", *listed.places]
    lines = subprocess.run(command, capture_output=True).stdout.splitlines(keepends=True)
    made = b"".join(line for line in lines if not line.startswith((b"index ", b"@@")))
    return hashlib.sha256(made).hexdigest() if made else ""


def _read(path: str) -> bytes:
    gh_api = cast("Callable[..., subprocess.CompletedProcess[bytes]]", rate_limit.gh_api)
    return gh_api([path], timeout=READ_S).stdout


def _ran(repository: str, run: int) -> list[str]:
    """Return the test paths the legs of a finished run reported."""
    listed = json.loads(_read(f"repos/{repository}/actions/runs/{run}/artifacts?name={REPORT}"))["artifacts"]
    held = [item["id"] for item in listed if not item["expired"]]
    if not held:
        return []
    with zipfile.ZipFile(io.BytesIO(_read(f"repos/{repository}/actions/artifacts/{max(held)}/zip"))) as archive:
        records = [name for name in archive.namelist() if Path(name).match(RECORD.format("*"))]
        reports: list[dict[str, Any]] = [json.loads(archive.read(name)) for name in records]
    return [normalized(path) for report in reports for path in report["paths"]]


def _refusal(root: Path, base: str, listed: Listed, runs: list[dict[str, Any]], ran: Callable[[int], list[str]]) -> str:
    """Return why no run proves the change to one list, or nothing when the newest finished run of it is green."""
    test, made = listed.test, change(root, base, "HEAD", listed)
    heads = {run["head_sha"] for run in runs}
    proven = {head for head in heads if made and change(root, base, head, listed) == made}
    same = [run for run in runs if run["head_sha"] in proven]
    for run in same:
        if run["conclusion"] in ("success", "failure") and any(covers(path, test) for path in ran(run["id"])):
            return "" if run["conclusion"] == "success" else f"red run {run['html_url']} of {test}"
    for run in same:
        if run["status"] != "completed":
            return f"no green run of {test} yet; {run['html_url']} has not ended, land again when it is green"
    for run in runs:
        if run not in same and run["conclusion"] == "success" and any(covers(path, test) for path in ran(run["id"])):
            held = "the checks" if listed is FRESH else listed.what
            return f"stale run {run['html_url']} of {test}: it held another change to {held}"
    return f"no green run of {test} on the branch"


def refusals(root: Path, base: str, repository: str, branch: str, tests: Sequence[str] = (TEST,)) -> dict[str, str]:
    """Return why no run proves the landing by each of these tests that has none, reading each run once."""
    query = f"branch={quote(branch, safe='')}&event=workflow_dispatch&per_page={RUNS}"
    runs = json.loads(_read(f"repos/{repository}/actions/workflows/proofs.yml/runs?{query}"))["workflow_runs"]
    ran = cache(partial(_ran, repository))
    said = {listed.test: _refusal(root, base, listed, runs, ran) for listed in LISTS if listed.test in tests}
    return {test: why for test, why in said.items() if why}


def keep(root: Path, branch: str, tool: str, said: str) -> None:
    """Add the landing to the gate log of the swarm it is made in, where a later refusal is judged before it holds."""
    from scripts.gates import base, log

    rows = cast(Any, log)
    try:
        who = cast(Any, base).Who.from_env()
        head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
        if who.swarm:
            reason = f"branch={branch or '?'} head={head.stdout.strip()} {said}"
            rows.append(who.swarm, rows.Row.of("fresh-checks", "observe", who, tool, reason))
    except Exception as error:
        print(f"ci_prepush: fresh session checks notice not logged: {error}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--branch", default="")
    parser.add_argument("--tests", nargs="+", default=[TEST])
    args = parser.parse_args(argv)
    rate_limit.deadline = time.monotonic() + LIMIT_WAIT_S
    try:
        missing = refusals(Path.cwd(), args.base, args.repository, args.branch, args.tests)
        said = "; ".join(missing.values())
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as error:
        detail = error.stderr if isinstance(error, subprocess.CalledProcessError) else None
        words = detail.decode(errors="replace") if isinstance(detail, bytes) else detail
        missing, asked = dict.fromkeys(args.tests, ""), " and ".join(args.tests)
        said = f"GitHub did not answer whether {asked} ran green: {' '.join((words or repr(error)).split())}"
    if not missing:
        print(f"{' and '.join(args.tests)} ran green on {args.branch} with this change")
        return 0
    print(f"::warning::{said}; this landing {notice(args.branch, list(missing))}")
    keep(Path.cwd(), args.branch, "landing", said)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
