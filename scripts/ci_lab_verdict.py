"""The lab-verdict job: the base branch's lab authority and the lab App's verdict on each authoritative gate.

`authority` reads the gates the lab grades from the protected grader's delivery.yaml, so a pull request head can
never widen them, and AGENTIHOOKS_LAB_OFF empties them or takes out those it names: lab.authoritative on pull requests
and on the gate run of dev, lab.queue.authoritative on merge groups and nothing on any other event. `verdict` waits for the head's completed `lab/<gate>` check run from the
lab App named by AGENTIHOOKS_LAB_APP and publishes `lab_<gate>` for each authoritative gate: success or skipped as
posted, so the lab marks a gate this pull request does not run as skipped, failure for any other conclusion, and
missing, which passes no gate and is named in an error line, for a verdict absent or pending at the deadline. A check
the lab completed as neutral lost a unit and holds no verdict: its gate fails like any other and the step prints an error that names the check and the command that grades it again.
On a gate run the grader is checked out at the revision the gate compares with, and a check graded against another base,
or naming none, counts as absent; a gate run that names a head reads the checks of that commit instead of its own. `current` reads each authoritative gate's check once more when the gate sums up and
returns the needs of that job with those grades, so a grade that landed after the wait counts.
"""

import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

import scripts.ci_budget.rate_limit
from scripts.ci_lab.delivery import OUTPUT, cutover, lab, queue_cutover

gh_api = cast("Callable[..., subprocess.CompletedProcess[str]]", scripts.ci_budget.rate_limit.gh_api)

PULL_REQUEST = "pull_request"
GATE = "workflow_dispatch"
MERGE_GROUP = "merge_group"
COMPLETED = "completed"
PASSED = ("success", "skipped")
FAILURE = "failure"
NEUTRAL = "neutral"
MISSING = "missing"
LOST = (
    "::error::The lab lost a unit of {check} and posted no verdict: "
    "run agentihooks ci lab rerequest on the {check} check run url to grade it again."
)
NEVER = (
    "::error::The verdict of {check} never came: the lab posted no such check for this commit and base, "
    "so nothing is known about the code."
)
UNFINISHED = "::error::The verdict of {check} never came: the lab had not finished the check when the wait ended."
UNREAD = "::error::The GitHub API rate limit kept {check} unread, so its gate counts as failed."
POLL_S = 60.0
WAIT_S = 1200.0
TIMEOUT_S = 30.0
AGAIN_S = 60.0
RETRY_S = 10.0
FAULT = re.compile(r"HTTP 5\d\d|error connecting|dial tcp|connection re(?:set|fused)|timeout|\bEOF\b", re.IGNORECASE)
AGAINST = re.compile(r" against ([0-9a-f]{40})\b")
NAMED = re.compile(r"(?:[0-9a-f]{40})?")

Fetch = Callable[[str], list[dict[str, Any]]]


def named_head(environ: Mapping[str, str]) -> str:
    """Return the head the event of a gate run names, empty when it names none."""
    if "GITHUB_EVENT_PATH" not in environ:
        return ""
    event: dict[str, Any] = json.loads(Path(environ["GITHUB_EVENT_PATH"]).read_text())
    inputs: dict[str, str] = event.get("inputs") or {}
    return inputs.get("head", "")


def graded_commit(sha: str, environ: Mapping[str, str]) -> str:
    """Return the commit whose lab checks count: the head a gate run names, else the given one."""
    named = named_head(environ) if environ.get("GITHUB_EVENT_NAME") == GATE else ""
    return named or sha


def authority(grader_root: Path, event: str, environ: Mapping[str, str]) -> dict[str, str]:
    """Return the authoritative output: the base's gates as a JSON object on pull requests, merge groups and
    dispatched gate runs, nothing elsewhere. A gate run that names a head that is no full commit has none."""
    readers = {PULL_REQUEST: cutover, GATE: cutover, MERGE_GROUP: queue_cutover}
    if event not in readers:
        return {}
    refused = event == GATE and NAMED.fullmatch(named_head(environ)) is None
    gates = [] if refused else readers[event](grader_root, environ)
    return {"authoritative": json.dumps({gate: True for gate in gates}, sort_keys=True)}


def _newest(runs: Sequence[Mapping[str, Any]], app: str) -> Mapping[str, Any] | None:
    """Return the newest run of the trusted App, None when it has none."""
    trusted = [run for run in runs if run["app"]["slug"] == app]
    return max(trusted, key=lambda run: run["id"]) if trusted else None


def conclusion(runs: Sequence[Mapping[str, Any]], app: str) -> str | None:
    """Return the newest run of the trusted App: success or skipped as posted, any other conclusion as failure.

    None while no run of that App exists or the newest one has not completed.
    """
    newest = _newest(runs, app)
    if newest is None or newest["status"] != COMPLETED:
        return None
    return newest["conclusion"] if newest["conclusion"] in PASSED else FAILURE


def lost(listings: Mapping[str, Sequence[Mapping[str, Any]]], app: str) -> list[str]:
    """Return the checks whose newest run of the trusted App completed neutral: the lab lost a unit of the gate and
    holds no verdict for it."""
    newest = {check: _newest(runs, app) for check, runs in listings.items()}
    ended = (COMPLETED, NEUTRAL)
    return [check for check, run in newest.items() if run is not None and (run["status"], run["conclusion"]) == ended]


def never_came(listings: Mapping[str, Sequence[Mapping[str, Any]]], app: str) -> list[str]:
    """Return one error line for each check the trusted App posted no run of or has not completed."""
    newest = {check: _newest(runs, app) for check, runs in listings.items()}
    waiting = {check: run for check, run in newest.items() if run is None or run["status"] != COMPLETED}
    return [(NEVER if run is None else UNFINISHED).format(check=check) for check, run in waiting.items()]


def graded_base(run: Mapping[str, Any]) -> str:
    """Return the base revision a lab check's summary says it was graded against, empty when it names none."""
    output: Mapping[str, Any] = run.get("output") or {}
    found = AGAINST.search(str(output.get("summary")))
    return found[1] if found else ""


def gate_base(grader_root: Path, environ: Mapping[str, str]) -> str:
    """Return the revision of the grader checkout on a gate run, the base the gate compares with, empty on any other."""
    if environ.get("GITHUB_EVENT_NAME") != GATE:
        return ""
    command = ["git", "-C", str(grader_root), "rev-parse", "HEAD"]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()


def against(fetch: Fetch, base: str) -> Fetch:
    """Return a fetch that lists only the check runs graded against the base, or every run without a base."""
    return lambda check: [run for run in fetch(check) if not base or graded_base(run) == base]


def unanswered(error: subprocess.SubprocessError) -> bool:
    """Whether GitHub gave a read no answer: a timeout, a network or server fault, or the API rate limit."""
    limited = scripts.ci_budget.rate_limit.LIMITED
    stderr = str(getattr(error, "stderr", ""))
    return isinstance(error, subprocess.TimeoutExpired) or bool(FAULT.search(stderr) or limited.search(stderr))


def persistent(fetch: Fetch, wait: float) -> Fetch:
    """Return a fetch that repeats an unanswered read until the wait, one for all checks, ends."""
    deadline = time.monotonic() + wait

    def read(check: str) -> list[dict[str, Any]]:
        """Return the listing of the check."""
        while True:
            try:
                return fetch(check)
            except subprocess.SubprocessError as error:
                left = deadline - time.monotonic()
                if left <= 0 or not unanswered(error):
                    raise
                time.sleep(min(RETRY_S, left))

    return read


def remembering(fetch: Fetch, seen: dict[str, list[dict[str, Any]]]) -> Fetch:
    """Return a fetch that keeps the last listing it read for each check in seen."""

    def remembered(check: str) -> list[dict[str, Any]]:
        """Return the listing of the check and keep it."""
        seen[check] = fetch(check)
        return seen[check]

    return remembered


def verdicts(
    checks: Mapping[str, str],
    fetch: Fetch,
    app: str,
    wait: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, str]:
    """Poll each gate's check run until every verdict is complete or the wait ends; one that never came is
    missing, which passes no gate."""
    import subprocess

    from scripts.ci_budget import rate_limit

    deadline = clock() + wait
    previous = rate_limit.deadline
    rate_limit.deadline = deadline
    results: dict[str, str] = {}
    try:
        while True:
            try:
                for gate, check in checks.items():
                    if gate not in results:
                        found = conclusion(fetch(check), app)
                        if found is not None:
                            results[gate] = found
            except subprocess.CalledProcessError as error:
                if clock() < deadline or not rate_limit.LIMITED.search(str(error.stderr)):
                    raise
            if len(results) == len(checks) or clock() >= deadline:
                return {gate: results.get(gate, MISSING) for gate in checks}
            sleep(POLL_S)
    finally:
        rate_limit.deadline = previous


def fetcher(repo: str, sha: str) -> Fetch:
    """Return a reader of one head's latest check runs by name through the rate limited GitHub API helper."""

    def fetch(check: str) -> list[dict[str, Any]]:
        """Return the latest check runs named check on the head."""
        done = gh_api(
            [f"repos/{repo}/commits/{sha}/check-runs?check_name={quote(check)}&filter=latest&per_page=100"],
            timeout=TIMEOUT_S,
            text=True,
        )
        return json.loads(done.stdout)["check_runs"]

    return fetch


def lab_checks(grader_root: Path, authoritative: str) -> dict[str, str]:
    """Return the check of every authoritative gate, named by the base's check prefix."""
    gates = sorted(gate for gate, held in json.loads(authoritative or "{}").items() if held is True)
    prefix = lab(grader_root)["check_prefix"]
    return {gate: f"{prefix}/{gate}" for gate in gates}


def lab_outputs(grader_root: Path, authoritative: str, fetch: Fetch, app: str, wait: float) -> dict[str, str]:
    """Return lab_<gate> for every authoritative gate."""
    results = verdicts(lab_checks(grader_root, authoritative), fetch, app, wait)
    return {f"lab_{gate}": result for gate, result in results.items()}


def current(grader_root: Path, needs: Mapping[str, Any], fetch: Fetch, app: str) -> dict[str, Any]:
    """Return the needs of the job that sums up the gate with each authoritative lab grade as it stands now, read once
    without a wait; a grade that is absent or pending now is missing. The grade of a gate whose Actions job ran and
    did not pass is emptied, so that job's own result decides."""
    job: Mapping[str, Any] = needs["lab-verdict"]
    outputs: Mapping[str, str] = job["outputs"]
    grades = lab_outputs(grader_root, outputs["authoritative"], fetch, app, 0.0)
    red = {f"lab_{gate}" for gate, ran in needs.items() if ran is not job and ran["result"] not in PASSED}
    grades = {name: "" if name in red else grade for name, grade in grades.items()}
    return {**needs, "lab-verdict": {**job, "outputs": {**outputs, **grades}}}


def publish(outputs: Mapping[str, str], environ: Mapping[str, str]) -> None:
    """Append each output to the step output file and print it."""
    lines = "".join(f"{key}={value}\n" for key, value in outputs.items())
    with Path(environ[OUTPUT]).open("a") as handle:
        handle.write(lines)
    print(lines, end="")


def main(argv: Sequence[str], environ: Mapping[str, str] = os.environ) -> int:
    """Run `authority <grader root> <event>`, `verdict <grader root> <authoritative> <repo> <sha> <app>` or
    `current <grader root> <repo> <sha> <app>`; the verdict and current steps end with one error line for each check
    the lab left neutral or never completed or GitHub did not list."""
    step, grader, *rest = argv
    notes: list[str] = []
    if step == "authority":
        [event] = rest
        outputs = authority(Path(grader), event, environ)
    elif step in ("verdict", "current"):
        needs: dict[str, Any] = json.loads(environ["NEEDS"]) if step == "current" else {}
        given = [needs["lab-verdict"]["outputs"]["authoritative"], *rest] if needs else rest
        authoritative, repo, sha, app = given
        if not app:
            raise ValueError("no lab App is named; set AGENTIHOOKS_LAB_APP to the lab App slug")
        seen: dict[str, list[dict[str, Any]]] = {}
        fetch = remembering(against(fetcher(repo, graded_commit(sha, environ)), gate_base(Path(grader), environ)), seen)
        if needs:
            fetch = persistent(fetch, AGAIN_S)
            outputs = {"needs": json.dumps(current(Path(grader), needs, fetch, app))}
        else:
            outputs = lab_outputs(Path(grader), authoritative, fetch, app, WAIT_S)
        unread = [check for check in lab_checks(Path(grader), authoritative).values() if check not in seen]
        notes = [LOST.format(check=check) for check in lost(seen, app)] + never_came(seen, app)
        notes += [UNREAD.format(check=check) for check in unread]
    else:
        raise ValueError(f"unknown step {step!r}; expected authority, verdict or current")
    publish(outputs, environ)
    for note in notes:
        print(note)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
