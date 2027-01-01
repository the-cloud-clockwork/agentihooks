"""Pick the revisions a push to dev is graded against: the short run selects tests from the last green short run, and
the gate, the full Tests run on dev that alone promotes, grades everything since the last promoted revision.

A push whose short set failed or still runs leaves its commits ungraded, so neither side starts from the push's own
before commit when an older graded revision is known."""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import quote

BRANCH = "dev"
SHORT_RUN = "dev-push.yml"
SHORT_SET = "Short set"
GATE = "test.yml"
RELEASE = "promote.yml"
RELEASED = re.compile(r"Release of ([0-9a-f]{40}) from gate ([0-9]+)")
PROMOTED = re.compile(r"^Graded dev revision: ([0-9a-f]{40})$", re.MULTILINE)
GRADED = re.compile(r"Tests of ([0-9a-f]{40}) since ")
SINCE = re.compile(r"Tests (?:of [0-9a-f]{40} )?since ([0-9a-f]{40})")
PROOFS = "proofs.yml"
MUTATED = re.compile(r"Mutation of ([0-9a-f]{40}) since ([0-9a-f]{40})")
CANDIDATES = 100
READERS = 16
TIMEOUT_S = 60
ATTEMPTS = 3
BACKOFF_S = 5
STARTER = "tcc-main-ci[bot]"
SETTLE_READS = 24
REFUSED = re.compile(r"HTTP 4\d\d")


def _run(*command: str) -> str:
    return subprocess.run(command, capture_output=True, text=True, check=True, timeout=TIMEOUT_S).stdout.strip()


def _api(path: str) -> Any:
    """GitHub's answer to a read, asked again after a failure that is no refusal of the request itself."""
    for attempt in range(ATTEMPTS):
        try:
            return json.loads(_run("gh", "api", path))
        except subprocess.CalledProcessError as error:
            print(error.stderr, file=sys.stderr)
            if attempt + 1 == ATTEMPTS or REFUSED.search(error.stderr):
                raise
            time.sleep(BACKOFF_S * 2**attempt)
    raise AssertionError("unreachable")


def contains(head: str, commit: str) -> bool:
    """Whether the head's history holds the commit; an unknown commit is not held."""
    found = subprocess.run(["git", "merge-base", "--is-ancestor", commit, head], capture_output=True)
    return found.returncode == 0


def short_runs(repository: str, status: str = "") -> list[dict[str, Any]]:
    """The newest runs of the short set, newest first, of one status when it is given."""
    query = f"branch={BRANCH}&event=push&per_page={CANDIDATES}" + (f"&status={status}" if status else "")
    return _api(f"repos/{repository}/actions/workflows/{SHORT_RUN}/runs?{query}")["workflow_runs"]


def graded(repository: str, commit: str) -> bool:
    """Whether the commit's short set passed, whatever became of its images."""
    checks = _api(f"repos/{repository}/commits/{commit}/check-runs?check_name={quote(SHORT_SET)}")["check_runs"]
    return any(check["conclusion"] == "success" for check in checks)


def selection_base(repository: str, before: str, head: str) -> str:
    """The newest commit in the head's history whose short set was green, else the commit before the push. The newest
    successful runs are read as well, since a long red stretch pushes the last green one out of the newest runs."""
    for status in ("", "success"):
        heads = dict.fromkeys(str(run["head_sha"]) for run in short_runs(repository, status))
        held = [commit for commit in heads if commit != head and contains(head, commit)]
        with ThreadPoolExecutor(READERS) as pool:
            for start_at in range(0, len(held), READERS):
                batch = held[start_at : start_at + READERS]
                for commit, green in zip(batch, pool.map(partial(graded, repository), batch), strict=True):
                    if green:
                        return commit
    return before if contains(head, before) else f"{head}^"


def publishes(repository: str, head: str) -> bool:
    """Whether no newer push passed its short set first, so an older push never moves an image tag back."""
    runs = short_runs(repository)
    own = max((run["run_number"] for run in runs if run["head_sha"] == head), default=0)
    return not any(run["run_number"] > own and graded(repository, run["head_sha"]) for run in runs)


def gate_base(repository: str, head: str) -> str:
    """The dev revision main carries, which must be in the head's history."""
    message = str(_api(f"repos/{repository}/commits/main")["commit"]["message"])
    found = PROMOTED.search(message)
    if not found:
        raise SystemExit("main names no graded dev revision, so the gate has no base to compare with")
    if not contains(head, found[1]):
        raise SystemExit(f"the promoted revision {found[1]} is not in the history of {head}")
    return found[1]


def graded_head(run: dict[str, Any]) -> str:
    """The commit a gate run grades: the one its title names, else the commit it started on."""
    named = GRADED.match(str(run.get("display_title") or ""))
    return named[1] if named else str(run["head_sha"])


def named_base(run: Mapping[str, Any]) -> str:
    """The base commit the title of a gate run names, empty when it names no full commit."""
    named = SINCE.fullmatch(str(run.get("display_title")))
    return named[1] if named else ""


def release_of(repository: str, gate: int) -> dict[str, Any] | None:
    """The newest release run of a gate run, named by its title."""
    query = f"branch={BRANCH}&event=workflow_dispatch&per_page={CANDIDATES}"
    for run in _api(f"repos/{repository}/actions/workflows/{RELEASE}/runs?{query}")["workflow_runs"]:
        named = RELEASED.fullmatch(str(run.get("display_title")))
        if named and int(named[2]) == gate:
            return run
    return None


def promoted(repository: str, run: Mapping[str, Any]) -> bool:
    """Whether the release of a gate run passed or has not ended yet."""
    release = release_of(repository, run["id"])
    return release is not None and (release["status"] != "completed" or release["conclusion"] == "success")


def workflow_files(repository: str, commit: str) -> str:
    """The tree of the commit's workflow files, which a run always takes from the tip of dev."""
    entries: list[dict[str, Any]] = _api(f"repos/{repository}/git/trees/{commit}")["tree"]
    return next(str(entry["sha"]) for entry in entries if entry["path"] == ".github")


def newer_round(repository: str, head: str, tip: str) -> bool:
    """Whether a newer push starts the gate itself: its short set passed, it still runs, or GitHub lists none yet."""
    runs = short_runs(repository)
    own = max((run["run_number"] for run in runs if run["head_sha"] == head), default=0)
    return all(run["head_sha"] != tip for run in runs) or any(
        run["run_number"] > own and (run["status"] != "completed" or graded(repository, run["head_sha"]))
        for run in runs
    )


def newer_gate(repository: str, head: str, runs: list[dict[str, Any]]) -> str:
    """The commit an unfinished gate run grades that is newer than the head and whose short set passed, else empty."""
    for commit in dict.fromkeys(graded_head(run) for run in runs if run["status"] != "completed"):
        order = _api(f"repos/{repository}/compare/{head}...{commit}?per_page=1")["status"]
        if order == "ahead" and graded(repository, commit):
            return commit
    return ""


def gate_runs(repository: str) -> list[dict[str, Any]]:
    """The newest gate runs on dev, newest first; the first attempt of one only reserves its commit and runs no job."""
    query = f"branch={BRANCH}&event=workflow_dispatch&per_page={CANDIDATES}"
    return _api(f"repos/{repository}/actions/workflows/{GATE}/runs?{query}")["workflow_runs"]


def reservations(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The first attempts CI started that ran no job or have not ended yet."""
    return [
        run
        for run in runs
        if run["run_attempt"] == 1 and run["actor"]["login"] == STARTER and run["conclusion"] in (None, "skipped")
    ]


def dispatch(repository: str, base: str, head: str) -> None:
    """Send the first attempt of the gate of the head."""
    command = ("gh", "workflow", "run", GATE, "--repo", repository, "--ref", BRANCH)
    _run(*command, "-f", "gate_plant=true", "-f", f"base={base}", "-f", f"head={head}")


def settled(repository: str, head: str, passed: set[int]) -> dict[str, Any]:
    """The ended reservation of the head that is none of the passed runs, since GitHub reruns only an ended run."""
    for _ in range(SETTLE_READS):
        for run in reservations(gate_runs(repository)):
            if graded_head(run) == head and run["id"] not in passed and run["status"] == "completed":
                return run
        time.sleep(BACKOFF_S)
    raise SystemExit(f"the reserved gate of {head} did not end, so it cannot be started")


def abandoned(repository: str, runs: list[dict[str, Any]]) -> list[int]:
    """The ended reservations whose round ended without a green short set, so nothing will start them."""
    ended = {str(run["head_sha"]) for run in short_runs(repository) if run["status"] == "completed"}
    return [
        run["id"]
        for run in reservations(runs)
        if run["conclusion"] and graded_head(run) in ended and not graded(repository, graded_head(run))
    ]


def reserve(repository: str, head: str) -> str:
    """Tie a gate run to the head while dev still holds its workflow files, and drop the reservations of red rounds."""
    base = gate_base(repository, head)
    if base == head:
        return f"{head} is already promoted; no gate run is due"
    runs = gate_runs(repository)
    if any(run["actor"]["login"] == STARTER and graded_head(run) == head for run in runs):
        return f"The gate already has a run for {head}"
    dispatch(repository, base, head)
    for number in abandoned(repository, runs):
        _run("gh", "api", "-X", "DELETE", f"repos/{repository}/actions/runs/{number}")
    return f"Reserved the gate on {head} for everything since {base}"


def start(repository: str, head: str) -> str:
    """Start the gate on dev for the head by running its reservation again, or say why there is nothing to grade."""
    base = gate_base(repository, head)
    if base == head:
        return f"{head} is already promoted; no gate run is due"
    runs = gate_runs(repository)
    gates = [run for run in runs if run["run_attempt"] > 1]
    if any(
        graded_head(run) == head
        and (run["status"] != "completed" or (run["conclusion"] == "success" and promoted(repository, run)))
        for run in gates
    ):
        return f"The gate already has a run for {head}"
    if newer := newer_gate(repository, head, gates):
        return f"The gate of the newer commit {newer} is not finished, so none starts for {head}"
    files = workflow_files(repository, head)
    passed = {run["id"] for run in runs}
    held = next((run for run in reservations(runs) if graded_head(run) == head), None)
    if held is None or workflow_files(repository, held["head_sha"]) != files:
        tip = str(_api(f"repos/{repository}/commits/{BRANCH}")["sha"])
        if tip != head and workflow_files(repository, tip) != files:
            refused = f"{BRANCH} changed its workflow files after {head}, so no run can grade it"
            if newer_round(repository, head, tip):
                return f"{refused}; the round of a newer push starts the gate"
            raise SystemExit(f"{refused}, and no newer push is left to start a gate")
        dispatch(repository, base, head)
        held = settled(repository, head, passed)
    elif held["status"] != "completed":
        held = settled(repository, head, passed - {held["id"]})
    _run("gh", "api", "-X", "POST", f"repos/{repository}/actions/runs/{held['id']}/rerun")
    return f"Started the gate on {head} for everything since {named_base(held) or base}"


def graded_all(repository: str, run: dict[str, Any]) -> bool:
    """Whether a finished mutation run graded every file it planned, read from its merged report, or from the report
    of its only shard when that ran in the plan job. A cut run and one without a readable report did not."""
    if run["conclusion"] in ("success", "cancelled"):
        return run["conclusion"] == "success"
    for name in ("mutation-report", "mutation-report-0"):
        with TemporaryDirectory() as folder:
            source = ("--repo", repository, "--name", name, "--dir", folder)
            try:
                _run("gh", "run", "download", str(run["id"]), *source)
                report = json.loads((Path(folder) / "report.json").read_text())
                if name == "mutation-report" or report["shard"]["total"] == 1:
                    return not (report["not_mutated"] or report.get("missing_shards"))
            except (subprocess.SubprocessError, OSError, ValueError, KeyError) as error:
                print(f"{name} of run {run['id']} cannot be read: {type(error).__name__}", file=sys.stderr)
    return False


def start_mutation(repository: str, base: str, head: str) -> str:
    """Start the mutation run of a gate beside it, unless one is unfinished. The next run also takes the commits no
    run covered: it starts from the last run's head, or from its base when it did not grade every file it planned,
    when that is older than the gate's base."""
    query = f"branch={BRANCH}&event=workflow_dispatch&per_page={CANDIDATES}"
    listed = _api(f"repos/{repository}/actions/workflows/{PROOFS}/runs?{query}")["workflow_runs"]
    runs = [(run, named) for run in listed if (named := MUTATED.fullmatch(run["display_title"]))]
    for run, named in runs:
        if run["status"] != "completed":
            return f"The mutation run of {named[1]} is not finished; the next one covers {head}"
    if runs:
        run, named = runs[0]
        if named[1] == head and run["conclusion"] != "cancelled":
            return f"The mutation run of {head} is already finished"
        covered = named[1] if graded_all(repository, run) else named[2]
        base = covered if contains(base, covered) else base
    _run(
        "gh",
        "workflow",
        "run",
        PROOFS,
        "--repo",
        repository,
        "--ref",
        BRANCH,
        "-f",
        "proof=mutation-gate",
        "-f",
        f"base={base}",
        "-f",
        f"head={head}",
    )
    return f"Started the mutation run on {head} for everything since {base}"


def start_release(repository: str, head: str, gate: int) -> str:
    """Start the release of a green gate in a run of its own and wait until GitHub lists it, so that who reads the
    ended gate finds its release."""
    if promoted(repository, {"id": gate}):
        return f"The gate {gate} already has a release run"
    earlier = release_of(repository, gate)
    command = ("gh", "workflow", "run", RELEASE, "--repo", repository, "--ref", BRANCH)
    _run(*command, "-f", f"head={head}", "-f", f"gate={gate}")
    for _ in range(SETTLE_READS):
        release = release_of(repository, gate)
        if release and (earlier is None or release["id"] != earlier["id"]):
            return f"Started the release of {head} from gate {gate}"
        time.sleep(BACKOFF_S)
    raise SystemExit(f"the release of {head} was sent, but GitHub lists no run of it")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=("selection-base", "publish", "reserve", "start", "start-mutation", "start-release")
    )
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--head", required=True)
    parser.add_argument("--gate", type=int, default=0)
    parser.add_argument("--before", default="")
    args = parser.parse_args(argv)
    if args.action in ("reserve", "start"):
        print((reserve if args.action == "reserve" else start)(args.repository, args.head))
        return 0
    if args.action == "start-mutation":
        print(start_mutation(args.repository, args.before, args.head))
        return 0
    if args.action == "start-release":
        if not args.gate:
            parser.error("start-release needs --gate")
        print(start_release(args.repository, args.head, args.gate))
        return 0
    if args.action == "publish":
        name, value = "publish", str(publishes(args.repository, args.head)).lower()
    else:
        name, value = "base", selection_base(args.repository, args.before, args.head)
    print(f"{name}={value}")
    if destination := os.environ.get("GITHUB_OUTPUT"):
        with Path(destination).open("a") as output:
            output.write(f"{name}={value}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
