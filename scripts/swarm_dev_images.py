"""Publish the newest green pair of dev images, the swarm image and the jump image, as one dev version of the swarm
chart, 0.1.0-dev.BATCHTIME. The last published dev chart is the only state: it names its commit, time and digests.

ArgoCD can notice a new chart up to four minutes late, so batches are published 35 minutes apart to roll at least 30
minutes apart.

The worker hives follow a chart of their own, 0.2.0-dev.BATCHTIME, which carries the newest green hive image and is
published at most once in three hours. Its base version keeps it out of the range the services follow. A published chart
restarts no hive that names its exact version, so the chart of one named green commit can be asked for by hand at any
time; the three hours count from the last chart nobody asked for.

The CI lab follows the lab tags of the swarm image, for its scheduler, and of its worker image. They move together to
the newest green commit whose worker image holds its lab code, at most once in three hours, since each move restarts
the scheduler. A commit with the line "Lab-Repair: now" in its message is taken as soon as both its images are there."""

import argparse
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, TypeVar

from scripts.ci_gate_dispatch import graded, short_runs

HOST = "ghcr.io"
OWNER = "the-cloud-clockwork"
SWARM = "agentihooks-swarm"
WORKER = "agentihooks-worker"
HIVE = "agentihooks-hive-worker"
LAB = "agentihooks-ci-lab-worker"
CHART = "charts/agentihooks-swarm"
SOURCE = "deploy/helm/agentihooks-swarm"
CHECKSUMS = "deploy/helm/agentihooks-swarm-deps.sha256"
VERSION = re.compile(r"0\.1\.0-dev\.([0-9]{14})")
HIVE_VERSION = re.compile(r"0\.2\.0-dev\.([0-9]{14})")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
CLOCK = "%Y%m%d%H%M%S"
WINDOW = timedelta(minutes=35)
HIVE_WINDOW = timedelta(hours=3)
LAB_WINDOW = timedelta(hours=3)
LAB_REPAIR = "Lab-Repair: now"
LAB_INPUTS = (
    "docker/ci-lab/**",
    ".github/workflows/ci-lab-image.yml",
    ".github/jobs/ci-lab-image/**",
    ".github/test-requirements.lock",
    ".github/test-excludes.txt",
    ".github/scripts/base-only-deps.sh",
    ".github/ci-tools/browser-crypto.lock",
    ".github/ci-tools/lint-tools.lock",
    ".github/ci-tools/parser.lock",
    "pyproject.toml",
    "scripts/ci_lab/**",
    "scripts/packaging/brain.lock",
    "scripts/ci_lab_smoke.py",
    "scripts/cli_delegates.py",
)
PAUSE = timedelta(minutes=2)
FAILED_ROUNDS = 15
FOLLOW_LIMIT = timedelta(hours=5)
HISTORY = 2000
TIMEOUT_S = 60
ACCEPT = "application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json"
T = TypeVar("T")
NEXT = re.compile(r'<([^>]+)>; rel="next"')


@dataclass(frozen=True)
class Batch:
    commit: str
    swarm: str
    worker: str
    time: datetime

    @property
    def version(self) -> str:
        return f"0.1.0-dev.{self.time.strftime(CLOCK)}"

    @property
    def digests(self) -> tuple[str, str]:
        return self.swarm, self.worker

    @property
    def paced(self) -> datetime:
        return self.time


@dataclass(frozen=True)
class HiveBatch:
    commit: str
    image: str
    time: datetime
    timed: datetime | None = None

    @property
    def version(self) -> str:
        return f"0.2.0-dev.{self.time.strftime(CLOCK)}"

    @property
    def digests(self) -> tuple[str, ...]:
        return (self.image,)

    @property
    def paced(self) -> datetime:
        """When the window began: the time of the last timed chart, which one asked for by hand carries on."""
        return self.timed or self.time


@dataclass(frozen=True)
class LabMove:
    commit: str
    time: datetime


@dataclass(frozen=True)
class Outcome:
    text: str
    due: datetime | None = None


def _run(*command: str) -> str:
    return subprocess.run(command, capture_output=True, text=True, check=True, timeout=TIMEOUT_S).stdout


def _ask(name: str, path: str, method: str = "GET") -> tuple[Any, dict[str, str]]:
    """One anonymous registry read: the JSON body, empty for a HEAD, and the lower case headers."""
    scope = f"https://{HOST}/token?scope=repository:{OWNER}/{name}:pull"
    with urllib.request.urlopen(scope, timeout=TIMEOUT_S) as answer:
        token = json.load(answer)["token"]
    request = urllib.request.Request(f"https://{HOST}{path}", method=method)
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Accept", ACCEPT)
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as answer:
        body = json.load(answer) if method == "GET" else None
        return body, {key.lower(): value for key, value in answer.headers.items()}


def tags(name: str) -> set[str]:
    found: set[str] = set()
    path = f"/v2/{OWNER}/{name}/tags/list?n=1000"
    while path:
        body, headers = _ask(name, path)
        found.update(body["tags"] or [])
        following = NEXT.search(headers.get("link", ""))
        path = following[1] if following else ""
    return found


def digest(name: str, tag: str) -> str:
    _, headers = _ask(name, f"/v2/{OWNER}/{name}/manifests/{tag}", "HEAD")
    found = headers.get("docker-content-digest", "")
    if not DIGEST.fullmatch(found):
        raise SystemExit(f"the registry gave no digest for {name}:{tag}")
    return found


def _last_notes(pattern: re.Pattern[str]) -> tuple[dict[str, str], datetime] | None:
    """The annotations and the time of the newest published chart whose version the pattern names."""
    versions = [tag for tag in tags(CHART) if pattern.fullmatch(tag)]
    if not versions:
        return None
    version = max(versions)
    chart = _run("helm", "show", "chart", f"oci://{HOST}/{OWNER}/{CHART}", "--version", version)
    notes = dict(re.findall(r'^\s+agentihooks/([a-z-]+): "?([^"\n]+)"?$', chart, re.MULTILINE))
    return notes, datetime.strptime(version.rsplit(".", 1)[1], CLOCK).replace(tzinfo=UTC)


def last_batch() -> Batch | None:
    if (found := _last_notes(VERSION)) is None:
        return None
    notes, time = found
    return Batch(notes["commit"], notes["swarm-digest"], notes["jump-digest"], time)


def last_hive_batch() -> HiveBatch | None:
    if (found := _last_notes(HIVE_VERSION)) is None:
        return None
    notes, time = found
    timed = notes.get("timed-batch")
    return HiveBatch(notes["commit"], notes["hive-digest"], time, datetime.fromisoformat(timed) if timed else None)


def newest_pair(repository: str, history: list[str], last: Batch | None) -> str | None:
    """The newest commit after the last batch's own that has both images and a green short set."""
    swarm, worker = tags(SWARM), tags(WORKER)
    for commit in history:
        if last and commit == last.commit:
            return None
        if f"dev-{commit[:7]}" in swarm and f"sha-{commit}" in worker and graded(repository, commit):
            return commit
    return None


def newest_hive(repository: str, history: list[str], last: HiveBatch | None) -> str | None:
    """The newest commit after the last hive batch's own that has a hive image and a green short set."""
    built = tags(HIVE)
    for commit in history:
        if last and commit == last.commit:
            return None
        if f"dev-{commit}" in built and graded(repository, commit):
            return commit
    return None


def held(last: Batch | HiveBatch | None, candidate: Batch | HiveBatch, window: timedelta = WINDOW) -> str | None:
    """Why the candidate is not published, or None when it is."""
    if last is None:
        return None
    if last.digests == candidate.digests:
        return f"it carries the digests of {last.version}"
    if candidate.time - last.paced < window:
        return f"{last.version} is younger than {int(window.total_seconds() // 60)} minutes"
    return None


def due(last: Batch | HiveBatch | None, candidate: Batch | HiveBatch, window: timedelta = WINDOW) -> datetime | None:
    """When a held candidate is published, or None when it carries nothing new."""
    return None if last is None or last.digests == candidate.digests else last.paced + window


def write_tags(chart: Path, swarm: str, worker: str) -> None:
    """Replace the chart's own dev tag of both service images, or fail when either is not there exactly once."""
    values = chart / "values.yaml"
    text = values.read_text()
    for name, tag in ((SWARM, swarm), (WORKER, worker)):
        text, count = re.subn(rf"(repository: {HOST}/{OWNER}/{name}\n +tag: )dev\n", rf"\g<1>{tag}\n", text)
        if count != 1:
            raise SystemExit(f"{values} names the dev tag of {name} {count} times, not once")
    values.write_text(text)


def _pack(batch: Batch | HiveBatch, digests: dict[str, str], chart: Path, destination: Path) -> Path:
    notes = {"batch-time": batch.time.isoformat(), "commit": batch.commit, **digests}
    with (chart / "Chart.yaml").open("a") as output:
        output.write("annotations:\n" + "".join(f'  agentihooks/{key}: "{value}"\n' for key, value in notes.items()))
    _run("helm", "package", str(chart), "--version", batch.version, "--app-version", "dev", "-d", str(destination))
    return destination / f"agentihooks-swarm-{batch.version}.tgz"


def package(batch: Batch, chart: Path, destination: Path) -> Path:
    write_tags(chart, f"dev@{batch.swarm}", f"dev@{batch.worker}")
    return _pack(batch, {"swarm-digest": batch.swarm, "jump-digest": batch.worker}, chart, destination)


def package_hive(batch: HiveBatch, chart: Path, destination: Path) -> Path:
    values = chart / "values.yaml"
    text, count = re.subn(r'^  devImage: ""$', f"  devImage: dev@{batch.image}", values.read_text(), flags=re.MULTILINE)
    if count != 1:
        raise SystemExit(f"{values} names the hive dev image {count} times, not once")
    values.write_text(text)
    timed = {"timed-batch": batch.timed.isoformat()} if batch.timed else {}
    return _pack(batch, {"hive-digest": batch.image, **timed}, chart, destination)


def _history() -> list[str]:
    return _run("git", "log", f"--max-count={HISTORY}", "--format=%H").split()


def _after(history: list[str], last: HiveBatch | LabMove | None) -> list[str]:
    """The commits newer than the last one's own."""
    return history[: history.index(last.commit)] if last and last.commit in history else history


def _push(commit: str, pack: Callable[[Path, Path], Path]) -> None:
    """Pack the chart as the commit holds it and push it."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        _run("git", "archive", "--output", str(root / "chart.tar"), commit, SOURCE, CHECKSUMS)
        _run("tar", "-xf", str(root / "chart.tar"), "-C", folder)
        subprocess.run(["sha256sum", "-c", CHECKSUMS], cwd=root, check=True, timeout=TIMEOUT_S)
        _run("helm", "push", str(pack(root / SOURCE, root)), f"oci://{HOST}/{OWNER}/charts")


def publish(repository: str, now: datetime) -> Outcome:
    last = last_batch()
    commit = newest_pair(repository, _history(), last)
    if commit is None:
        return Outcome("Nothing published: no newer commit has a green short set and both images")
    batch = Batch(commit, digest(SWARM, f"dev-{commit[:7]}"), digest(WORKER, f"sha-{commit}"), now)
    if reason := held(last, batch):
        return Outcome(f"Nothing published: {reason}", due(last, batch))
    _push(commit, lambda chart, destination: package(batch, chart, destination))
    return Outcome(f"Published {batch.version} from {commit}: swarm {batch.swarm}, jump {batch.worker}")


def publish_hive(repository: str, now: datetime) -> Outcome:
    last = last_hive_batch()
    commit = newest_hive(repository, _history(), last)
    if commit is None:
        return Outcome("No hive chart published: no newer commit has a green short set and a hive image")
    batch = HiveBatch(commit, digest(HIVE, f"dev-{commit}"), now)
    if reason := held(last, batch, HIVE_WINDOW):
        return Outcome(f"No hive chart published: {reason}", due(last, batch, HIVE_WINDOW))
    return _send_hive(last, batch)


def _send_hive(last: HiveBatch | None, batch: HiveBatch) -> Outcome:
    """Publish the chart unless a run beside this one published a hive chart since the last one was read."""
    if last_hive_batch() != last:
        return Outcome("No hive chart published: another run published one meanwhile", batch.time + PAUSE)
    _push(batch.commit, lambda chart, destination: package_hive(batch, chart, destination))
    return Outcome(f"Published hive chart {batch.version} from {batch.commit}: hive {batch.image}")


def publish_asked_hive(repository: str, commit: str, now: datetime) -> Outcome:
    """Publish the hive chart of one commit asked for by hand, outside the window, or fail with the reason."""
    last, history = last_hive_batch(), _history()
    if last and last.commit not in history or commit not in _after(history, last):
        raise SystemExit(f"No hive chart published: {commit!r} is no commit of dev after the last hive chart's own")
    if newest_hive(repository, [commit], last) is None:
        raise SystemExit(f"No hive chart published: {commit} has no green short set or no hive image")
    batch = HiveBatch(commit, digest(HIVE, f"dev-{commit}"), now, last.paced if last else None)
    if reason := held(last, batch, window=timedelta()):
        raise SystemExit(f"No hive chart published: {reason}")
    outcome = _send_hive(last, batch)
    if outcome.due:
        raise SystemExit(outcome.text)
    return outcome


def _attempt(call: Callable[[], T]) -> T | None:
    try:
        return call()
    except (OSError, subprocess.SubprocessError) as error:
        print(f"Tried again in the next round: {error}", flush=True)
        return None


def follow(repository: str, head: str, now: Callable[[], datetime], sleep: Callable[[float], None]) -> None:
    """Publish again until no chart waits for its window and no image is being built, or a newer push takes over."""
    failures, end = 0, now() + FOLLOW_LIMIT
    while now() < end:
        runs = _attempt(partial(short_runs, repository))
        own = max((run["run_number"] for run in runs or [] if run["head_sha"] == head), default=None)
        if own is not None and any(run["run_number"] > own for run in runs or []):
            print("A newer push publishes from here")
            return
        failed = runs is None
        pending = runs is None or any(run["status"] != "completed" for run in runs)
        wait = PAUSE
        for send in (publish, publish_hive, move_lab):
            outcome = _attempt(partial(send, repository, now()))
            if outcome:
                print(outcome.text, flush=True)
                if outcome.due:
                    pending = True
                    wait = min(wait, outcome.due - now())
            else:
                pending = failed = True
        failures = failures + 1 if failed else 0
        if failures == FAILED_ROUNDS:
            raise SystemExit(f"{failures} rounds in a row failed")
        if not pending:
            return
        sleep(max(wait.total_seconds(), 1))
    raise SystemExit(f"A chart or an image still waits after {FOLLOW_LIMIT}")


def _lab_notes(name: str) -> dict[str, str]:
    """The annotations of an image's lab tag, empty when it has none."""
    if "lab" not in tags(name):
        return {}
    body, _ = _ask(name, f"/v2/{OWNER}/{name}/manifests/lab")
    notes: dict[str, str] = body.get("annotations") or {}
    return notes


def last_lab_move() -> LabMove | None:
    """What the scheduler image's lab tag says of the last move, or None when no move wrote it."""
    notes = _lab_notes(SWARM)
    if "agentihooks/commit" not in notes:
        return None
    return LabMove(notes["agentihooks/commit"], datetime.fromisoformat(notes["agentihooks/moved-at"]))


def _same_lab_code(worker: str, commit: str) -> bool:
    paths = [f":(glob){path}" for path in LAB_INPUTS]
    return not _run("git", "diff", "--name-only", "--no-renames", f"{worker}..{commit}", "--", *paths).strip()


def newest_lab(repository: str, history: list[str], last: LabMove | None) -> tuple[str, str] | None:
    """The newest green commit after the last move's own that has a scheduler image, and the commit of the worker image
    that holds its lab code. A worker image is built only when its inputs change, so an older one can hold it; a commit
    whose worker image is not built yet is passed over."""
    schedulers, workers = tags(SWARM), tags(LAB)
    for index, commit in enumerate(history):
        if last and commit == last.commit:
            return None
        if f"dev-{commit[:7]}" not in schedulers or not graded(repository, commit):
            continue
        worker = next((older for older in history[index:] if f"dev-{older[:7]}" in workers), None)
        if worker and _same_lab_code(worker, commit):
            return commit, worker
    return None


def _repairs(history: list[str], last: LabMove) -> set[str]:
    """The commits after the last move whose message carries the repair line."""
    marked = _run("git", "log", f"--max-count={HISTORY}", "--format=%H", f"--grep=^{LAB_REPAIR}$").split()
    return set(marked) & set(_after(history, last))


def _tag_lab(name: str, commit: str, now: datetime) -> None:
    image = f"{HOST}/{OWNER}/{name}"
    notes = {"commit": commit, "moved-at": now.isoformat()}
    annotations = [
        part for key, value in notes.items() for part in ("--annotation", f"index:agentihooks/{key}={value}")
    ]
    _run("docker", "buildx", "imagetools", "create", *annotations, "--tag", f"{image}:lab", f"{image}:dev-{commit[:7]}")


def move_lab(repository: str, now: datetime) -> Outcome:
    """Point the lab tags, which the CI lab's scheduler and workers follow, at the newest green pair of images. The
    scheduler's tag moves last, since it records the move: a move cut in half is repeated by the next round."""
    last, history = last_lab_move(), _history()
    repairs: set[str] = _repairs(history, last) if last else set()
    soon = now + PAUSE if any(graded(repository, commit) for commit in repairs) else None
    pair = newest_lab(repository, history, last)
    if pair is None:
        return Outcome("Lab tags kept: no newer green commit has both lab images", soon)
    commit, worker = pair
    if last and now - last.time < LAB_WINDOW and not repairs & set(history[history.index(commit) :]):
        hours = LAB_WINDOW // timedelta(hours=1)
        return Outcome(f"Lab tags kept: they moved less than {hours} hours ago", soon or last.time + LAB_WINDOW)
    if _lab_notes(LAB).get("agentihooks/commit") != worker:
        _tag_lab(LAB, worker, now)
    _tag_lab(SWARM, commit, now)
    return Outcome(f"Lab tags moved to the scheduler image of {commit} and the worker image of {worker}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("publish")
    actions.add_parser("publish-hive").add_argument("--commit")
    actions.add_parser("move-lab")
    actions.add_parser("follow").add_argument("--head", required=True)
    actions.add_parser("release-tags").add_argument("version")
    args = parser.parse_args(argv)
    if args.action == "release-tags":
        write_tags(Path(SOURCE), args.version, args.version)
        return 0
    repository = os.environ["GITHUB_REPOSITORY"]
    if args.action == "follow":
        follow(repository, args.head, now=lambda: datetime.now(UTC), sleep=time.sleep)
        return 0
    now = datetime.now(UTC)
    if args.action == "publish-hive" and args.commit is not None:
        outcome = publish_asked_hive(repository, args.commit, now).text
    else:
        send = {"publish": publish, "publish-hive": publish_hive, "move-lab": move_lab}[args.action]
        outcome = send(repository, now).text
    print(outcome)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a") as output:
            output.write(f"{outcome}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
