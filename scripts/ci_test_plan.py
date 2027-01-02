import argparse
import gc
import io
import itertools
import json
import os
import re
import subprocess
import sys
import time
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import scripts.ci_budget.jobs
from scripts import ci_cpu_quota, dep_manifest, dep_names, gate_attempt
from scripts.ci_budget import rate_limit
from scripts.ci_gate_dispatch import graded_head

read_jobs = cast("Callable[..., list[dict[str, Any]]]", scripts.ci_budget.jobs.read_jobs)
gh_api = cast("Callable[..., subprocess.CompletedProcess[Any]]", rate_limit.gh_api)

UNIT_JOBS = frozenset(f"unit (3.12, {shard})" for shard in range(1, 21))
COPY_JOB = "unit (3.12, copy)"
# Full scope runs carry these into their own coverage for the tests they reuse.
COVERAGE = frozenset(f"coverage-3.12-{shard}" for shard in range(1, 21))
PACKED = "dep-manifest-packed"
PACKED_FILE = "packed.json"
CANDIDATES = 10
REQUESTS = 100
ARTIFACT_PAGE = 100
ARTIFACT_PAGES = 2
PAGE_REQUESTS = 1 + (ARTIFACT_PAGES + 2) * CANDIDATES
JOB_PAGE = 100
SERVER_ERROR = re.compile(r"HTTP 5\d\d")
SERVER_ATTEMPTS = 3
SERVER_BACKOFF = 5
RECORD_S = 150
READ_JOBS = "read the jobs of a run"
WAIT_RECORD = "wait for the download of its record"


class UnusableRecord(ValueError):
    pass


class Steps:
    """The seconds of each step of a plan. A step runs from the end of the one before, so together they are the whole."""

    def __init__(self) -> None:
        self.began = self.last = time.monotonic()
        self.spent: dict[str, float] = {}

    def ended(self, name: str) -> None:
        now = time.monotonic()
        self.spent[name] = self.spent.get(name, 0.0) + now - self.last
        self.last = now

    def report(self) -> None:
        for name, seconds in self.spent.items():
            print(f"The test planner spent {seconds:.1f} s to {name}", file=sys.stderr)
        quota = ci_cpu_quota.quota_cpus()
        limit = "" if quota is None else f" with a limit of {quota:g}"
        processors = len(os.sched_getaffinity(0))
        print(
            f"The test planner took {self.last - self.began:.1f} s and saw {processors} processors{limit}",
            file=sys.stderr,
        )


def _untimed(name: str) -> None:
    """Take no time of a step, for a search outside the planner."""


def _api(endpoint: str, timeout: int = 60) -> bytes:
    for attempt in range(SERVER_ATTEMPTS):
        try:
            limit = RECORD_S if endpoint.endswith("/zip") else timeout
            options = {"observe": True} if endpoint.endswith("/zip") else {}
            return cast(bytes, gh_api([endpoint], timeout=limit, **options).stdout)
        except subprocess.CalledProcessError as error:
            stderr = error.stderr.decode()
            print(stderr, file=sys.stderr)
            if attempt + 1 == SERVER_ATTEMPTS or not SERVER_ERROR.search(stderr):
                raise
            time.sleep(SERVER_BACKOFF * 2**attempt)
    raise AssertionError("unreachable")


def _strings(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in cast(list[object], value))


def _valid_test(record: object, unit_count: int, checked: set[int]) -> bool:
    if not isinstance(record, dict):
        return False
    files, units = cast(dict[str, Any], record).get("files"), cast(dict[str, Any], record).get("units")
    # An unpacked manifest shares one files list across many tests; each list is checked once.
    if id(files) not in checked:
        if not _strings(files):
            return False
        checked.add(id(files))
    return (
        isinstance(cast(dict[str, Any], record).get("escapes"), bool)
        and isinstance(units, list)
        and set(map(type, cast(list[Any], units))) <= {int}
        and (not units or (min(cast(list[Any], units)) >= 0 and max(cast(list[Any], units)) < unit_count))
    )


def _valid_manifest(manifest: object) -> bool:
    if not isinstance(manifest, dict):
        return False
    tests, checked = cast(dict[str, Any], manifest).get("tests"), cast(set[int], set())
    return (
        isinstance(cast(dict[str, Any], manifest).get("commit"), str)
        and bool(cast(dict[str, Any], manifest)["commit"])
        and _strings(cast(dict[str, Any], manifest).get("units"))
        and isinstance(tests, dict)
        and bool(cast(dict[str, Any], tests))
        and all(
            _valid_test(record, len(cast(dict[str, Any], manifest)["units"]), checked)
            for record in cast(dict[str, Any], tests).values()
        )
    )


def _manifest(data: bytes) -> dict[str, Any]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if PACKED_FILE in archive.namelist():
                manifest = cast(
                    dict[str, Any],
                    cast("Callable[..., Any]", dep_manifest.unpack)(json.loads(archive.read(PACKED_FILE))),
                )
            else:
                manifest = json.loads(archive.read("manifest.json"))
    except (zipfile.BadZipFile, zlib.error, KeyError, ValueError, TypeError, IndexError, AttributeError) as error:
        raise UnusableRecord(str(error)) from error
    if not _valid_manifest(manifest):
        raise UnusableRecord("dependency manifest schema is invalid or empty")
    return manifest


def read_manifest(data: bytes) -> dict[str, Any]:
    return _manifest(data)


def _recorded(run: dict[str, Any], repository: str) -> bool:
    return (
        run["event"] in ("push", "workflow_dispatch")
        and run["head_branch"] == "dev"
        and run["status"] == "completed"
        and gate_attempt.counts(run)
        and run["path"] == ".github/workflows/test.yml"
        and run["repository"]["full_name"].lower() == repository.lower()
    )


def recorded_run(run: dict[str, Any], repository: str) -> bool:
    return _recorded(run, repository)


def _artifacts(endpoint: str) -> tuple[list[dict[str, Any]], int]:
    found: list[dict[str, Any]] = []
    for page in range(1, ARTIFACT_PAGES + 1):
        listed = json.loads(_api(f"{endpoint}?per_page={ARTIFACT_PAGE}&page={page}"))["artifacts"]
        found += listed
        if len(listed) < ARTIFACT_PAGE:
            return found, page
    return found, ARTIFACT_PAGES


def _record(actions: str, artifact: int) -> bytes:
    """A record's archive, from the folder ``DEP_RECORDS`` names when an earlier job left it there, else downloaded
    and left in that folder."""
    folder = os.environ.get("DEP_RECORDS")
    held = Path(folder) / f"{artifact}.zip" if folder else None
    if held is not None and held.is_file():
        return held.read_bytes()
    data = _api(f"{actions}/artifacts/{artifact}/zip")
    if held is not None:
        held.parent.mkdir(parents=True, exist_ok=True)
        held.write_bytes(data)
    return data


def _usable(
    pool: ThreadPoolExecutor,
    actions: str,
    runs: list[dict[str, Any]],
    tally: Counter[str],
    changed: Callable[[str], str | None],
    ended: Callable[[str], None],
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    listings = [pool.submit(_artifacts, f"{actions}/runs/{run['id']}/artifacts") for run in runs]
    for run, listing in zip(runs, listings):
        tally["searched"] += 1
        artifacts, pages = listing.result()
        ended("list the artifacts of a run")
        tally["requests"] += pages
        live = {item["name"]: item for item in artifacts if not item["expired"]}
        kept = [live[name] for name in (PACKED, "dep-manifest") if name in live]
        if not kept or any(name not in live for name in COVERAGE):
            if len(artifacts) == ARTIFACT_PAGES * ARTIFACT_PAGE:
                print(f"Dev run {run['id']} fills the {ARTIFACT_PAGES} artifact pages the planner reads")
            tally["unavailable"] += 1
            continue
        cause = changed(graded_head(run))
        ended("look for a change that reruns every test")
        jobs = pool.submit(read_jobs, f"{actions}/runs/{run['id']}/attempts/{run['run_attempt']}/jobs", JOB_PAGE)
        download = None if cause else pool.submit(_record, actions, kept[0]["id"])
        tally["requests"] += 1 if cause else 2
        passed = {job["name"] for job in jobs.result() if job["conclusion"] == "success"}
        ended(READ_JOBS)
        if not (UNIT_JOBS <= passed or COPY_JOB in passed):
            tally["failed"] += 1
            continue
        if download is None:
            return run, {"commit": graded_head(run), "global": cause}
        try:
            data = download.result()
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            print(f"Dev run {run['id']} manifest download failed: {error}")
            tally["unavailable"] += 1
            continue
        finally:
            ended(WAIT_RECORD)
        try:
            manifest = _manifest(data)
        except UnusableRecord as error:
            raise UnusableRecord(f"Dev run {run['id']}: {error}") from error
        finally:
            ended("unpack the record")
        if manifest.get("commit") != graded_head(run):
            print(f"Dev run {run['id']} recorded a manifest for {manifest.get('commit')}, not {graded_head(run)}")
            tally["incompatible"] += 1
            continue
        return run, manifest
    return None


def find_record(
    repository: str,
    before: str,
    changed: Callable[[str], str | None] = lambda commit: None,
    usable: Callable[[str], bool] = lambda commit: True,
    ended: Callable[[str], None] = _untimed,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    actions = f"repos/{repository}/actions"
    tally, seen = cast(Counter[str], Counter()), cast(set[int], set())
    reason = "request budget exhausted"
    with ThreadPoolExecutor(max_workers=CANDIDATES) as pool:
        for page in itertools.count(1):
            if tally["requests"] + PAGE_REQUESTS > REQUESTS:
                break
            listed = json.loads(
                _api(f"{actions}/workflows/test.yml/runs?branch=dev&status=completed&per_page={CANDIDATES}&page={page}")
            )["workflow_runs"]
            tally["requests"] += 1
            ended("list the dev runs")
            runs = [
                run
                for run in listed
                if run["id"] not in seen
                and _recorded(run, repository)
                and run["updated_at"] <= before
                and usable(graded_head(run))
            ]
            seen.update(run["id"] for run in listed)
            ended("look for their commits in the history")
            if found := _usable(pool, actions, runs, tally, changed, ended):
                return found
            if len(listed) < CANDIDATES:
                reason = "no older dev push runs"
                break
    print(
        f"Searched {tally['searched']} dev push runs in {tally['requests']} of {REQUESTS} GitHub requests, {reason}:"
        f" {tally['unavailable']} kept no manifest or shard coverage, {tally['failed']} failed unit shards,"
        f" {tally['incompatible']} recorded another commit"
    )
    return None


def _in_history(repo: Path, commit: str, head: str) -> bool:
    done = subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", commit, head], capture_output=True)
    return done.returncode == 0


class Early:
    """The tree of the graded head, read in the background while the record of the tests is still downloaded."""

    def __init__(self, repo: Path, head: str) -> None:
        self.repo = repo
        self.head = head
        self.reading: dep_names.Reading | None = None

    def judged(self, commit: str) -> str | None:
        """Return what reruns every test since the commit of a record, and begin to read once nothing does."""
        cause = dep_manifest.global_change(self.repo, commit, self.head)
        if cause is None and self.reading is None:
            self.reading = dep_names.begun(self.repo, commit, self.head)
        return cause

    def close(self) -> None:
        if self.reading is not None:
            self.reading.close()


def main(argv: list[str] | None = None, gate: bool = False) -> int:
    """Plan the tests to leave out. A gate can start long after its run was created, so it takes every record there is
    now, of a commit in the history of the one it grades."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--before", required=True)
    args = parser.parse_args(argv)
    early = Early(args.repo, args.head)
    try:
        return _planned(args, gate, early)
    finally:
        early.close()


def _planned(args: argparse.Namespace, gate: bool, early: Early) -> int:
    before = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if gate else args.before
    found, steps = None, Steps()
    try:
        found = find_record(
            args.repository,
            before,
            early.judged,
            lambda commit: not gate or _in_history(args.repo, commit, args.head),
            steps.ended,
        )
    except UnusableRecord as error:
        print(f"::warning title=Unusable test record::{error}; every test runs.")
    else:
        if found is None:
            print(
                "::notice title=No test record::No dev push run with passed unit shards kept a dependency manifest; every test runs."
            )
    steps.ended("end the search")
    reused = 0
    run_id = commit = ""
    if found is not None:
        run, manifest = found
        run_id, commit = str(run["id"]), manifest["commit"]
        if "global" in manifest:
            print(f"Dev run {run_id} on {commit}: every test invalidated by {manifest['global']}, 0 reused")
        else:
            changed = dep_manifest.changes(args.repo, commit, args.head)
            steps.ended("read the changed files")

            def readers() -> set[str]:
                steps.ended("choose the tests")
                named = dep_names.readers_at(manifest, changed, args.repo, args.head, early.reading)
                steps.ended("read the sources and follow the changed names")
                listed = dep_manifest.relisted(manifest, args.repo, args.head)
                steps.ended("compare the folder listings")
                return named | listed | dep_manifest.outdated(manifest)

            chosen = dep_manifest.plan(manifest, changed, run_id, readers)
            steps.ended("choose the tests")
            args.out.write_text(json.dumps(chosen))
            reused = len(chosen["tests"])
            cause = f" by {chosen['global']}" if chosen["global"] else ""
            print(
                f"Dev run {run_id} on {commit}: {chosen['invalidated']} of {len(manifest['tests'])}"
                f" tests invalidated{cause}, {reused} reused"
            )
    if destination := os.environ.get("GITHUB_OUTPUT"):
        with Path(destination).open("a") as output:
            output.write(f"reused={reused}\nrun={run_id}\ncommit={commit}\n")
    steps.ended("write the plan")
    steps.report()
    rate_limit.report("The test planner")
    return 0


if __name__ == "__main__":
    gc.disable()
    raise SystemExit(main(gate=os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"))
