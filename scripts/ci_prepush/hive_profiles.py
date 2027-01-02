import argparse
import json
import subprocess
from pathlib import Path
from typing import Any, cast

from scripts.ci_prepush import hive_pins

REPO = "the-cloud-clockwork/agentihooks-bundle"
CORE = "the-cloud-clockwork/antoncore"
MARKER = "HIVE_PROFILE_RECEIPT "


def needed(remote: str, landing: bool) -> bool:
    return landing and remote.lower().rstrip("/").removesuffix(".git").endswith("/agentihooks-bundle")


def matches(receipt: dict[str, Any], tree: str, inputs: dict[str, Any]) -> bool:
    hives = receipt.get("hives")
    if receipt.get("tree") != tree or not inputs or receipt.get("inputs") != inputs or not isinstance(hives, dict):
        return False
    if set(cast(dict[str, object], hives)) != set(inputs):
        return False
    return all(
        isinstance(images, list)
        and bool(cast(list[object], images))
        and all(isinstance(image, str) and bool(image) for image in cast(list[object], images))
        for images in cast(dict[str, object], hives).values()
    )


def command(root: Path, *args: str) -> str:
    return subprocess.run(args, cwd=root, capture_output=True, text=True, check=True, timeout=30).stdout.strip()


def runs_of(root: Path, tree: str) -> list[int]:
    """The newest full runs of this tree on any branch, without those of a fork and those that ended red."""
    listed = json.loads(command(root, "gh", "api", f"repos/{REPO}/actions/workflows/tests.yml/runs?per_page=100"))
    return [
        run["id"]
        for run in listed["workflow_runs"]
        if cast(dict[str, Any], run.get("head_commit") or {}).get("tree_id") == tree
        and cast(dict[str, Any], run.get("head_repository") or {}).get("full_name") == REPO
        and run.get("conclusion") in {None, "success"}
    ]


def request(branch: str, inputs: dict[str, Any], stale: tuple[int, int, dict[str, Any]] | None) -> str:
    if stale is None:
        return f"gh workflow run tests.yml --repo {REPO} --ref {branch}"
    run, job_id, previous = stale
    for name in sorted(previous.keys() | inputs.keys()):
        if previous.get(name) != inputs.get(name):
            before = json.dumps(previous.get(name, "added"), sort_keys=True)
            after = json.dumps(inputs.get(name, "removed"), sort_keys=True)
            print(f"Hive {name} moved: {before} -> {after}")
    return f"gh run rerun {run} --job {job_id} --repo {REPO}"


def verify(root: Path) -> bool:
    tree = command(root, "git", "rev-parse", "HEAD^{tree}")
    branch = command(root, "git", "branch", "--show-current")
    core = command(root, "gh", "api", f"repos/{CORE}/commits/main", "--jq", ".sha")
    inputs = hive_pins.current(root, core)
    stale: tuple[int, int, dict[str, Any]] | None = None
    for run in runs_of(root, tree):
        jobs = json.loads(command(root, "gh", "api", f"repos/{REPO}/actions/runs/{run}/jobs", "--paginate"))
        for job in jobs.get("jobs", []):
            if job.get("name") != "hive-profiles" or job.get("conclusion") != "success":
                continue
            logs = command(root, "gh", "api", f"repos/{REPO}/actions/jobs/{job['id']}/logs", "--allow-escape-sequences")
            for line in logs.splitlines():
                if MARKER not in line:
                    continue
                try:
                    receipt = json.loads(line.split(MARKER, 1)[1])
                except json.JSONDecodeError:
                    continue
                if not isinstance(receipt, dict):
                    continue
                receipt = cast(dict[str, Any], receipt)
                if matches(receipt, tree, inputs):
                    names = cast(dict[str, object], receipt["hives"])
                    print(f"Pinned hive profiles passed: {', '.join(sorted(names))}")
                    return True
                previous = receipt.get("inputs")
                if (
                    stale is None
                    and isinstance(previous, dict)
                    and matches(receipt, tree, cast(dict[str, Any], previous))
                ):
                    stale = (run, job["id"], cast(dict[str, Any], previous))
    refresh = request(branch, inputs, stale)
    print(
        f"Bundle landing refused: no successful hive-profiles receipt for this tree and current hive pins. Run {refresh}; read the named hive refusal if it fails."
    )
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    try:
        return 0 if verify(args.root) else 1
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Bundle landing refused: cannot verify pinned hive profile compatibility: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
