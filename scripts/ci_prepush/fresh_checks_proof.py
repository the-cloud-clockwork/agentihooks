"""Refuse a landing that changes a fresh session check until GitHub holds a green run of the test of all of them.

The run counts when it is of the landing's branch, ran the whole test file and held the change to the checks the landing
makes. The change is compared, not the files: a rebase on a dev that registered another check keeps the proof."""

import argparse
import io
import json
import subprocess
import time
import zipfile
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

from scripts.ci_budget import rate_limit
from scripts.ci_proof_legs import covers, normalized
from scripts.ci_proof_outcome import RECORD

CHECKS = ("scripts/swarm/fresh_proof.py", "scripts/feature_checks")
TEST = "tests/swarm/test_fresh_proof.py"
REPORT = "proof-reports"
RUNS = 30
READ_S = 30
LIMIT_WAIT_S = 60


def touches(names: Iterable[str]) -> bool:
    """Whether one of these files is the register of the checks or a module of one."""
    register, folder = CHECKS
    return any(name == register or name.startswith(f"{folder}/") for name in names)


def command(branch: str) -> str:
    return f"gh workflow run proofs.yml --ref {branch or 'BRANCH'} -f proof=tests -f tests={TEST}"


def change(root: Path, base: str, commit: str) -> str:
    """Return the id of the change commit makes to the checks since it left base, whatever lines moved around it, or
    nothing when this clone does not hold the commit or it changes none."""
    git = ["git", "-C", str(root)]
    options = ["--no-ext-diff", "--no-color", "--no-renames", "--unified=0"]
    diff = subprocess.run([*git, "diff", *options, f"{base}...{commit}", "--", *CHECKS], capture_output=True)
    if diff.returncode:
        return ""
    named = subprocess.run([*git, "patch-id", "--verbatim"], input=diff.stdout, capture_output=True, check=True)
    return named.stdout.decode().partition(" ")[0]


def _read(path: str) -> bytes:
    gh_api = cast("Callable[..., subprocess.CompletedProcess[bytes]]", rate_limit.gh_api)
    return gh_api([path], timeout=READ_S).stdout


def _ran_test(repository: str, run: int) -> bool:
    """Whether a finished run ran the whole test file, by the paths its legs reported."""
    listed = json.loads(_read(f"repos/{repository}/actions/runs/{run}/artifacts?name={REPORT}"))["artifacts"]
    held = [item["id"] for item in listed if not item["expired"]]
    if not held:
        return False
    with zipfile.ZipFile(io.BytesIO(_read(f"repos/{repository}/actions/artifacts/{max(held)}/zip"))) as archive:
        records = [name for name in archive.namelist() if Path(name).match(RECORD.format("*"))]
        reports: list[dict[str, Any]] = [json.loads(archive.read(name)) for name in records]
    return any(covers(normalized(path), TEST) for report in reports for path in report["paths"])


def refusal(root: Path, base: str, repository: str, branch: str) -> str:
    """Return why no run proves the landing, or nothing when the newest finished run of its change is green."""
    query = f"branch={quote(branch, safe='')}&event=workflow_dispatch&per_page={RUNS}"
    runs = json.loads(_read(f"repos/{repository}/actions/workflows/proofs.yml/runs?{query}"))["workflow_runs"]
    made = change(root, base, "HEAD")
    proven = {head for head in {run["head_sha"] for run in runs} if made and change(root, base, head) == made}
    same = [run for run in runs if run["head_sha"] in proven]
    for run in same:
        if run["conclusion"] in ("success", "failure") and _ran_test(repository, run["id"]):
            return "" if run["conclusion"] == "success" else f"red run {run['html_url']} of {TEST}"
    for run in same:
        if run["status"] != "completed":
            return f"no green run of {TEST} yet; {run['html_url']} has not ended, land again when it is green"
    for run in runs:
        if run not in same and run["conclusion"] == "success" and _ran_test(repository, run["id"]):
            return f"stale run {run['html_url']} of {TEST}: it held another change to the checks"
    return f"no green run of {TEST} on the branch"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--branch", default="")
    args = parser.parse_args(argv)
    rate_limit.deadline = time.monotonic() + LIMIT_WAIT_S
    try:
        said = refusal(Path.cwd(), args.base, args.repository, args.branch)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as error:
        detail = error.stderr if isinstance(error, subprocess.CalledProcessError) else None
        words = detail.decode(errors="replace").strip() if isinstance(detail, bytes) else detail
        said = f"GitHub did not answer whether {TEST} ran green: {words or repr(error)}"
    if not said:
        print(f"{TEST} ran green on {args.branch} with this change to the checks")
        return 0
    print(f"::error::{said}")
    print(
        f"This landing changes a fresh session check. With the change pushed to the branch run: {command(args.branch)}"
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
