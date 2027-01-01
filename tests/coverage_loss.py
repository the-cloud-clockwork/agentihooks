from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from coverage.exceptions import NotPython

from scripts.ci_gate_dispatch import gate_base
from tests.coverage_grade import GRADED, Measurement, Result, Unmeasured
from tests.coverage_history import git

SHARDS = 20


def _grade(
    args: argparse.Namespace, head_files: list[Path], scratch: Path
) -> tuple[dict[str, set[int]], Measurement, Result]:
    from tests import coverage_ratchet

    canonical_grade = cast(
        Callable[[argparse.Namespace, list[Path], Path], tuple[dict[str, set[int]], Measurement, Result]],
        getattr(coverage_ratchet, "_grade"),
    )
    return canonical_grade(args, head_files, scratch)


def changed_files(root: Path, before: str, landing: str) -> set[str]:
    return {
        path
        for path in git(
            "diff", "--name-only", "--no-renames", "--diff-filter=ACMRT", before, landing, cwd=root
        ).splitlines()
        if path.startswith(GRADED) and path.endswith(".py")
    }


def measurements(folder: Path, head: str, shards: int) -> list[Path]:
    summaries = [folder / f"coverage-loss-head-{n}" / "executed-lines.json" for n in range(1, shards + 1)]
    for shard, summary in enumerate(summaries, 1):
        try:
            receipt = json.loads((summary.parent / "measurement.json").read_text())
            if receipt != {"head": head, "shard": shard, "shards": shards, "complete": True}:
                raise Unmeasured(f"head shard {shard} has no complete measurement of {head}")
            if not summary.is_file():
                raise Unmeasured(f"head shard {shard} coverage missing")
        except (OSError, ValueError) as error:
            raise Unmeasured(f"head shard {shard} not measured: {error}") from error
    return summaries


def not_judged(paths: set[str], reason: str) -> str:
    return "".join(f"{path}: not judged: {reason}\n" for path in sorted(paths)) or f"Not judged: {reason}\n"


def judge(args: argparse.Namespace, summaries: list[Path], paths: set[str]) -> str:
    from tests.coverage_ratchet import report

    if not paths:
        return "The landing changed no Python file under the gate's graded trees.\n"
    try:
        with tempfile.TemporaryDirectory() as scratch:
            head, base, result = _grade(args, summaries, Path(scratch))
        scoped = Result(
            result.base,
            {path: lines for path, lines in result.lost.items() if path in paths},
            {path: lines for path, lines in result.unstable.items() if path in paths},
            {path: lines for path, lines in result.unconfirmed.items() if path in paths},
        )
        text = report(
            scoped,
            {},
            {path: len(head.get(path, set())) for path in paths},
            {path: len(base.executed.get(path, set())) for path in paths},
        )
        if not scoped.lost:
            text += "The gate's grader named no lost line in the landing's files.\n"
        return text
    except (Unmeasured, OSError, ValueError, KeyError, subprocess.CalledProcessError, NotPython) as error:
        return not_judged(paths, str(error))


def baseline(repository: str, base: str, destination: Path) -> None:
    for page in range(1, 6):
        artifacts = json.loads(
            subprocess.check_output(
                ["gh", "api", f"repos/{repository}/actions/artifacts?name=coverage-baseline&per_page=100&page={page}"]
            )
        )["artifacts"]
        for artifact in artifacts:
            run = artifact.get("workflow_run", {})
            if artifact["expired"] or run.get("head_branch") != "dev" or run.get("head_sha") != base:
                continue
            data = subprocess.check_output(["gh", "api", f"repos/{repository}/actions/artifacts/{artifact['id']}/zip"])
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                destination.write_bytes(archive.read("baseline.json"))
            return
        if len(artifacts) < 100:
            break
    raise Unmeasured(f"the gate's measured base {base} has no retained coverage baseline")


def head_legs(root: Path, durations: dict[str, float]) -> list[dict[str, Any]]:
    import math

    from scripts.ci_proof_legs import covers, docker_tests
    from scripts.ci_select import UNKNOWN_SECONDS, legs_for
    from tests.shards import discover_test_files

    files = set(discover_test_files(root))
    docker = set(docker_tests(root, sorted(files)))
    by_file: dict[str, list[tuple[str, float]]] = {}
    for node, seconds in durations.items():
        by_file.setdefault(node.partition("::")[0], []).append((node, seconds))
    result: list[dict[str, Any]] = []
    for pool, selected in (("batch", files - docker), ("standard", docker)):
        if not selected:
            continue
        for paths in legs_for(root, selected, durations, 128):
            seconds = sum(
                sum(value for node, value in by_file.get(path.partition("::")[0], []) if covers(path, node))
                or UNKNOWN_SECONDS
                for path in paths
            )
            result.append(
                {
                    "leg": len(result) + 1,
                    "paths": paths,
                    "pool": pool,
                    "seconds": seconds,
                    "minutes": max(20, math.ceil(2 * seconds / 60) + 5),
                }
            )
    return result


def plan(root: Path, landing: str, before: str, repository: str, out: Path) -> dict[str, Any]:
    value: dict[str, Any] = {"head": git("rev-parse", "HEAD", cwd=root).strip(), "paths": [], "reason": ""}
    try:
        landing = git("rev-parse", "--verify", "--end-of-options", f"{landing}^{{commit}}", cwd=root).strip()
        git("merge-base", "--is-ancestor", landing, "HEAD", cwd=root)
        before = before if before and before != "origin/dev" else f"{landing}^"
        value["paths"] = sorted(changed_files(root, before, landing))
        value["landing"] = landing
        value["base"] = gate_base(repository, value["head"])
        baseline(repository, value["base"], out / "baseline.json")
        from tests.dev_durations import adopt

        folder = Path.home() / "dev-durations"
        durations = (
            adopt(folder, "3.12")
            if (folder / ".test_durations").is_file()
            else json.loads((root / ".test_durations").read_text())
        )
        value["legs"] = head_legs(root, durations)
        value["shards"] = len(value["legs"])
    except (
        Unmeasured,
        OSError,
        ValueError,
        KeyError,
        subprocess.CalledProcessError,
        zipfile.BadZipFile,
        SystemExit,
    ) as error:
        value["reason"] = str(error)
    (out / "plan.json").write_text(json.dumps(value))
    return value


def warning(text: str, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.txt").write_text(text)
    print(text)
    for line in text.splitlines():
        if "ran on base" in line or "not judged" in line.lower():
            escaped = line.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            print(f"::warning title=Coverage loss proof::{escaped}")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a") as output:
            output.write(
                f"### Coverage loss proof\n\nWarning only; holds no landing or release.\n\n```text\n{text}```\n"
            )


def select_part(root: Path, folder: Path, shard: int) -> None:
    saved = json.loads((folder / "plan.json").read_text())
    if saved["head"] != git("rev-parse", "HEAD", cwd=root).strip():
        raise Unmeasured("the test checkout differs from the planned head")
    leg = saved["legs"][shard - 1]
    if (
        leg["leg"] != shard
        or not leg["paths"]
        or any(not (root / path.partition("::")[0]).is_file() for path in leg["paths"])
    ):
        raise Unmeasured("the planned test selection is missing")
    with Path(os.environ["GITHUB_ENV"]).open("a") as stream:
        stream.write(f"TEST_PATHS={' '.join(leg['paths'])}\n")


def stamp(root: Path, shard: int, plan: Path | None, out: Path) -> None:
    saved = json.loads(plan.read_text()) if plan else {}
    shards = saved.get("shards", SHARDS)
    head = git("rev-parse", "HEAD", cwd=root).strip()
    if plan and (saved["head"] != head or len(saved["legs"]) != shards or not 1 <= shard <= shards):
        raise Unmeasured("the completed part differs from the planned head or partition")
    value = {"head": head, "shard": shard, "shards": shards, "complete": True}
    (out / "measurement.json").write_text(json.dumps(value))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="warn about lost lines in the files a landing changed")
    parser.add_argument("mode", choices=("plan", "select", "stamp", "report"))
    parser.add_argument("--head", type=Path, default=Path.cwd())
    parser.add_argument("--landing", default="HEAD")
    parser.add_argument("--before", default="")
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--summaries", type=Path)
    parser.add_argument("--shard", type=int, default=1)
    parser.add_argument("--plan", type=Path)
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    if args.mode == "select":
        select_part(args.head, args.out, args.shard)
    elif args.mode == "stamp":
        stamp(args.head, args.shard, args.plan, args.out)
    elif args.mode == "plan":
        value = plan(args.head, args.landing, args.before, args.repository, args.out)
        selected = not value["reason"] and bool(value["paths"])
        outputs = {
            "scope": "selected" if selected else "none",
            "matrix": json.dumps(
                {
                    pool: {"include": [{"leg": leg["leg"]} for leg in value.get("legs", []) if leg["pool"] == pool]}
                    for pool in ("batch", "standard")
                }
            ),
        }
        if output := os.environ.get("GITHUB_OUTPUT"):
            with Path(output).open("a") as stream:
                stream.write("".join(f"{key}={item}\n" for key, item in outputs.items()))
        if value["reason"]:
            warning(not_judged(set(value["paths"]), value["reason"]), args.out)
    else:
        saved = cast(dict[str, Any], {})
        try:
            saved = json.loads((args.out / "plan.json").read_text())
            paths = set(saved["paths"])
            if saved["reason"]:
                text = not_judged(paths, saved["reason"])
            elif not paths:
                text = "The landing changed no Python file under the gate's graded trees.\n"
            else:
                if args.summaries is None:
                    raise Unmeasured("head summaries were not provided")
                grading = argparse.Namespace(
                    base=saved["base"],
                    base_baseline=args.out / "baseline.json",
                    head_summaries=args.summaries,
                    head=args.head,
                )
                files = measurements(args.summaries, saved["head"], saved.get("shards", SHARDS))
                if git("rev-parse", "HEAD", cwd=args.head).strip() != saved["head"]:
                    raise Unmeasured("the report checkout differs from the measured head")
                text = judge(grading, files, paths)
        except (Unmeasured, OSError, ValueError, KeyError) as error:
            text = not_judged(set(saved.get("paths", [])), str(error))
        warning(text, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
