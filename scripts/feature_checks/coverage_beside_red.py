"""Live check that the installed coverage ratchet names a proven lost line beside a red unit shard and never passes, asked
of a two shard sample whose second shard is red."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 30
MODULE = "hooks/sample.py"
LINES = ["one = 1", "two = 2", "three = 3"]
GREEN, RED, GONE = (f"tests/test_sample.py::test_{name}" for name in ("green", "red", "gone"))


def _git(repo: Path, *args: str) -> str:
    who = ["-c", "user.name=check", "-c", "user.email=check@localhost"]
    command = ["git", "-C", str(repo), *who, *args]
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=SECONDS).stdout.strip()


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, separators=(",", ":")))


def _graded(folder: Path, root: Path) -> tuple[int, list[str]]:
    """The exit code and report of the ratchet at the root: the base ran three lines, the head's green shard one."""
    repo, reports = folder / "repo", folder / "reports"
    (repo / "hooks").mkdir(parents=True)
    (repo / MODULE).write_text("\n".join(LINES) + "\n")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "sample")
    base, tree = _git(repo, "rev-parse", "HEAD"), _git(repo, "rev-parse", "HEAD^{tree}")
    _write(folder / "baseline.json", {"commit": base, "tree": tree, "executed": {MODULE: [1, 2, 3]}, "history": []})
    _write(folder / "summaries/executed-lines-3.12-1/executed-lines.json", {".coverage": {MODULE: [1]}})
    _write(reports / "durations-3.12-1/durations.json", {GREEN: 0.1})
    _write(reports / "durations-3.12-2/durations.json", {RED: 0.1})
    spans = [[MODULE, [line]] for line in (1, 2, 3)]
    _write(folder / "packed.json", {"commit": base, "lines": {GREEN: [0], GONE: [1], RED: [2]}, "spans": spans})
    options: dict[str, object] = {
        "--base": base,
        "--head": repo,
        "--shards": 2,
        "--head-summaries": folder / "summaries",
        "--out": folder / "out",
        "--base-baseline": folder / "baseline.json",
        "--beside-red": reports,
        "--base-record": folder / "packed.json",
    }
    words = [str(word) for pair in options.items() for word in pair]
    command = [sys.executable, "-m", "tests.coverage_ratchet", *words]
    done = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=SECONDS)
    return done.returncode, (folder / "out/report.txt").read_text().splitlines()


def named(root: Path = ROOT) -> bool:
    """Whether the line of a deleted test is named, the line of the red shard's test is not judged, and the end is red."""
    from scripts.swarm.lab_start_check import CannotTell

    if importlib.util.find_spec("coverage") is None or not (root / "tests/coverage_ratchet.py").is_file():
        raise CannotTell("this session's Python has no coverage package or its install carries no tests folder")
    with TemporaryDirectory() as folder:
        code, report = _graded(Path(folder), root)
    lost = [line for line in report if "no head test runs it" in line]
    waiting = [line for line in report if "not judged" in line]
    return (
        code == 1
        and [line.split(" ")[0] for line in lost] == [f"{MODULE}:2"]
        and [line.split(" ")[0] for line in waiting] == [f"{MODULE}:3"]
    )
