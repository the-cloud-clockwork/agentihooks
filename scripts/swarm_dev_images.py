"""Publish the newest green pair of dev images, the swarm image and the jump image, as one dev version of the swarm
chart, 0.1.0-dev.BATCHTIME. The last published dev chart is the only state: it names its commit, time and digests.

ArgoCD can notice a new chart up to four minutes late, so batches are published 35 minutes apart to roll at least 30
minutes apart."""

import argparse
import json
import os
import re
import subprocess
import tempfile
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from scripts.ci_gate_dispatch import graded

HOST = "ghcr.io"
OWNER = "the-cloud-clockwork"
SWARM = "agentihooks-swarm"
WORKER = "agentihooks-worker"
CHART = "charts/agentihooks-swarm"
SOURCE = "deploy/helm/agentihooks-swarm"
CHECKSUMS = "deploy/helm/agentihooks-swarm-deps.sha256"
VERSION = re.compile(r"0\.1\.0-dev\.([0-9]{14})")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
CLOCK = "%Y%m%d%H%M%S"
WINDOW = timedelta(minutes=35)
HISTORY = 2000
TIMEOUT_S = 60
ACCEPT = "application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json"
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


def last_batch() -> Batch | None:
    versions = [tag for tag in tags(CHART) if VERSION.fullmatch(tag)]
    if not versions:
        return None
    version = max(versions)
    chart = _run("helm", "show", "chart", f"oci://{HOST}/{OWNER}/{CHART}", "--version", version)
    notes = dict(re.findall(r'^\s+agentihooks/([a-z-]+): "?([^"\n]+)"?$', chart, re.MULTILINE))
    time = datetime.strptime(version.rsplit(".", 1)[1], CLOCK).replace(tzinfo=UTC)
    return Batch(notes["commit"], notes["swarm-digest"], notes["jump-digest"], time)


def newest_pair(repository: str, history: list[str], last: Batch | None) -> str | None:
    """The newest commit after the last batch's own that has both images and a green short set."""
    swarm, worker = tags(SWARM), tags(WORKER)
    for commit in history:
        if last and commit == last.commit:
            return None
        if f"dev-{commit[:7]}" in swarm and f"sha-{commit}" in worker and graded(repository, commit):
            return commit
    return None


def held(last: Batch | None, candidate: Batch) -> str | None:
    """Why the candidate is not published, or None when it is."""
    if last is None:
        return None
    if last.digests == candidate.digests:
        return f"both digests are those of {last.version}"
    if candidate.time - last.time < WINDOW:
        return f"{last.version} is younger than {int(WINDOW.total_seconds() // 60)} minutes"
    return None


def write_tags(chart: Path, swarm: str, worker: str) -> None:
    """Replace the chart's own dev tag of both service images, or fail when either is not there exactly once."""
    values = chart / "values.yaml"
    text = values.read_text()
    for name, tag in ((SWARM, swarm), (WORKER, worker)):
        text, count = re.subn(rf"(repository: {HOST}/{OWNER}/{name}\n +tag: )dev\n", rf"\g<1>{tag}\n", text)
        if count != 1:
            raise SystemExit(f"{values} names the dev tag of {name} {count} times, not once")
    values.write_text(text)


def package(batch: Batch, chart: Path, destination: Path) -> Path:
    write_tags(chart, f"dev@{batch.swarm}", f"dev@{batch.worker}")
    notes = {
        "batch-time": batch.time.isoformat(),
        "commit": batch.commit,
        "swarm-digest": batch.swarm,
        "jump-digest": batch.worker,
    }
    with (chart / "Chart.yaml").open("a") as output:
        output.write("annotations:\n" + "".join(f'  agentihooks/{key}: "{value}"\n' for key, value in notes.items()))
    _run("helm", "package", str(chart), "--version", batch.version, "--app-version", "dev", "-d", str(destination))
    return destination / f"agentihooks-swarm-{batch.version}.tgz"


def publish(repository: str, now: datetime) -> str:
    last = last_batch()
    history = _run("git", "log", f"--max-count={HISTORY}", "--format=%H").split()
    commit = newest_pair(repository, history, last)
    if commit is None:
        return "Nothing published: no newer commit has a green short set and both images"
    batch = Batch(commit, digest(SWARM, f"dev-{commit[:7]}"), digest(WORKER, f"sha-{commit}"), now)
    if reason := held(last, batch):
        return f"Nothing published: {reason}"
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        _run("git", "archive", "--output", str(root / "chart.tar"), commit, SOURCE, CHECKSUMS)
        _run("tar", "-xf", str(root / "chart.tar"), "-C", folder)
        subprocess.run(["sha256sum", "-c", CHECKSUMS], cwd=root, check=True, timeout=TIMEOUT_S)
        _run("helm", "push", str(package(batch, root / SOURCE, root)), f"oci://{HOST}/{OWNER}/charts")
    return f"Published {batch.version} from {commit}: swarm {batch.swarm}, jump {batch.worker}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("publish")
    actions.add_parser("release-tags").add_argument("version")
    args = parser.parse_args(argv)
    if args.action == "release-tags":
        write_tags(Path(SOURCE), args.version, args.version)
        return 0
    outcome = publish(os.environ["GITHUB_REPOSITORY"], datetime.now(UTC))
    print(outcome)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a") as output:
            output.write(f"{outcome}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
