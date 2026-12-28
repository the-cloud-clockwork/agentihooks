"""Refuse a landing that changes a fresh session check, and warn of one that changes another list one test reads whole,
while GitHub holds no green run of that test.

The run counts when it is of the landing's branch, ran the whole test file with none of its cases broken, whatever else
in it failed, and held the change to the list the landing makes. The change is compared, not the files: a rebase on a
dev that registered another check, or took a part of the change, keeps the proof. A GitHub that does not answer refuses
no landing."""

import argparse
import hashlib
import io
import json
import os
import re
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
from scripts.ci_proof_legs import BROKE, RAN, covers, normalized
from scripts.ci_proof_outcome import ANSI, RECORD, broke, counts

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
REFUSED = 3
UNENDED = "has not ended"
RUN_LINK = re.compile(r"/actions/runs/(\d+)")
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


def _legacy(repository: str, run: int, reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for attempt in {
        report.get("attempt", 1)
        for report in reports
        if "broke" not in report and any(report.get("counts", {}).get(name) for name in BROKE)
    }:
        packed = _read(f"repos/{repository}/actions/runs/{run}/attempts/{attempt}/logs")
        with zipfile.ZipFile(io.BytesIO(packed)) as archive:
            for name in archive.namelist():
                leg = re.fullmatch(r"(?:\d+_)?tests leg (\d+)(?: _ execute_job)?\.txt", name)
                if not leg:
                    continue
                log = ANSI.sub("", archive.read(name).decode(errors="replace"))
                log = re.sub(r"^\S+Z ", "", log, flags=re.M)
                for report in reports:
                    if (
                        report.get("leg") == int(leg[1])
                        and report.get("attempt", 1) == attempt
                        and "broke" not in report
                    ):
                        if counts(log) != report.get("counts"):
                            raise ValueError("GitHub's legacy proof log does not match its leg report")
                        report["broke"] = broke(log)
    return reports


def _ran(repository: str, run: int) -> list[dict[str, Any]]:
    """Return the record of the newest attempt of each leg a finished run reported."""
    listed = json.loads(_read(f"repos/{repository}/actions/runs/{run}/artifacts?name={REPORT}"))["artifacts"]
    held = [item["id"] for item in listed if not item["expired"]]
    if not held:
        return []
    with zipfile.ZipFile(io.BytesIO(_read(f"repos/{repository}/actions/artifacts/{max(held)}/zip"))) as archive:
        records = [name for name in archive.namelist() if Path(name).match(RECORD.format("*"))]
        reports: list[dict[str, Any]] = [json.loads(archive.read(name)) for name in records]
    reports.sort(key=lambda report: report.get("attempt", 0))
    return _legacy(repository, run, list({report.get("leg"): report for report in reports}.values()))


def _passed(record: dict[str, Any], test: str) -> bool:
    """Whether a leg of a red run reached an outcome for every case it collected and broke none of this test."""
    counts, items = record.get("counts", {}), record.get("items")
    if not items or sum(counts.get(name, 0) for name in RAN) < items:
        return False
    return not any(counts.get(name) for name in BROKE) or test not in (record.get("broke") or [test])


def _green(run: dict[str, Any], records: list[dict[str, Any]], test: str) -> bool | None:
    """Whether a finished run shows the whole test green, whatever else in it failed, or None when it did not run it."""
    own = [record for record in records if any(covers(normalized(path), test) for path in record["paths"])]
    if not own:
        return None
    return run["conclusion"] == "success" or all(_passed(record, test) for record in own)


def _touched(root: Path, base: str, commit: str, listed: Listed) -> set[str]:
    command = ["git", "-C", str(root), "diff", "--name-only", "--no-renames", "-z", f"{base}...{commit}", "--"]
    named = subprocess.run([*command, *listed.places], capture_output=True, text=True).stdout
    return set(named.split("\0")) - {""}


def _holds(root: Path, base: str, commit: str, listed: Listed) -> bool:
    """Whether commit holds the change HEAD makes to the list: the same one, or in each file either changed the same
    change or the same content, as when dev took a part of it since."""
    made, held = change(root, base, "HEAD", listed), change(root, base, commit, listed)
    if not made or not held or made == held:
        return bool(made) and made == held
    for name in _touched(root, base, "HEAD", listed) | _touched(root, base, commit, listed):
        one = listed._replace(places=(name,))
        alike = ["git", "-C", str(root), "diff", "--quiet", "HEAD", commit, "--", name]
        if change(root, base, "HEAD", one) != change(root, base, commit, one) and subprocess.run(alike).returncode:
            return False
    return True


def _refusal(
    root: Path, base: str, listed: Listed, runs: list[dict[str, Any]], ran: Callable[[int], list[dict[str, Any]]]
) -> str:
    """Return why no run proves the change to one list, or nothing when the newest finished run of it is green."""
    test = listed.test
    proven = {head for head in {run["head_sha"] for run in runs} if _holds(root, base, head, listed)}
    same = [run for run in runs if run["head_sha"] in proven]
    for run in same:
        if run["conclusion"] in ("success", "failure"):
            green = _green(run, ran(run["id"]), test)
            if green is not None:
                return "" if green else f"red run {run['html_url']} of {test}"
    for run in same:
        if run["status"] != "completed":
            wait = f"agentihooks swarm {os.environ.get('AGENTIHOOKS_SWARM') or 'ID'} wait --on checks {run['html_url']}"
            return f"no green run of {test} yet; {run['html_url']} {UNENDED}, land again when it is green: {wait}"
    for run in runs:
        if run not in same and run["conclusion"] == "success" and _green(run, ran(run["id"]), test):
            held = "the checks" if listed is FRESH else listed.what
            return f"stale run {run['html_url']} of {test}: it held another change to {held}"
    return f"no green run of {test} on the branch"


def _left_out(root: Path, repository: str, branch: str, runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the runs of the pushed branch commit that its check record names and the list of runs, which names none of
    that commit, left out."""
    command = ["git", "-C", str(root), "rev-parse", "--verify", "-q", f"refs/remotes/origin/{branch}"]
    tip = subprocess.run(command, capture_output=True, text=True).stdout.strip()
    if not tip or any(run["head_sha"] == tip for run in runs):
        return []
    checks = json.loads(_read(f"repos/{repository}/commits/{tip}/check-runs?check_name=tests&per_page=100"))
    links = [check["details_url"] or "" for check in checks["check_runs"] if check["conclusion"] != "skipped"]
    numbers = {int(found[1]) for link in links if (found := RUN_LINK.search(link))}
    named = [json.loads(_read(f"repos/{repository}/actions/runs/{number}")) for number in sorted(numbers)[::-1]]
    return [run for run in named if run["path"].endswith("/proofs.yml")]


def refusals(root: Path, base: str, repository: str, branch: str, tests: Sequence[str] = (TEST,)) -> dict[str, str]:
    """Return why no run proves the landing by each of these tests that has none, reading each run once."""
    query = f"branch={quote(branch, safe='')}&event=workflow_dispatch&per_page={RUNS}"
    route = f"repos/{repository}/actions/workflows/proofs.yml/runs?"
    runs = json.loads(_read(f"{route}{query}"))["workflow_runs"]
    runs = [*_left_out(root, repository, branch, runs), *runs]
    head = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    exact = json.loads(_read(f"{route}head_sha={head}&event=workflow_dispatch&per_page={RUNS}"))["workflow_runs"]
    runs += [run for run in exact if run["head_sha"] == head]
    named = {run["id"]: run for run in runs}
    runs = [named[number] for number in sorted(named, reverse=True)]
    ran = cache(partial(_ran, repository))
    said = {listed.test: _refusal(root, base, listed, runs, ran) for listed in LISTS if listed.test in tests}
    return {test: why for test, why in said.items() if why}


def keep(root: Path, branch: str, tool: str, said: str, kind: str = "observe") -> None:
    """Add the landing to the gate log of the swarm it is made in, where a later refusal is judged before it holds."""
    from scripts.gates import base, log

    rows = cast(Any, log)
    try:
        who = cast(Any, base).Who.from_env()
        head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
        if who.swarm:
            reason = f"branch={branch or '?'} head={head.stdout.strip()} {said}"
            rows.append(who.swarm, rows.Row.of("fresh-checks", kind, who, tool, reason))
    except Exception as error:
        print(f"ci_prepush: fresh session checks notice not logged: {error}")


def main(argv: list[str] | None = None, root: Path | None = None) -> int:
    """Return REFUSED for a landing whose fresh session checks GitHub says are unproven, when asked to refuse one, 1 for
    any other notice, a GitHub that does not answer among them, and 0 when every test ran green."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--branch", default="")
    parser.add_argument("--tests", nargs="+", default=[TEST])
    parser.add_argument("--refuse", action="store_true")
    args = parser.parse_args(argv)
    root = root or Path.cwd()
    rate_limit.deadline = time.monotonic() + LIMIT_WAIT_S
    try:
        missing = refusals(root, args.base, args.repository, args.branch, args.tests)
        said = "; ".join(missing.values())
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as error:
        detail = error.stderr if isinstance(error, subprocess.CalledProcessError) else None
        words = detail.decode(errors="replace") if isinstance(detail, bytes) else detail
        missing, asked = dict.fromkeys(args.tests, ""), " and ".join(args.tests)
        said = f"GitHub did not answer whether {asked} ran green: {' '.join((words or repr(error)).split())}"
    if not missing:
        print(f"{' and '.join(args.tests)} ran green on {args.branch} with this change")
        return 0
    refused = args.refuse and bool(missing.get(TEST))
    lacking = [test for test, why in missing.items() if UNENDED not in why]
    told = f"; this landing {notice(args.branch, lacking)}" if lacking else ""
    print(f"::{'error' if refused else 'warning'}::{said}{told}")
    keep(root, args.branch, "landing", said, "deny" if refused else "observe")
    return REFUSED if refused else 1


if __name__ == "__main__":
    raise SystemExit(main())
