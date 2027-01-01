import argparse
import os
import resource
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from coverage import Coverage, CoverageData
from coverage.exceptions import NotPython

from tests.coverage_beside_red import judge, shard_files
from tests.coverage_grade import (
    Measurement,
    Result,
    Unmeasured,
    executed,
    grade,
    graded_modules,
    line_map,
    pair_moves,
)
from tests.coverage_history import dev_runs, git, renamed
from tests.coverage_summary import NAME as SUMMARY
from tests.coverage_summary import STATEMENTS, digest, statements
from tests.coverage_summary import executed as summarized

__all__ = [
    "Measurement",
    "Result",
    "Unmeasured",
    "executed",
    "grade",
    "graded_modules",
    "line_map",
    "main",
    "pair_moves",
    "report",
]


def report(result: Result, missed: dict[str, list[int]], covered: dict[str, int], base_covered: dict[str, int]) -> str:
    out = [f"Graded against the measured base {result.base}; a lost line carries its line number on that base."]
    for path, lines in sorted(result.lost.items()):
        out += [f"{path}:{line} ran on base {result.base} and no head test runs it" for line in lines]
    for path, lines in sorted(result.unstable.items()):
        out += [f"{path}:{line} lost, cleared: older dev runs missed it after covering it" for line in lines]
    for path, lines in sorted(result.unconfirmed.items()):
        out += [
            f"{path}:{line} unconfirmed: {count} measured history snapshots did not run it"
            for line, count in sorted(lines.items())
        ]
    for path in sorted(set(covered) | set(missed)):
        listed = ", ".join(str(line) for line in missed.get(path, [])) or "none"
        out.append(f"{path}: covered {covered.get(path, 0)} (base {base_covered.get(path, 0)}), missed {listed}")
    return "\n".join(out) + "\n"


def _missed(
    head: Path, lines: dict[str, set[int]], out: Path, workers: int = 1, summaries: dict[str, dict] | None = None
) -> dict[str, list[int]]:
    modules = graded_modules(head)
    found = {
        path: sorted(set(known["statements"]) - {known["first"].get(str(line), line) for line in lines.get(path, ())})
        for path, known in (summaries or {}).items()
        if (head / path).is_file() and digest((head / path).read_bytes()) == known["digest"]
    }
    rest = [path for path in modules if path not in found]
    if rest:
        combined = CoverageData(basename=str(out.resolve() / ".coverage"))
        combined.add_lines(lines)
        combined.write()
        chunks = [rest[index::workers] for index in range(workers)]
        if workers > 1:
            with ProcessPoolExecutor(max_workers=workers) as pool:
                parts = list(pool.map(_analysed, [combined.base_filename()] * workers, [head] * workers, chunks))
        else:
            parts = [_analysed(combined.base_filename(), head, rest)]
        found.update(item for part in parts for item in part.items())
    return {path: found[path] for path in modules}


def _head_statements(summaries: Path | None) -> dict[str, dict]:
    """The statement summaries the shards uploaded beside their executed lines summaries."""
    return statements(sorted(summaries.glob(f"executed-lines-3.12-*/{STATEMENTS}"))) if summaries else {}


def _analysed(data_file: str, head: Path, modules: list[str]) -> dict[str, list[int]]:
    coverage = Coverage(data_file=data_file, config_file=False)
    coverage.set_option("run:relative_files", True)
    coverage.load()
    cwd = Path.cwd()
    os.chdir(head)
    try:
        return {path: sorted(coverage.analysis2(path)[3]) for path in modules}
    finally:
        os.chdir(cwd)


def _cpus(limit: Path = Path("/sys/fs/cgroup/cpu.max")) -> int:
    """CPUs this process may use: its affinity, capped by the cgroup CPU quota."""
    cpus = len(os.sched_getaffinity(0))
    quota, _, period = limit.read_text().partition(" ") if limit.is_file() else ("max", "", "")
    return cpus if quota == "max" else max(1, min(cpus, -(-int(quota) // int(period))))


def _usage(stat: Path = Path("/sys/fs/cgroup/cpu.stat")) -> tuple[float, float]:
    """CPU seconds of this process and its reaped children, and the cgroup's throttled seconds."""
    own, children = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = own.ru_utime + own.ru_stime + children.ru_utime + children.ru_stime
    fields = dict(line.split() for line in stat.read_text().splitlines()) if stat.is_file() else {}
    return cpu, int(fields.get("throttled_usec", 0)) / 1e6


def _grade(
    args: argparse.Namespace, head_files: list[Path], scratch: Path, workers: int = 1
) -> tuple[dict, Measurement, Result]:
    missing = [str(f) for f in head_files if not f.is_file()]
    if missing:
        raise Unmeasured(f"head shard coverage missing: {', '.join(missing)}")
    head = summarized(head_files) if args.head_summaries else executed(head_files, workers)
    wanted = git("rev-parse", args.base, cwd=args.head).strip()
    if getattr(args, "base_baseline", None):
        runs = _cached_runs(args.head, wanted, args.base_baseline)
    else:
        runs = dev_runs(args.head, wanted, args.shards, scratch)
    base = next(runs, None)
    if base is None or base.commit != wanted:
        raise Unmeasured(f"no passed Tests run with coverage holds the base {wanted}")
    moved = renamed(args.head, wanted)
    changed_tests = {
        path
        for path in git(
            "diff", "--name-only", "--no-renames", wanted, "HEAD", "--", "tests", cwd=args.head
        ).splitlines()
        if path.endswith(".py")
    }
    result = grade(head, lambda path: _read(args.head / path), _chain(base, runs), moved, changed_tests=changed_tests)
    return head, base, result


def _chain(first: Measurement, rest):
    yield first
    yield from rest


def _cached_runs(repo: Path, commit: str, path: Path):
    from tests.coverage_baseline import read
    from tests.coverage_history import _show

    value = read(path, git("rev-parse", f"{commit}^{{tree}}", cwd=repo).strip())
    for index, snapshot in enumerate([value, *value["history"]]):
        revision = snapshot["commit"] if index else commit
        lines = {path: set(lines) for path, lines in snapshot["executed"].items()}
        if not lines:
            raise Unmeasured("baseline cache contains no measured lines")
        yield Measurement(revision, lines, _show(repo, revision))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="fail when the head stops running a line the base ran")
    parser.add_argument("--base", required=True, help="base revision")
    parser.add_argument("--head", type=Path, default=Path.cwd(), help="checkout of the head revision")
    parser.add_argument("--shards", type=int, required=True)
    head_input = parser.add_mutually_exclusive_group(required=True)
    head_input.add_argument("--head-shards", type=Path, help="downloaded coverage-3.12-N artifacts")
    head_input.add_argument("--head-summaries", type=Path, help="downloaded executed-lines-3.12-N artifacts")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--base-baseline", type=Path, help="exact base measurement restored from the Actions cache")
    parser.add_argument("--beside-red", type=Path, help="reports of a run with a red unit shard, which never passes")
    parser.add_argument("--base-record", type=Path, help="the base's per test record")
    args = parser.parse_args(argv)
    if args.beside_red and not (args.head_summaries and args.base_record):
        parser.error("--beside-red needs --head-summaries and --base-record")
    red, unjudged = [], []
    if args.head_summaries:
        head_files = [args.head_summaries / f"executed-lines-3.12-{n}" / SUMMARY for n in range(1, args.shards + 1)]
        if args.beside_red:
            red, found = shard_files(args.head_summaries, args.beside_red, args.shards)
            head_files = found or head_files
    else:
        head_files = [args.head_shards / f"coverage-3.12-{n}" / ".coverage" for n in range(1, args.shards + 1)]
        head_files += sorted(args.head_shards.glob("coverage-3.12-*/reused-coverage/.coverage"))
    args.out.mkdir(parents=True, exist_ok=True)
    workers = _cpus()
    started, (cpu, throttled) = time.monotonic(), _usage()
    with tempfile.TemporaryDirectory() as scratch:
        try:
            head, base, result = _grade(args, head_files, Path(scratch), workers)
            if args.beside_red:
                unjudged = judge(result, base, args.beside_red, args.base_record, args.shards, red)
            if os.environ.get("GITHUB_EVENT_NAME") == "merge_group":
                changed = set(git("diff", "--name-only", "--no-renames", "HEAD^", "HEAD", cwd=args.head).splitlines())
                result.lost = {path: lines for path, lines in result.lost.items() if path in changed}
        except (Unmeasured, subprocess.CalledProcessError, KeyError, ValueError, OSError, NotPython) as exc:
            print(f"::error::The coverage ratchet cannot grade: {exc}")
            return 1
    text = report(
        result,
        _missed(args.head, head, args.out, workers, _head_statements(args.head_summaries)),
        {path: len(lines) for path, lines in head.items()},
        {path: len(lines) for path, lines in base.executed.items()},
    )
    text += "".join(f"{line}\n" for line in unjudged)
    spent, held = _usage()
    print(
        f"Coverage grade took {time.monotonic() - started:.1f} s wall and {spent - cpu:.1f} CPU seconds"
        f" across its process tree on {workers} CPUs; the runner cgroup was throttled {held - throttled:.1f} s."
    )
    (args.out / "report.txt").write_text(text)
    print(text)
    lost = sum(len(lines) for lines in result.lost.values())
    if lost:
        print(
            f"::error::{lost} lines the base ran are no longer run by any head test; see the coverage-ratchet report."
        )
    if args.beside_red:
        shards = f"beside the red shards {', '.join(map(str, red))}"
        if lost:
            print(f"::warning::{len(unjudged)} lines are not judged {shards}; the coverage-ratchet report lists them.")
        else:
            print(f"::error::No lost line is proven {shards} and {len(unjudged)} lines are not judged.")
    return int(bool(lost or args.beside_red))


def _read(path: Path) -> str | None:
    return path.read_text() if path.is_file() else None


if __name__ == "__main__":
    sys.exit(main())
