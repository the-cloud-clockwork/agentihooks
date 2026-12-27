"""Deletes old container images of this repository that nothing uses.

A version goes only when it has no tag, is older than KEEP, is no part of a kept image, was not run by the cluster
and is written nowhere in this repository. Hive images stay longer: until 24 December 2026 their builds pushed only a
moving tag, so one the cluster ran before the lists begin leaves no trace. The runners cannot reach the cluster, so
antoncore saves a daily list of the images it ran. The App token only reads; the workflow token deletes, because all
workflows share its hourly limit.
"""

import argparse
import base64
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.client import HTTPException
from pathlib import Path
from typing import Any

ORG = "the-cloud-clockwork"
API = "https://api.github.com"
REGISTRY = "https://ghcr.io"
PACKAGES = (
    "agentihooks-ci-lab-worker",
    "agentihooks-hive-worker",
    "agentihooks-swarm",
    "agentihooks-worker",
    "agentihooks-worker-base",
    "agentihooks-worker-proof",
    "charts/agentihooks-swarm",
)
KEEP = timedelta(days=14)
KEEP_LONGER = {"agentihooks-hive-worker": timedelta(days=45)}
LISTS = f"repos/{ORG}/antoncore/actions/artifacts"
LIST_BRANCHES = frozenset({"main", "dev"})
LIST_DAYS = 1
COVER = timedelta(days=15)
LIST_AGE = timedelta(hours=36)
TAGS_PAGE = 1000
READERS = 16
TOKEN_SECONDS = 200
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
MANIFESTS = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)
FAILURES = (OSError, HTTPException, KeyError, TypeError, ValueError, RuntimeError)
Parts = dict[str, list[str]]


@dataclass(frozen=True)
class Version:
    id: int
    digest: str
    tags: tuple[str, ...]
    created: datetime


@dataclass
class Report:
    package: str
    versions: int = 0
    parts: Parts = field(default_factory=dict[str, list[str]])
    delete: list[Version] = field(default_factory=list[Version])


def fetch(url: str, headers: dict[str, str], method: str = "GET") -> bytes:
    request = urllib.request.Request(url, headers=headers, method=method)
    last = 4 if method == "GET" else 0
    for attempt in range(last + 1):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            asked = error.headers.get("Retry-After")
            if attempt == last or (not asked and error.code != 429 and error.code < 500):
                raise
            time.sleep(int(asked or 2**attempt))
        except (OSError, HTTPException):
            if attempt == last:
                raise
            time.sleep(2**attempt)
    raise AssertionError


def gh(path: str) -> bytes:
    environment = {**os.environ, "GH_TOKEN": os.environ["READ_TOKEN"]}
    return subprocess.run(["gh", "api", path], env=environment, capture_output=True, check=True, timeout=120).stdout


def running_lists(now: datetime) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for age in range(LIST_DAYS + 1):
        name = f"running-images-{(now - timedelta(days=age)).date()}"
        for row in json.loads(gh(f"{LISTS}?name={name}"))["artifacts"]:
            if not row["expired"] and row["workflow_run"]["head_branch"] in LIST_BRANCHES:
                with zipfile.ZipFile(io.BytesIO(gh(f"{LISTS}/{row['id']}/zip"))) as archive:
                    found.append(json.loads(archive.read("running-images.json")))
    return [row for row in found if row["digests"]]


def covers(lists: list[dict[str, Any]], now: datetime) -> bool:
    spans = sorted(
        ((datetime.fromisoformat(row["to"]), datetime.fromisoformat(row["from"])) for row in lists), reverse=True
    )
    if not spans or now - spans[0][0] > LIST_AGE:
        return False
    newest, reached = spans[0]
    for end, start in spans:
        if end >= reached:
            reached = min(reached, start)
    return newest - reached >= COVER


def written(root: Path) -> set[str]:
    found: set[str] = set()
    for path in root.rglob("*"):
        if path.relative_to(root).parts[0] != ".git" and path.is_file() and not path.is_symlink():
            found |= set(DIGEST.findall(path.read_text(errors="ignore")))
    return found


class Packages:
    def __init__(self, reader: str, writer: str) -> None:
        self.reader = {"Authorization": f"Bearer {reader}", "Accept": "application/vnd.github+json"}
        self.writer = {**self.reader, "Authorization": f"Bearer {writer}"}
        self.basic = base64.b64encode(f"token:{reader}".encode()).decode()

    def url(self, package: str) -> str:
        return f"{API}/orgs/{ORG}/packages/container/{urllib.parse.quote(package, safe='')}"

    def versions(self, package: str) -> list[Version]:
        expected = json.loads(fetch(self.url(package), self.reader))["version_count"]
        found: dict[int, Version] = {}
        page = 1
        while True:
            rows = json.loads(fetch(f"{self.url(package)}/versions?per_page=100&page={page}", self.reader))
            for row in rows:
                tags = tuple(row["metadata"]["container"]["tags"])
                found[row["id"]] = Version(row["id"], row["name"], tags, datetime.fromisoformat(row["created_at"]))
            if len(rows) < 100:
                if len(found) < expected:
                    raise RuntimeError(f"{len(found)} of {expected} versions were listed")
                return list(found.values())
            page += 1

    def registry(self, package: str) -> Callable[[str], dict[str, Any]]:
        scope = urllib.parse.urlencode({"service": "ghcr.io", "scope": f"repository:{ORG}/{package}:pull"})
        held: list[tuple[float, str]] = []

        def read(path: str) -> dict[str, Any]:
            if not held or time.monotonic() - held[-1][0] > TOKEN_SECONDS:
                login = {"Authorization": f"Basic {self.basic}"}
                held.append((time.monotonic(), json.loads(fetch(f"{REGISTRY}/token?{scope}", login))["token"]))
            headers = {"Authorization": f"Bearer {held[-1][1]}", "Accept": MANIFESTS}
            return json.loads(fetch(f"{REGISTRY}/v2/{ORG}/{package}/{path}", headers))

        return read

    def delete(self, package: str, version: Version) -> bool:
        url = f"{self.url(package)}/versions/{version.id}"
        if json.loads(fetch(url, self.reader))["metadata"]["container"]["tags"]:
            return False
        fetch(url, self.writer, "DELETE")
        return True


def all_tags(read: Callable[[str], dict[str, Any]]) -> set[str]:
    found: set[str] = set()
    last = ""
    while True:
        query = urllib.parse.urlencode({"n": TAGS_PAGE, "last": last})
        rows: list[str] = read(f"tags/list?{query}")["tags"] or []
        if not rows:
            return found
        found |= set(rows)
        last = rows[-1]


def read_parts(read: Callable[[str], dict[str, Any]], digests: set[str]) -> Parts:
    def one(digest: str) -> list[str]:
        return [part["digest"] for part in read(f"manifests/{digest}").get("manifests", [])]

    with ThreadPoolExecutor(READERS) as pool:
        ordered = sorted(digests)
        return dict(zip(ordered, pool.map(one, ordered)))


def with_whole_images(parts: Parts, in_use: set[str]) -> set[str]:
    held = set(in_use)
    while above := {image for image, row in parts.items() if image not in held and held.intersection(row)}:
        held |= above
    while below := {part for image in held for part in parts.get(image, [])} - held:
        held |= below
    return held


def layers(doomed: list[Version], parts: Parts) -> list[Version]:
    left = sorted(doomed, key=lambda version: (version.created, version.id))
    ordered: list[Version] = []
    while left:
        inner = {part for version in left for part in parts[version.digest]}
        outer = [version for version in left if version.digest not in inner]
        ordered += outer
        left = [version for version in left if version.digest in inner]
    return ordered


def inspect(packages: Packages, package: str, in_use: set[str], now: datetime) -> Report:
    read = packages.registry(package)
    tags = all_tags(read)
    versions = packages.versions(package)
    if unseen := tags - {tag for version in versions for tag in version.tags}:
        raise RuntimeError(f"{len(unseen)} tags were not in the listing, such as {min(unseen)}")
    young = now - KEEP_LONGER.get(package, KEEP)
    kept = {
        version.digest for version in versions if version.tags or version.created > young or version.digest in in_use
    }
    present = {version.digest for version in versions}
    pending = kept
    while pending:
        found = {part for row in read_parts(read, pending).values() for part in row}
        pending = (found & present) - kept
        kept = kept | pending
    doomed = [version for version in versions if version.digest not in kept]
    parts = read_parts(read, {version.digest for version in doomed})
    held = with_whole_images(parts, in_use)
    doomed = [version for version in doomed if version.digest not in held]
    return Report(package, len(versions), parts, layers(doomed, parts))


def delete(packages: Packages, reports: list[Report], budget: int) -> tuple[int, int]:
    gone = failed = 0
    for report in reports:
        spared: set[str] = set()
        for version in report.delete:
            if gone + failed >= budget:
                return gone, failed
            done = False
            if version.digest not in spared:
                try:
                    done = packages.delete(report.package, version)
                except FAILURES as error:
                    failed += 1
                    print(f"::error::{report.package}@{version.digest} was not deleted: {error}")
            gone += done
            if not done:
                spared |= set(report.parts[version.digest])
    return gone, failed


def render(reports: list[Report]) -> str:
    lines = ["| Package | Versions | No longer used |", "|---|---|---|"]
    lines += [f"| {row.package} | {row.versions} | {len(row.delete)} |" for row in reports]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--report", type=Path, default=Path("image-cleanup.json"))
    parser.add_argument("--budget", type=int, default=400)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)

    now = datetime.now(UTC)
    lists = running_lists(now)
    covered = covers(lists, now)
    if not covered:
        level = "error" if args.apply else "warning"
        print(f"::{level}::the lists of images the cluster ran do not cover fifteen days, so nothing may be deleted")
        if args.apply:
            return 1
    in_use = {digest for row in lists for digest in row["digests"]} | written(args.root)
    packages = Packages(os.environ["READ_TOKEN"], os.environ["GITHUB_TOKEN"])
    reports: list[Report] = []
    failed = 0
    for package in PACKAGES:
        try:
            reports.append(inspect(packages, package, in_use, now))
        except FAILURES as error:
            failed += 1
            print(f"::error::{package} was not read, nothing is deleted from it: {error}")
    text = render(reports)
    print(text)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a") as file:
            file.write(text)
    listed = {row.package: [version.digest for version in row.delete] for row in reports}
    args.report.write_text(json.dumps({"covered": covered, "delete": listed}, indent=1))
    if args.apply:
        gone, refused = delete(packages, reports, args.budget)
        failed += refused
        print(f"deleted {gone} versions, {refused} refused")
    return int(failed > 0)


if __name__ == "__main__":
    sys.exit(main())
