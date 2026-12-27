import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.swarm.lab_start_check import CannotTell

ROOT = Path(__file__).resolve().parents[2]
MODULE = "hooks/sample.py"
SECONDS = 30


def _git(repo: Path, *args: str) -> str:
    command = ["git", "-C", str(repo), "-c", "user.name=check", "-c", "user.email=check@localhost"]
    return subprocess.run(
        [*command, "-c", "commit.gpgsign=false", *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=SECONDS,
    ).stdout.strip()


def _write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def named(root: Path = ROOT) -> bool:
    if importlib.util.find_spec("coverage") is None or not (root / "tests/coverage_loss.py").is_file():
        raise CannotTell("this session's Python has no coverage package or its install carries no coverage helper")
    with TemporaryDirectory() as folder:
        fixture = Path(folder)
        repo, out, summaries = fixture / "repo", fixture / "out", fixture / "summaries"
        (repo / "hooks").mkdir(parents=True)
        (repo / MODULE).write_text("one = 1\ntwo = 2\n")
        _git(repo, "init", "-q", "--initial-branch=check")
        _git(repo, "add", "hooks")
        _git(repo, "commit", "-qm", "sample")
        head, tree = _git(repo, "rev-parse", "HEAD"), _git(repo, "rev-parse", "HEAD^{tree}")
        _write(out / "plan.json", {"head": head, "base": head, "paths": [MODULE], "reason": ""})
        _write(out / "baseline.json", {"commit": head, "tree": tree, "executed": {MODULE: [1, 2]}, "history": []})
        for shard in range(1, 21):
            target = summaries / f"coverage-loss-head-{shard}"
            _write(target / "measurement.json", {"head": head, "shard": shard, "shards": 20, "complete": True})
            _write(target / "executed-lines.json", {".coverage": {MODULE: [1]}})
        command = [sys.executable, "-m", "tests.coverage_loss", "report", "--head", str(repo)]
        done = subprocess.run(
            [*command, "--out", str(out), "--summaries", str(summaries)],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=SECONDS,
        )
        report = out / "report.txt"
        text = report.read_text() if report.is_file() else ""
        lost = [line.split(" ")[0] for line in text.splitlines() if "ran on base" in line]
        return done.returncode == 0 and lost == [f"{MODULE}:2"] and "not judged" not in text.lower()
