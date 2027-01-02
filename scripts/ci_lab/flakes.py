"""The lab flakes export: the flake rows of every lab flakes object written within a window, as one flake ledger file.

agentihooks ci lab flakes --out FOLDER [--hours N] [--objects ROOT] reads a local objects folder, or the lab object
store named by the CI_LAB_MINIO_* settings, and writes FOLDER/lab-flakes.jsonl for tests.flake_budget.
The scheduler answers the same week of rows to the swarm tick on its control port.
"""

import argparse
import json
import re
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from scripts.ci_lab.objects import ROOT, LocalObjects, Objects, S3Objects
from scripts.swarm_v2.artifacts.base import ArtifactError
from scripts.swarm_v2.artifacts.object_store import PAGES
from scripts.swarm_v2.filesystem import contain

__all__ = ["NAME", "PREFIX", "command", "declare", "export", "modified", "week"]

NAME = "lab-flakes.jsonl"
PREFIX = f"{ROOT}flakes/"
HOUR_S = 3600
WINDOW_HOURS = 168


def modified(objects: Objects, prefix: str) -> dict[str, float]:
    """Return every object path under a prefix with the epoch second it was written."""
    if isinstance(objects, LocalObjects):
        return {path: contain(objects.root, path).stat().st_mtime for path in objects.keys(prefix)}
    return _listed(cast(S3Objects, objects), prefix)


def _written(objects: Objects, since_s: float) -> list[tuple[float, bytes]]:
    written = modified(objects, PREFIX)
    return [(written[path], objects.read(path)) for path in sorted(written) if written[path] >= since_s]


def week(objects: Objects, clock_ms: Callable[[], int]) -> list[dict[str, str]]:
    """Return the test, unit key and UTC write time of every flaky row the export of the last 168 hours holds, in its
    order."""
    return [
        {"test": row["test"], "run": row["run"], "at": datetime.fromtimestamp(at, UTC).isoformat()}
        for at, body in _written(objects, clock_ms() / 1000 - WINDOW_HOURS * HOUR_S)
        for row in map(json.loads, filter(bytes.strip, body.splitlines()))
        if row["outcome"] == "flaky"
    ]


def snapshot(objects: Objects, clock_ms: Callable[[], int] | None = None) -> tuple[dict[str, str], ...] | None:
    from time import time

    from botocore.exceptions import BotoCoreError, ClientError  # pyright: ignore[reportMissingTypeStubs]

    try:
        rows = week(objects, clock_ms or (lambda: int(time() * 1000)))
    except (OSError, ValueError, KeyError, TypeError, BotoCoreError, ClientError):
        print("Lab flake snapshot unavailable: store read failed")
        return None
    return tuple({**row, "outcome": "flaky"} for row in sorted(rows, key=lambda row: row["at"], reverse=True))


def check_text(rows: tuple[dict[str, str], ...], room: int, size: Callable[[str], int]) -> str:
    start, end = "\n\n```lab-flakes-v1\n", "```\n"
    lines: list[str] = []
    used = size(start + end)
    for row in rows:
        line = json.dumps({key: row[key] for key in ("test", "run", "outcome", "at")}) + "\n"
        if used + size(line) > room:
            break
        lines.append(line)
        used += size(line)
    print(f"Lab flake rows: {len(rows)}, published: {len(lines)}, cut: {len(rows) - len(lines)}")
    return start + "".join(lines) + end


def _check_rows(text: str, now_s: float) -> list[dict[str, Any]] | None:
    marker = "\n\n```lab-flakes-v1\n"
    if marker not in text:
        return None
    body, separator, _ = text.split(marker, 1)[1].partition("```\n")
    if not separator:
        raise ValueError("incomplete lab flake snapshot")
    rows: list[dict[str, Any]] = []
    for line in body.splitlines():
        row = json.loads(line)
        if set(row) != {"test", "run", "outcome", "at"} or not all(isinstance(value, str) for value in row.values()):
            raise ValueError("invalid lab flake snapshot row")
        at = datetime.fromisoformat(row["at"])
        if at.tzinfo is None or row["outcome"] != "flaky":
            raise ValueError("invalid lab flake snapshot time or outcome")
        stamp = at.timestamp()
        if now_s - WINDOW_HOURS * HOUR_S < stamp <= now_s:
            rows.append({**row, "at": stamp})
    return rows


def _head_snapshot(
    repository: str, app: str, head: str, now_s: float, fetch: Callable[[str], Any]
) -> tuple[float, int, list[dict[str, Any]]] | None:
    found: list[dict[str, Any]] = []
    for page in range(1, 11):
        runs = fetch(f"repos/{repository}/commits/{head}/check-runs?filter=all&per_page=100&page={page}")["check_runs"]
        found.extend(
            run
            for run in runs
            if run.get("app", {}).get("slug") == app
            and run.get("name") in {"Gate — Required", "lab/required", "lab-shadow/required"}
            and run.get("status") == "completed"
            and run.get("completed_at")
        )
        if len(runs) < 100:
            break
    else:
        raise ValueError("lab flake check listing exceeded its page limit")
    for run in sorted(found, key=lambda run: (run["completed_at"], run["id"]), reverse=True):
        at = datetime.fromisoformat(run["completed_at"]).timestamp()
        if now_s - WINDOW_HOURS * HOUR_S < at <= now_s:
            output = cast(dict[str, Any], run.get("output") or {})
            rows = (
                []
                if "Lab flake snapshot: empty (lab-flakes-v1)" in str(output.get("summary") or "")
                else _check_rows(str(output.get("text") or ""), now_s)
            )
            if rows is not None:
                return at, int(run["id"]), rows
    return None


def checks_export(repository: str, app: str, now_s: float, out: Path, fetch: Callable[[str], Any]) -> Path:
    from concurrent.futures import ThreadPoolExecutor

    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository) or not app:
        raise ValueError("lab flake snapshot needs a repository and trusted app")
    since = datetime.fromtimestamp(now_s - WINDOW_HOURS * HOUR_S, UTC).isoformat()
    commits = cast(list[dict[str, Any]], fetch(f"repos/{repository}/commits?sha=dev&since={since}&per_page=100&page=1"))

    def read(head: str) -> tuple[float, int, list[dict[str, Any]]] | None:
        return _head_snapshot(repository, app, head, now_s, fetch)

    with ThreadPoolExecutor(max_workers=8) as pool:
        candidates = [
            candidate
            for candidate in pool.map(read, (str(commit["sha"]) for commit in commits))
            if candidate is not None
        ]
    if len(commits) == 100:
        print("Lab flake snapshot discovery limited to 100 recent development heads")
    latest = max(candidates, key=lambda candidate: (candidate[0], candidate[1]), default=None)
    if latest is None:
        raise ValueError("no recent trusted lab flake snapshot found within the listing limit")
    out.mkdir(parents=True, exist_ok=True)
    target = out / "check-flakes.jsonl"
    target.write_text("".join(json.dumps(row) + "\n" for row in latest[2]))
    print(f"Lab flake snapshot rows read: {len(latest[2])}")
    return target


def _github(environ: Mapping[str, str]) -> Callable[[str], Any]:
    import urllib.request

    token = environ["GH_TOKEN"]

    def fetch(path: str) -> Any:
        request = urllib.request.Request(
            f"https://api.github.com/{path}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.load(response)

    return fetch


def export(objects: LocalObjects | S3Objects, since_s: float, out: Path) -> Path:
    """Write the rows of every flakes object written at or after a time to out/lab-flakes.jsonl, in path order."""
    rows = b"".join(body for _, body in _written(objects, since_s))
    out.mkdir(parents=True, exist_ok=True)
    target = out / NAME
    target.write_bytes(rows)
    return target


def declare(parser: argparse.ArgumentParser) -> None:
    """Declare the ci lab flakes arguments: the output folder, the window in hours and an optional objects folder."""
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--hours", type=_hours, default=WINDOW_HOURS)
    parser.add_argument("--objects", type=Path)
    parser.add_argument("--github-repository")
    parser.add_argument("--github-app", default="")


def command(arguments: argparse.Namespace, environ: Mapping[str, str], now_s: float) -> int:
    from botocore.exceptions import BotoCoreError, ClientError  # pyright: ignore[reportMissingTypeStubs]

    if getattr(arguments, "github_repository", None):
        try:
            target = checks_export(
                arguments.github_repository, arguments.github_app, now_s, arguments.out, _github(environ)
            )
        except (OSError, ValueError, KeyError, TypeError):
            sys.stderr.write("ci lab flakes: GitHub snapshot could not be read\n")
            return 1
    else:
        try:
            target = export(_store(arguments.objects, environ), now_s - arguments.hours * HOUR_S, arguments.out)
        except (OSError, ValueError, BotoCoreError, ClientError) as error:
            sys.stderr.write(f"ci lab flakes: {error}\n")
            return 1
    print(target)
    return 0


def _listed(objects: S3Objects, prefix: str) -> dict[str, float]:
    request = {"Bucket": objects.bucket, "Prefix": objects.prefix + prefix}
    found: dict[str, float] = {}
    for _ in range(PAGES):
        page = objects.client.list_objects_v2(**request)
        for item in page.get("Contents", ()):
            found[item["Key"].removeprefix(objects.prefix)] = item["LastModified"].timestamp()
        if not page.get("IsTruncated"):
            return found
        request["ContinuationToken"] = page["NextContinuationToken"]
    raise ArtifactError(f"listing {prefix} did not finish within {PAGES} pages")


def _hours(text: str) -> int:
    hours = int(text)
    if not 1 <= hours <= WINDOW_HOURS:
        raise argparse.ArgumentTypeError(f"{text} is not 1 to {WINDOW_HOURS} hours")
    return hours


def _store(root: Path | None, environ: Mapping[str, str]) -> LocalObjects | S3Objects:
    if root is not None:
        if not root.is_dir():
            raise NotADirectoryError(f"not a folder: {root}")
        return LocalObjects(root)
    from scripts.ci_lab.scheduler import storage

    try:
        return storage(environ)
    except KeyError as error:
        raise ValueError(f"missing setting {error.args[0]}") from error
