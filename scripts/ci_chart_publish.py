"""Publish the CI platform charts, every folder of deploy/helm that starts with PREFIX, under one version.

A push to dev that changes them publishes 0.1.0-dev.TIME from the newest dev commit that holds the push and has a green
short set. The push's own short set is no measure, since the next push often cuts it off, and a repair may come later.
The release job of the hive image publishes the charts of its own commit under the release number."""

import argparse
import os
import subprocess
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scripts.ci_gate_dispatch import contains, graded, short_runs

SOURCE = "deploy/helm"
PREFIX = "agentihooks-ci-"
CHECKSUMS = "deps.sha256"
REGISTRY = "oci://ghcr.io/the-cloud-clockwork/charts"
CLOCK = "%Y%m%d%H%M%S"
PAUSE = timedelta(minutes=2)
LIMIT = timedelta(minutes=100)
TIMEOUT_S = 120


def _run(*command: str, cwd: Path | None = None) -> None:
    subprocess.run(command, cwd=cwd, check=True, stdout=subprocess.DEVNULL, timeout=TIMEOUT_S)


def newest_green(repository: str, commit: str) -> str | None:
    """The newest dev commit that holds the given one and has a green short set."""
    _run("git", "fetch", "--quiet", "--no-tags", "--filter=tree:0", "origin", "dev")
    for run in short_runs(repository):
        head = str(run["head_sha"])
        if contains(head, commit) and graded(repository, head):
            return head
    return None


def wait_for_green(repository: str, commit: str, now: Callable[[], datetime], sleep: Callable[[float], None]) -> str:
    end = now() + LIMIT
    while now() < end:
        if found := newest_green(repository, commit):
            return found
        sleep(PAUSE.total_seconds())
    raise SystemExit(f"No dev commit that holds {commit} had a green short set within {LIMIT}")


def package(chart: Path, commit: str, version: str, app_version: str, destination: Path) -> Path:
    """Check the charts it brings along, pack it, name its commit in it and render the pack with every example."""
    if (chart / CHECKSUMS).is_file():
        _run("sha256sum", "-c", CHECKSUMS, cwd=chart)
    with (chart / "Chart.yaml").open("a") as output:
        output.write(f'annotations:\n  agentihooks/commit: "{commit}"\n')
    _run("helm", "package", str(chart), "--version", version, "--app-version", app_version, "-d", str(destination))
    [archive] = destination.glob("*.tgz")
    for example in sorted((chart / "examples").glob("*.yaml")):
        _run("helm", "template", "example", str(archive), "-f", str(example))
    return archive


def publish(commit: str, version: str, app_version: str) -> list[str]:
    """Push every chart as the commit holds it, and none when one of them does not pack or render."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        _run("git", "archive", "--output", str(root / "charts.tar"), commit, SOURCE)
        _run("tar", "-xf", str(root / "charts.tar"), "-C", folder)
        charts = sorted((root / SOURCE).glob(f"{PREFIX}*"))
        archives = [package(chart, commit, version, app_version, root / chart.name) for chart in charts]
        for archive in archives:
            _run("helm", "push", str(archive), REGISTRY)
        return [archive.name for archive in archives]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--commit", required=True)
    parser.add_argument("--release", default="", help="the release tag; empty publishes a dev version")
    args = parser.parse_args(argv)
    commit = str(args.commit)
    version = app_version = str(args.release).removeprefix("v")
    if not version:
        commit = wait_for_green(os.environ["GITHUB_REPOSITORY"], commit, lambda: datetime.now(UTC), time.sleep)
        version, app_version = f"0.1.0-dev.{datetime.now(UTC).strftime(CLOCK)}", "dev"
    text = f"Published {', '.join(publish(commit, version, app_version))} from {commit}"
    print(text)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a") as output:
            output.write(f"{text}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
