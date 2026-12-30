import argparse
import json
import subprocess
from pathlib import Path
from typing import Any

REPO = "the-cloud-clockwork/agentihooks-bundle"
CORE = "the-cloud-clockwork/antoncore"
MARKER = "HIVE_PROFILE_RECEIPT "


def needed(remote: str, landing: bool) -> bool:
    return landing and remote.lower().rstrip("/").removesuffix(".git").endswith("/agentihooks-bundle")


def matches(receipt: dict[str, Any], tree: str, core: str) -> bool:
    hives = receipt.get("hives")
    return (
        receipt.get("tree") == tree
        and receipt.get("antoncore") == core
        and isinstance(hives, dict)
        and bool(hives)
        and all(
            isinstance(images, list) and images and all(isinstance(image, str) and image for image in images)
            for images in hives.values()
        )
    )


def command(root: Path, *args: str) -> str:
    return subprocess.run(args, cwd=root, capture_output=True, text=True, check=True, timeout=30).stdout.strip()


def verify(root: Path) -> bool:
    tree = command(root, "git", "rev-parse", "HEAD^{tree}")
    branch = command(root, "git", "branch", "--show-current")
    core = command(root, "gh", "api", f"repos/{CORE}/commits/main", "--jq", ".sha")
    runs = json.loads(
        command(
            root,
            "gh",
            "run",
            "list",
            "--repo",
            REPO,
            "--workflow",
            "tests.yml",
            "--branch",
            branch,
            "--limit",
            "10",
            "--json",
            "databaseId",
        )
    )
    for run in runs:
        jobs = json.loads(
            command(root, "gh", "api", f"repos/{REPO}/actions/runs/{run['databaseId']}/jobs", "--paginate")
        )
        for job in jobs.get("jobs", []):
            if job.get("name") != "hive-profiles" or job.get("conclusion") != "success":
                continue
            logs = command(root, "gh", "api", f"repos/{REPO}/actions/jobs/{job['id']}/logs")
            for line in logs.splitlines():
                if MARKER not in line:
                    continue
                try:
                    receipt = json.loads(line.split(MARKER, 1)[1])
                except json.JSONDecodeError:
                    continue
                if isinstance(receipt, dict) and matches(receipt, tree, core):
                    print(f"Pinned hive profiles passed: {', '.join(sorted(receipt['hives']))}")
                    return True
    print(
        f"Bundle landing refused: no successful hive-profiles receipt for this tree and current hive pins. Run gh workflow run tests.yml --repo {REPO} --ref {branch}; read the named hive refusal and roll that hive first."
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
