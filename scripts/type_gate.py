"""Strict type gate: basedpyright error totals per file may only shrink against the base's baseline."""

import argparse
import ast
import hashlib
import json
import math
import os
import resource
import subprocess
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from itertools import accumulate
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Any, TypeGuard

BASEDPYRIGHT_VERSION = "1.40.2"
BASELINE = Path("tests/TYPE_BASELINE.json")
DIRECT_IMPORTERS = "TYPE_GATE_DIRECT_IMPORTERS"
CONFIG = {
    "include": ["hooks", "scripts", "tests"],
    "pythonVersion": "3.12",
    "pythonPlatform": "Linux",
    "typeCheckingMode": "standard",
    "strict": ["hooks", "scripts"],
}
_BASEDPYRIGHT = (sys.executable, "-I", "-m", "basedpyright")
_HEAP_MB = 5120
_NODE_OPTIONS = f"--max-old-space-size={_HEAP_MB}"
_RUN = 200
_SECOND_COUNTS = 40
_SHOWN = 50
_WORKERS = 4
_WORKER_MB = 1280
_UNLIMITED = 1 << 60
_MEMORY_FILES = (("memory.max", "memory.current"), ("memory.limit_in_bytes", "memory.usage_in_bytes"))
_CGROUP = Path("/sys/fs/cgroup")
_SELF_CGROUP = Path("/proc/self/cgroup")
_PEAK_KIB = int(_HEAP_MB * 1024 * 0.9 / 1.05)


class GradeError(Exception):
    pass


def _basedpyright_version() -> str:
    """Return the installed basedpyright version, or an empty string when it is missing."""
    result = subprocess.run([*_BASEDPYRIGHT, "--version"], capture_output=True, text=True)
    return result.stdout.partition("\n")[0].strip().removeprefix("basedpyright ")


def config_errors(head: Path) -> list[str]:
    """Return an error when the head's basedpyright settings differ from the gate's."""
    settings = tomllib.loads((head / "pyproject.toml").read_text()).get("tool", {}).get("basedpyright")
    if settings == CONFIG:
        return []
    return [f"pyproject.toml [tool.basedpyright] is {settings!r}; the type gate grades only with {CONFIG!r}"]


def sources(head: Path) -> list[str]:
    """Return every checked source under the included folders, sorted so each run checks them in one order.

    basedpyright infers some types differently depending on which file it checks first, and the order it lists a
    folder in follows the filesystem, so an unsorted run can count other errors on another runner.
    """
    return sorted(
        path.relative_to(head).as_posix()
        for folder in CONFIG["include"]
        for path in (head / folder).rglob("*.py*")
        if path.suffix in (".py", ".pyi")
        and not any(part.startswith(".") or part == "__pycache__" for part in path.relative_to(head).parts)
    )


def runs(files: list[str]) -> list[list[str]]:
    """Split sorted sources into contiguous runs of at most two hundred files at borders their own paths decide.

    A longer list is cut before the source whose path hashes lowest, its first one aside, and each part again. A
    border follows a name and never the number of files, so an added or deleted source leaves the files before every
    other source as they were, unless its own path is such a border or its run grows past the limit.
    """
    if len(files) <= _RUN:
        return [files] if files else []
    cut = min(range(1, len(files)), key=lambda index: hashlib.sha256(files[index].encode()).digest())
    return [*runs(files[:cut]), *runs(files[cut:])]


def worker_count() -> int:
    override = os.environ.get("AGENTIHOOKS_TYPE_WORKERS")
    if override is not None:
        try:
            return max(1, min(_WORKERS, int(override)))
        except ValueError as exc:
            raise GradeError("AGENTIHOOKS_TYPE_WORKERS must be an integer") from exc
    try:
        cpus = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cpus = os.cpu_count() or 1
    try:
        load = os.getloadavg()[0]
    except (AttributeError, OSError):
        return 1
    left = memory_left_mb()
    by_memory = _WORKERS if left is None else left // _WORKER_MB
    return max(1, min(_WORKERS, math.floor(cpus - load), by_memory))


def memory_left_mb() -> int | None:
    """Megabytes the process's memory cgroups still allow: the least, over its own cgroup and every ancestor that sets a
    limit, of that limit less what is already charged there, the page cache of a tmpfs work folder included. None when
    no limit applies or none can be read."""
    left = [
        max(0, limit - used)
        for folder in _cgroup_folders()
        for limit_name, used_name in _MEMORY_FILES
        if (limit := _cgroup_number(folder / limit_name)) is not None
        and limit < _UNLIMITED
        and (used := _cgroup_number(folder / used_name)) is not None
    ]
    return min(left) // (1024 * 1024) if left else None


def _cgroup_folders() -> list[Path]:
    """The process's own memory cgroup folders, version two and version one, with every ancestor up to the root."""
    try:
        lines = _SELF_CGROUP.read_text().splitlines()
    except OSError:
        lines = []
    folders: list[Path] = []
    for line in lines:
        fields = line.split(":", 2)
        if len(fields) != 3:
            continue
        _, controllers, relative = fields
        if controllers == "":
            root = _CGROUP
        elif "memory" in controllers.split(","):
            root = _CGROUP / "memory"
        else:
            continue
        leaf = root / relative.lstrip("/")
        folders += [leaf, *(parent for parent in leaf.parents if parent.is_relative_to(root))]
    return [*folders, _CGROUP, _CGROUP / "memory"]


def _cgroup_number(path: Path) -> int | None:
    try:
        text = path.read_text().strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def measure(
    head: Path, files: list[str] | None = None, found: dict[str, list[dict[str, Any]]] | None = None
) -> dict[str, int]:
    """Count the type errors of the given sources, every source when None, each in its run of the head's sources, and
    keep each file's errors in `found` when it is given.

    basedpyright keeps the types it infers across the files of one process, so the files it checks before a source
    can change what it counts there, while the files after it cannot. A source is therefore counted in its run of the
    head's every source layout whichever sources are graded: each run holding a graded source is checked from its
    first source through its last graded one, up to four runs at a time according to CPU availability and load and
    to the memory the process's cgroup still allows, one process each. AGENTIHOOKS_TYPE_WORKERS overrides concurrency
    within one through four. An empty list measures nothing, and a path the head has no source for is refused. Each
    checker's Node heap is limited to 5120 MB. Once its heap use, plus the five percent it adds, passes ninety percent
    of that limit, 4388 MB, basedpyright empties its whole type cache at points garbage collection decides and can
    count other errors on another runner, so a measurement whose checker processes reached that line in resident
    memory, which bounds heap use from above, is refused.
    """
    every = sources(head)
    wanted = set(every if files is None else files)
    if unknown := sorted(wanted.difference(every)):
        raise GradeError(f"the head has no source {', '.join(unknown)} to measure")
    checks: list[list[str]] = []
    for run in runs(every):
        graded = [index for index, path in enumerate(run) if path in wanted]
        if graded:
            checks.append(run[: graded[-1] + 1])
    return _counted(head, checks, wanted, found)


def _counted(
    head: Path, checks: list[list[str]], wanted: set[str], found: dict[str, list[dict[str, Any]]] | None = None
) -> dict[str, int]:
    """Run one checker process per list of sources and count the errors of the wanted ones, keeping them in `found`."""
    if not checks:
        return {}
    with ThreadPoolExecutor(worker_count()) as pool:
        reports = list(pool.map(partial(_check, head), checks))
    root = head.resolve()
    counts: dict[str, int] = {}
    for diagnostics in reports:
        for diagnostic in diagnostics:
            if diagnostic["severity"] == "error":
                path = Path(diagnostic["file"]).resolve().relative_to(root).as_posix()
                if path in wanted:
                    counts[path] = counts.get(path, 0) + 1
                    if found is not None:
                        found.setdefault(path, []).append(diagnostic)
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    if peak >= _PEAK_KIB:
        raise GradeError(
            f"basedpyright peaked at {peak // 1024} MB of resident memory, at or past the {_PEAK_KIB // 1024} MB "
            "where it empties its type cache and can count other errors on another runner; "
            "lower the type gate's sources per run"
        )
    return dict(sorted(counts.items()))


def compared(
    head: Path, files: list[str], allowed: dict[str, int], found: dict[str, list[dict[str, Any]]] | None = None
) -> dict[str, int]:
    """Count the given sources for a grade against their allowed errors, reading no other source unless one is above.

    The sources are first checked on their own, two hundred to a process. One above its allowed errors is counted in its
    run of the head's every source layout, and once more alone, as `measure` and `settled` count it, so a source is
    refused only by the counts its record was written with. The errors of such a source are kept in `found`.
    """
    counts = _counted(head, [files[start : start + _RUN] for start in range(0, len(files), _RUN)], set(files))
    above = [path for path, count in counts.items() if count > allowed.get(path, 0)]
    if not above:
        return counts
    kept = {path: count for path, count in counts.items() if path not in above}
    return dict(sorted({**kept, **settled(head, measure(head, above, found), allowed, found)}.items()))


def settled(
    head: Path,
    counts: dict[str, int],
    allowed: dict[str, int],
    found: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, int]:
    """Count every source above its allowed errors once more, alone in its own process, and keep the lower count.

    A source read before another can make the checker count errors there that it does not count in the file alone. An
    error of the file itself shows in both counts, so it is still refused. With more than forty such sources none is
    counted again, so a tree broken in many files costs no second pass.
    """
    above = [path for path, count in counts.items() if count > allowed.get(path, 0)]
    if not above or len(above) > _SECOND_COUNTS:
        return counts
    root = head.resolve()
    with ThreadPoolExecutor(worker_count()) as pool:
        reports = list(pool.map(partial(_check, head), [[path] for path in above]))
    lower: dict[str, int] = {}
    for path, report in zip(above, reports, strict=True):
        errors = [
            item
            for item in report
            if item["severity"] == "error" and Path(item["file"]).resolve().relative_to(root).as_posix() == path
        ]
        if len(errors) < counts[path]:
            lower[path] = len(errors)
            if found is not None:
                found[path] = errors
    return {path: count for path, count in {**counts, **lower}.items() if count}


def _check(head: Path, files: list[str]) -> list[dict[str, Any]]:
    """Run one basedpyright process over the given sources and return the diagnostics it reports."""
    result = subprocess.run(
        [
            *_BASEDPYRIGHT,
            "--outputjson",
            "--project",
            str(head / "pyproject.toml"),
            "--pythonpath",
            sys.executable,
            *files,
        ],
        cwd=head,
        env={**os.environ, "NODE_OPTIONS": _NODE_OPTIONS},
        capture_output=True,
        text=True,
    )
    if result.returncode not in (0, 1):
        raise GradeError(f"basedpyright exited {result.returncode}: {result.stderr.strip() or result.stdout.strip()}")
    try:
        report = json.loads(result.stdout)
    except ValueError as exc:
        raise GradeError(f"basedpyright printed no report: {result.stderr.strip()}") from exc
    if not report["summary"]["filesAnalyzed"]:
        raise GradeError("basedpyright analysed no files")
    return report["generalDiagnostics"]


def load(tree: Path) -> dict[str, int] | None:
    """Read legacy counts and independently owned source records."""
    path = tree / BASELINE
    directory = tree / "tests/type-baseline"
    if not path.is_file() and not directory.is_dir():
        return None
    counts: dict[str, int] = json.loads(path.read_text()) if path.is_file() else {}
    for record in sorted(directory.rglob("*.json")):
        source = record.relative_to(directory).as_posix().removesuffix(".json")
        count = json.loads(record.read_text())
        if source in counts:
            raise ValueError(f"duplicate type baseline entry: {source}")
        if not source.endswith(".py") or type(count) is not int or count < 0:
            raise ValueError(f"invalid type count in {record}")
        counts[source] = count
    return counts


def _validate_baseline(head: Path, baseline: dict[str, int]) -> None:
    if missing := sorted(path for path in baseline if not (head / path).is_file()):
        raise GradeError(f"{BASELINE} names missing source files: {', '.join(missing)}")


def changed(base: Path, head: Path, paths: set[str]) -> set[str]:
    """Return the paths whose contents differ between the base and head trees."""
    return {path for path in paths if _contents(base / path) != _contents(head / path)}


def _contents(path: Path) -> bytes | None:
    """Return a file's bytes, or None when it does not exist."""
    return path.read_bytes() if path.is_file() else None


def module_name(path: str) -> str:
    """Return the dotted module a source path defines, its package for an __init__ file."""
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def imported(path: str, source: bytes) -> set[str]:
    """Return every module a source imports, each enclosing package included, with relative imports resolved."""
    package = module_name(path).split(".")
    if PurePosixPath(path).stem != "__init__":
        package.pop()
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = package[: len(package) - node.level + 1] if node.level else []
            target = ".".join([*prefix, *([node.module] if node.module else [])])
            names.add(target)
            names.update(f"{target}.{alias.name}" for alias in node.names)
    return {prefix for name in names for prefix in accumulate(name.split("."), lambda left, right: f"{left}.{right}")}


def _mapping(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _import_records(cache: Path, parser: str) -> dict[str, object]:
    try:
        record: object = json.loads(cache.read_text())
    except (OSError, ValueError):
        return {}
    if not (_mapping(record) and record.get("parser") == parser):
        return {}
    sources = record.get("sources")
    return sources if _mapping(sources) else {}


def _save_imports(cache: Path, record: dict[str, Any]) -> None:
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=cache.parent) as directory:
            temporary = Path(directory) / cache.name
            temporary.write_text(json.dumps(record))
            temporary.replace(cache)
    except OSError:
        pass


def _parsed_imports(head: Path, files: list[str]) -> dict[str, set[str]]:
    folder = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    cache = folder / "agentihooks" / "type-imports" / "imports.json"
    parser = hashlib.sha256(Path(__file__).read_bytes() + sys.version.encode()).hexdigest()
    records = _import_records(cache, parser)
    current: dict[str, str] = {}
    imports: dict[str, set[str]] = {}
    for path in files:
        source = (head / path).read_bytes()
        digest = hashlib.sha256(source).hexdigest()
        entry = records.get(path)
        fields: list[str] = entry.split("\0") if isinstance(entry, str) else []
        names: set[str]
        if fields[:1] == [digest]:
            names = set(fields[1:])
        else:
            try:
                names = imported(path, source)
            except SyntaxError:
                names = set()
        imports[path] = names
        current[path] = "\0".join([digest, *sorted(names)])
    if current != records:
        _save_imports(cache, {"parser": parser, "sources": current})
    return imports


def importers(head: Path, files: list[str], modules: set[str], transitive: bool = True) -> set[str]:
    """Return every source that imports one of the modules, directly or, when transitive, through another source."""
    imports = _parsed_imports(head, files)
    found: set[str] = set()
    frontier = modules
    for _ in files:
        reached = {path for path, names in imports.items() if path not in found and names & frontier}
        found |= reached
        if not transitive:
            break
        frontier = {module_name(path) for path in reached}
    return found


def graded(base: Path, head: Path, transitive: bool) -> set[str]:
    """Return the sources the gate grades for growth: changed ones and the sources that import them.

    Importers are followed through other sources when transitive, else only the direct ones are kept.
    """
    files = sources(head)
    touched = changed(base, head, set(files) | set(sources(base)))
    return touched | importers(head, files, {module_name(path) for path in touched}, transitive)


def edited(base_baseline: dict[str, int], recorded: dict[str, int]) -> set[str]:
    """Return the baseline entries whose count the head's baseline changes against the base's."""
    return {path for path in set(base_baseline) | set(recorded) if base_baseline.get(path, 0) != recorded.get(path, 0)}


def write(head: Path, counts: dict[str, int] | None = None) -> None:
    """Record counts, every source's measurement when None, while preserving each source's existing owner."""
    counts = measure(head) if counts is None else counts
    directory = head / "tests/type-baseline"
    if not directory.is_dir():
        (head / BASELINE).write_text(json.dumps(counts, indent=2) + "\n")
        return
    path = head / BASELINE
    legacy: dict[str, int] = json.loads(path.read_text()) if path.is_file() else {}
    owned = set(legacy)
    refreshed = {source: counts[source] for source in legacy if source in counts}
    if refreshed != legacy:
        path.write_text(json.dumps(refreshed, indent=2) + "\n")
    for record in directory.rglob("*.json"):
        source = record.relative_to(directory).as_posix().removesuffix(".json")
        if source not in counts or source in owned:
            record.unlink()
    for source, count in counts.items():
        if source in owned:
            continue
        record = directory / f"{source}.json"
        text = json.dumps(count) + "\n"
        if not record.is_file() or record.read_text() != text:
            record.parent.mkdir(parents=True, exist_ok=True)
            record.write_text(text)


def write_scoped(base: Path, head: Path) -> list[str]:
    """Rewrite the entries the pull request type gate grades.

    Those are the sources the head changes against the base, their direct importers and every entry the head's
    baseline edits against the base's. Each is counted in its run of the head's every source layout, as the full
    refresh counts it, and recorded at the lower of that count and the base's entry, so no entry grows; one the head
    no longer has loses its entry, and every other entry keeps its bytes, save the trailing comma of an entry that
    becomes the shared baseline's last line. Returns the growth of every refreshed source past the base's entry.
    """
    allowed, recorded = load(base), load(head)
    if allowed is None or recorded is None:
        raise GradeError(f"a scoped refresh needs {BASELINE} in the base and the head")
    every = sources(head)
    scope = graded(base, head, transitive=False)
    scope |= edited(allowed, recorded)
    counts = settled(head, measure(head, [path for path in every if path in scope]), allowed)
    floors = {path: min(count, allowed.get(path, 0)) for path, count in counts.items()}
    kept = {path: count for path, count in recorded.items() if path not in scope}
    write(head, dict(sorted({**kept, **{path: count for path, count in floors.items() if count}}.items())))
    return _growth(allowed, counts, None)


def _write(base: Path | None, head: Path) -> int:
    """Refresh the whole baseline without a base, else only the entries the pull request type gate grades."""
    if base is None:
        write(head)
        return 0
    errors = write_scoped(base, head)
    for error in errors:
        print(f"::error::{error}")
    return 1 if errors else 0


def _grown(base: dict[str, int], head: dict[str, int], touched: set[str] | None) -> list[str]:
    """Return every file whose errors grew against the base, on every file when touched is None."""
    return [path for path, count in head.items() if count > base.get(path, 0) and (touched is None or path in touched)]


def _growth(base: dict[str, int], head: dict[str, int], touched: set[str] | None) -> list[str]:
    """Return the refusal of every file whose errors grew against the base."""
    return [
        f"{path} has {head[path]} type errors, more than the {base.get(path, 0)} the base allows"
        for path in _grown(base, head, touched)
    ]


def grade(
    base: dict[str, int], head: dict[str, int], recorded: dict[str, int] | None, touched: set[str] | None = None
) -> list[str]:
    """Return every changed file whose errors grew against the base, a head above its baseline, or a raised baseline.

    A head below its baseline passes without a rewrite, so fixing errors never forces a baseline edit that
    conflicts with other pull requests.

    Growth and drift are graded on ``touched``, the files the head changes and their importers, drift also on any
    baseline entry it edits; with ``touched`` None, on every file. An untouched file keeps the
    count the base recorded until a change to it, or a baseline refresh from the gate's own measurement, rewrites it, so one merge order cannot turn every later head red.
    A drift error names the scoped refresh when both baselines exist, else the full refresh.
    """
    errors = _growth(base, head, touched)
    refresh = (
        "scripts.type_gate --write" if touched is None or recorded is None else "scripts.ci_prepush --refresh-types"
    )
    recorded = recorded or {}
    errors += [
        f"{BASELINE} records {recorded.get(path, 0)} type errors in {path}, the head has {head.get(path, 0)}; "
        f"run python -m {refresh}"
        for path in sorted(set(recorded) | set(head))
        if (
            head.get(path, 0) > recorded.get(path, 0)
            or recorded.get(path, 0) > max(base.get(path, 0), head.get(path, 0))
            or (touched is None and recorded.get(path, 0) != head.get(path, 0))
        )
        and (touched is None or path in touched or recorded.get(path, 0) != base.get(path, 0))
    ]
    return errors


def build_parser() -> argparse.ArgumentParser:
    """Return the command line parser for the gate."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", type=Path)
    parser.add_argument("--head", type=Path, default=Path.cwd())
    parser.add_argument("--measured", type=Path)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--tree", action="store_true")
    return parser


def _report(head: dict[str, int], base: dict[str, int], errors: list[str]) -> int:
    """Print the gate's summary line and every error, then return its exit code."""
    print(f"{sum(head.values())} type errors in {len(head)} files, {sum(base.values())} allowed, {len(errors)} errors")
    for error in errors:
        print(f"::error::{error}")
    return 1 if errors else 0


def _print_new(base: Path, head: Path, refused: dict[str, list[dict[str, Any]]]) -> None:
    """Print the checker's message and line of at most fifty errors of each refused file, those on a line the base's
    file does not hold first, and how many are left out."""
    for path, errors in refused.items():
        known = set((_contents(base / path) or b"").split(b"\n"))
        lines = (_contents(head / path) or b"").split(b"\n")
        placed = [(error["range"]["start"]["line"], error["message"]) for error in errors]
        placed.sort(key=lambda item: known.issuperset(lines[item[0] : item[0] + 1]))
        for line, message in placed[:_SHOWN]:
            print(f"{path}:{line + 1}: {message}")
        if len(placed) > _SHOWN:
            print(
                f"{path}: {len(placed) - _SHOWN} more errors not shown; "
                "those on lines the base does not hold come first"
            )


def _grade_tree(head: Path) -> int:
    """Measure every graded source of the whole tree, grade it against its own committed baseline and print each error
    of a file above it.

    A tree with no committed baseline allows no error in any file: every path defaults to zero allowed, so any
    measured error is growth.
    """
    base = load(head) or {}
    _validate_baseline(head, base)
    found: dict[str, list[dict[str, Any]]] = {}
    counts = settled(head, measure(head, found=found), base, found)
    for path, errors in sorted(found.items()):
        if counts.get(path, 0) > base.get(path, 0):
            for error in errors:
                print(f"{path}:{error['range']['start']['line'] + 1}: {error['message']}")
    return _report(counts, base, _growth(base, counts, None))


def main(argv: list[str] | None = None) -> int:
    """Grade the head against the base, the whole tree with --tree, or record the head's baseline with --write.

    With --base, --write records only the entries the pull request type gate grades.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    if not (args.write or args.tree or args.base):
        parser.error("grading needs --base")
    if (version := _basedpyright_version()) != BASEDPYRIGHT_VERSION:
        print(f"::error::The type gate needs basedpyright {BASEDPYRIGHT_VERSION}, found {version or 'none'}.")
        return 1
    try:
        if errors := config_errors(args.head):
            print(f"::error::{errors[0]}")
            return 1
        if args.write:
            return _write(args.base, args.head)
        if args.tree:
            return _grade_tree(args.head)
        recorded = load(args.head)
        _validate_baseline(args.head, recorded or {})
        base = load(args.base)
        touched = checked = None
        if base is not None:
            touched = graded(args.base, args.head, os.environ.get(DIRECT_IMPORTERS) != "1")
            checked = touched | edited(base, recorded or {})
        held = recorded or {}
        found: dict[str, list[dict[str, Any]]] = {}
        allowed = held if base is None else {path: min(count, held.get(path, 0)) for path, count in base.items()}
        if checked is None:
            head = settled(args.head, measure(args.head, found=found), allowed, found)
        else:
            head = compared(args.head, [path for path in sources(args.head) if path in checked], allowed, found)
    except (GradeError, ValueError, KeyError, OSError) as exc:
        print(f"::error::{exc}")
        return 1
    if args.measured:
        kept = {path: count for path, count in (recorded or {}).items() if checked is not None and path not in checked}
        args.measured.parent.mkdir(parents=True, exist_ok=True)
        args.measured.write_text(json.dumps(dict(sorted({**kept, **head}.items())), indent=2) + "\n")
    if base is None:
        print(f"::notice::The base carries no {BASELINE}; this head introduces it.")
        base = recorded or {}
    errors = grade(base, head, recorded, touched)
    _print_new(args.base, args.head, {path: found.get(path, []) for path in _grown(base, head, touched)})
    return _report(head, base, errors)


if __name__ == "__main__":
    raise SystemExit(main())
