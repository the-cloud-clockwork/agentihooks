"""Deletes old container images of this repository that nothing uses.

A version goes only when it has no tag, is older than KEEP, is no part of a kept image, was not run by the cluster
and is written nowhere in this repository. Hive images stay longer: until 24 December 2026 their builds pushed only a
moving tag, so one the cluster ran before the lists begin leaves no trace. The runners cannot reach the cluster, so
antoncore saves a daily list of the images it ran. The App token only reads; the workflow token deletes, because all
workflows share its hourly limit.
"""

import argparse
import base64
import gzip
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from collections.abc import Callable, Iterator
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
    "charts/ci-box-settings",
    "charts/ci-runners",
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
ARCHIVE_COMPRESSED_BYTES = 25 * 1024 * 1024
ARCHIVE_BYTES = 100 * 1024 * 1024
ARCHIVE_MEMBERS = 10000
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
    retained: list[str] = field(default_factory=list[str])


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


def repository_heads(requests: list[str] | None = None) -> dict[str, str]:
    root = f"repos/{ORG}/antoncore"
    path = f"{root}/git/ref/heads/main"
    if requests is not None:
        requests.append(path)
    snapshots = {"main": json.loads(gh(path))["object"]["sha"]}
    page = 1
    while True:
        path = f"{root}/pulls?state=open&per_page=100&page={page}"
        if requests is not None:
            requests.append(path)
        rows = json.loads(gh(path))
        for row in rows:
            snapshots[f"pull/{row['number']}"] = row["head"]["sha"]
            snapshots[f"pull/{row['number']}/base"] = row["base"]["sha"]
        if len(rows) < 100:
            return snapshots
        page += 1


def archive_texts(data: bytes) -> Iterator[str]:
    try:
        if len(data) > ARCHIVE_COMPRESSED_BYTES:
            raise RuntimeError("source archive exceeds the compressed byte limit")
        with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as compressed:
            unpacked = compressed.read(ARCHIVE_BYTES + 1)
        if len(unpacked) > ARCHIVE_BYTES:
            raise RuntimeError("source archive exceeds the expanded byte limit")
        if len(unpacked) % 512 or unpacked[-1024:] != b"\0" * 1024:
            raise RuntimeError("source archive was incomplete")
        with tarfile.open(fileobj=io.BytesIO(unpacked), mode="r:") as archive:  # NOSONAR
            for count, member in enumerate(archive, 1):
                if count > ARCHIVE_MEMBERS or member.size > ARCHIVE_BYTES:
                    raise RuntimeError("source archive exceeds its entry limit")
                if member.isdir():
                    continue
                if member.issym():
                    yield member.linkname
                    continue
                if not member.isfile():
                    raise RuntimeError("source archive has an unread file type")
                source = archive.extractfile(member)
                if source is None:
                    raise RuntimeError("source archive file could not be read")
                text = source.read().decode(errors="ignore")
                if member.name.endswith("/.gitmodules") and text.strip():
                    raise RuntimeError("source submodule references were not inventoried")
                yield text
    except (EOFError, tarfile.TarError, zlib.error) as error:
        raise RuntimeError("source archive was incomplete") from error


def repository_pins() -> tuple[set[str], set[str], dict[str, str]]:
    started = time.monotonic()
    requests: list[str] = []
    archives = 0
    try:
        snapshots = repository_heads(requests)
        pins: set[str] = set()
        tags: set[str] = set()
        for commit in sorted(set(snapshots.values())):
            path = f"repos/{ORG}/antoncore/tarball/{commit}"
            requests.append(path)
            archives += 1
            for text in archive_texts(gh(path)):
                pins.update(DIGEST.findall(text))
                tags.update(
                    re.findall(
                        r"(?<![A-Za-z0-9_-])(?:dev-(?:[0-9a-f]{40}|[0-9a-f]{7})|sha-[0-9a-f]{40})(?![A-Za-z0-9_-])",
                        text,
                    )
                )
        return pins, tags, snapshots
    finally:
        print(
            f"Source inventory: {len(requests)} API requests, {archives} archives in {time.monotonic() - started:.1f}s"
        )


def chart_references(lists: list[dict[str, Any]], now: datetime) -> set[str]:
    if not lists:
        raise RuntimeError("no chart image inventory was saved")
    latest = max(lists, key=lambda row: datetime.fromisoformat(row["to"]))
    observed = datetime.fromisoformat(latest["to"])
    if observed.tzinfo is None or not timedelta(0) <= now - observed <= LIST_AGE:
        raise RuntimeError("chart image inventory is stale")
    if not {"pods", "charts", "unread_charts"} <= latest.keys() or latest["unread_charts"]:
        raise RuntimeError("rendered chart image inventory is incomplete")
    families = latest.get("families", [])
    if any(not isinstance(names, list) for names in (latest["pods"], latest["charts"], families)):
        raise RuntimeError("rendered chart references are malformed")
    images: list[Any] = latest["pods"] + latest["charts"] + families
    if not latest["charts"] or any(not isinstance(ref, str) or not ref.strip() for ref in images):
        raise RuntimeError("rendered chart image references are empty or malformed")
    return set(images)


def live_references(path: Path, now: datetime) -> set[str]:
    row = json.loads(path.read_text())
    observed = datetime.fromisoformat(row["observed_at"])
    if observed.tzinfo is None or not timedelta(0) <= now - observed <= timedelta(hours=1):
        raise RuntimeError("live image references are stale or have no valid observation time")
    if not {"pods", "workloads", "runner_sets"} <= set(row["sources"]):
        raise RuntimeError("live image references omit a required source")
    if not isinstance(row["images"], list):
        raise RuntimeError("live image references are malformed")
    images: list[Any] = row["images"]
    if not images or any(not isinstance(ref, str) or not ref.strip() for ref in images):
        raise RuntimeError("live image references are empty or malformed")
    return set(images)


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
    def __init__(self, reader: str, writer: str, *, include_build_tags: bool = False) -> None:
        self.include_build_tags = include_build_tags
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
        tags = tuple(json.loads(fetch(url, self.reader))["metadata"]["container"]["tags"])
        if tags and not (self.include_build_tags and has_only_build_tags(tags) and set(tags) == set(version.tags)):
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


def has_only_build_tags(tags: tuple[str, ...]) -> bool:
    return bool(tags) and all(
        re.fullmatch(r"(?:dev-(?:[0-9a-f]{7}|[0-9a-f]{40})|sha-[0-9a-f]{40})", tag) for tag in tags
    )


def layers(doomed: list[Version], parts: Parts) -> list[Version]:
    left = sorted(doomed, key=lambda version: (version.created, version.id))
    ordered: list[Version] = []
    while left:
        inner = {part for version in left for part in parts[version.digest]}
        outer = [version for version in left if version.digest not in inner]
        ordered += outer
        left = [version for version in left if version.digest in inner]
    return ordered


def inspect(
    packages: Packages,
    package: str,
    in_use: set[str],
    now: datetime,
    *,
    include_build_tags: bool = False,
    protected_tags: set[str] | None = None,
    references: set[str] | None = None,
) -> Report:
    read = packages.registry(package)
    tags = all_tags(read)
    versions = packages.versions(package)
    if unseen := tags - {tag for version in versions for tag in version.tags}:
        raise RuntimeError(f"{len(unseen)} tags were not in the listing, such as {min(unseen)}")
    roots: set[str] = set()
    prefix = f"ghcr.io/{ORG}/{package}"
    retained = sorted(reference for reference in references or set() if reference == prefix)
    if retained:
        return Report(package, len(versions), retained=retained)
    for reference in references or set():
        if not reference.startswith((prefix + ":", prefix + "@")) and reference != prefix:
            continue
        if "@" in reference:
            roots.add(reference.rsplit("@", 1)[1])
        else:
            tag = reference[len(prefix) + 1 :] or "latest"
            matches = {version.digest for version in versions if tag in version.tags}
            if not matches:
                raise RuntimeError(f"referenced image tag {package}:{tag} was not resolved")
            roots.update(matches)
    roots.update(version.digest for version in versions if set(version.tags) & (protected_tags or set()))
    young = now - KEEP_LONGER.get(package, KEEP)
    kept = {
        version.digest
        for version in versions
        if (version.tags and not (include_build_tags and has_only_build_tags(version.tags)))
        or bool(set(version.tags) & (protected_tags or set()))
        or version.created > young
        or version.digest in in_use
    }
    kept |= roots
    present = {version.digest for version in versions}
    pending = kept
    while pending:
        found = {part for row in read_parts(read, pending).values() for part in row}
        pending = (found & present) - kept
        kept = kept | pending
    doomed = [version for version in versions if version.digest not in kept]
    parts = read_parts(read, {version.digest for version in doomed})
    held = with_whole_images(parts, in_use | roots)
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


def render(reports: list[Report], now: datetime) -> str:
    lines = ["| Package | Versions | Candidates | Newest candidate age |", "|---|---|---|---|"]
    for row in reports:
        age = (
            f"{(now - max(version.created for version in row.delete)).total_seconds() / 86400:.1f} days"
            if row.delete
            else "none"
        )
        lines.append(f"| {row.package} | {row.versions} | {len(row.delete)} | {age} |")
    retained = [row for row in reports if row.retained]
    if retained:
        lines.extend(["", "Repository-only references retain every version:"])
        lines.extend(f"* {row.package}: {row.versions} versions retained" for row in retained)
    return "\n".join(lines) + "\n"


def listing(
    reports: list[Report], now: datetime, covered: bool, pins: set[str], include_build_tags: bool
) -> dict[str, Any]:
    candidates = {
        row.package: [
            {
                "digest": version.digest,
                "tags": version.tags,
                "created": version.created.isoformat(),
            }
            for version in row.delete
        ]
        for row in reports
    }
    newest = {
        row.package: int((now - max(version.created for version in row.delete)).total_seconds()) if row.delete else None
        for row in reports
    }
    return {
        "covered": covered,
        "build_tag_listing": include_build_tags,
        "delete": {}
        if include_build_tags
        else {row.package: [version.digest for version in row.delete] for row in reports},
        "candidates": candidates,
        "newest_candidate_age_seconds": newest,
        "build_candidate_count": sum(bool(version.tags) for row in reports for version in row.delete),
        "newest_build_candidate_age_seconds": int(
            (now - max(version.created for row in reports for version in row.delete if version.tags)).total_seconds()
        )
        if any(version.tags for row in reports for version in row.delete)
        else None,
        "protection": {
            "runtime_history_covered": covered,
            "runtime_history_days": COVER.days,
            "checkout_digests": len(pins),
            "antoncore_main_and_open_changes": False,
            "pod_and_chart_tags": False,
            "complete": False,
        },
    }


def apply_cleanup(
    packages: Packages,
    reports: list[Report],
    report: dict[str, Any],
    args: argparse.Namespace,
    lists: list[dict[str, Any]],
) -> int:
    if args.include_build_tags and not report["protection"]["complete"]:
        print("::error::build-tag protection is incomplete; nothing is deleted")
        return 1
    if args.include_build_tags:
        try:
            if repository_heads() != report["protection"]["repository_snapshots"]:
                raise RuntimeError("antoncore main or open changes moved during the listing")
            live_references(args.image_references, datetime.now(UTC))
            chart_references(lists, datetime.now(UTC))
        except (*FAILURES, subprocess.SubprocessError) as error:
            print(f"::error::protection changed before deletion; nothing is deleted: {error}")
            return 1
    gone, refused = delete(packages, reports, args.budget)
    print(f"deleted {gone} versions, {refused} refused")
    return refused


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--report", type=Path, default=Path("image-cleanup.json"))
    parser.add_argument("--budget", type=int, default=400)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--include-build-tags", action="store_true", help="Include old build tags in the listing")
    parser.add_argument("--image-references", type=Path, help="Fresh complete pod, workload and runner set inventory")
    parser.add_argument(
        "--build-listing-reviewed", action="store_true", help="Confirm the prior build listing was reviewed"
    )
    args = parser.parse_args(argv)
    if args.include_build_tags and args.apply and not (args.image_references and args.build_listing_reviewed):
        print(
            "::error::build-tag deletion is disabled until antoncore main and open-change pins are protected and the listing is reviewed"
        )
        return 1
    now = datetime.now(UTC)
    lists = running_lists(now)
    covered = covers(lists, now)
    if not covered:
        level = "error" if args.apply else "warning"
        print(f"::{level}::the lists of images the cluster ran do not cover fifteen days, so nothing may be deleted")
        if args.apply:
            return 1
    checkout_pins = written(args.root)
    pins = set(checkout_pins)
    references: set[str] = set()
    protected_tags: set[str] = set()
    snapshots: dict[str, str] = {}
    if args.image_references:
        try:
            references = live_references(args.image_references, now) | chart_references(lists, now)
            remote_pins, protected_tags, snapshots = repository_pins()
            pins |= remote_pins | {digest for ref in references for digest in DIGEST.findall(ref)}
        except (*FAILURES, subprocess.SubprocessError) as error:
            print(f"::error::image reference inventory is incomplete; nothing is deleted: {error}")
            return 1
    in_use = {digest for row in lists for digest in row["digests"]} | pins
    packages = Packages(
        os.environ["READ_TOKEN"], os.environ["GITHUB_TOKEN"], include_build_tags=args.include_build_tags
    )
    reports: list[Report] = []
    failed = 0
    for package in PACKAGES:
        try:
            reports.append(
                inspect(
                    packages,
                    package,
                    in_use,
                    now,
                    include_build_tags=args.include_build_tags,
                    protected_tags=protected_tags,
                    references=references,
                )
            )
        except FAILURES as error:
            failed += 1
            print(f"::error::{package} was not read, nothing is deleted from it: {error}")
    report = listing(reports, now, covered, checkout_pins, args.include_build_tags)
    report["observed_at"] = now.isoformat()
    report["candidate_count"] = sum(len(row.delete) for row in reports)
    if snapshots:
        report["protection"].update(
            {
                "antoncore_main_and_open_changes": True,
                "pod_and_chart_tags": True,
                "complete": covered and not failed and len(reports) == len(PACKAGES),
                "repository_snapshots": snapshots,
                "live_references": sorted(references),
                "live_inventory_observed_at": json.loads(args.image_references.read_text())["observed_at"],
                "chart_inventory_observed_at": max(row["to"] for row in lists),
                "protected_build_tags": sorted(protected_tags),
                "retained_packages": {row.package: row.retained for row in reports if row.retained},
            }
        )
    text = render(reports, now)
    if args.include_build_tags:
        status = "complete" if report["protection"]["complete"] else "incomplete"
        text = (
            f"Build-tag protection inventory: {status}. Deletion requires a reviewed listing and complete sources.\n\n"
            + text
        )
    print(text)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a") as file:
            file.write(text)
    args.report.write_text(json.dumps(report, indent=1))
    if args.apply:
        failed += apply_cleanup(packages, reports, report, args, lists)
    return int(failed > 0)


if __name__ == "__main__":
    sys.exit(main())
