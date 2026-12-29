import io
import json
import os
import subprocess
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from scripts.gates import entry
from scripts.swarm import landing, naming, trace_plan

SLUG = "build-land-check"
TASK = "scope-probe"


def _git(root: Path, *words: str) -> str:
    return subprocess.run(["git", *words], cwd=root, capture_output=True, check=True, text=True).stdout.strip()


def _commit(root: Path, message: str) -> None:
    from scripts.ci_prepush import stamp_path

    _git(root, "add", "--", "inside.txt", "outside.txt")
    _git(root, "-c", "commit.gpgsign=false", "commit", "-qm", message)
    stamp_path(root).write_text(_git(root, "rev-parse", "HEAD") + "\n")


def _plan(folder: Path) -> None:
    folder.mkdir()
    text = "- exercise the kept file | inside.txt | check landing scope\n"
    (folder / trace_plan.PLAN).write_text(text)
    pieces = trace_plan.parse(text, TASK)
    record = {
        "verdict": "pass",
        "plan_hash": trace_plan.plan_hash(pieces, trace_plan.intent({}, TASK)),
        "pieces": [{"areas": list(piece.areas), "kept": True} for piece in pieces],
        "reasons": list[str](),
    }
    (folder / trace_plan.VERDICT).write_text(json.dumps(record))


def _probe(root: Path, folder: Path, home: Path) -> bool:
    from hooks.context.prepush_guard import check_prepush

    environ = {
        "AGENTIHOOKS_AGENT_NAME": naming.build("engineer", "a1b2c3", 1),
        "AGENTIHOOKS_SWARM": SLUG,
        "AGENTIHOOKS_SWARM_TASK": TASK,
        "AGENTIHOOKS_GATE_BUILD": "enforce",
        "AGENTIHOOKS_GATE_BUILD_LAND": "observe",
        "AGENTIHOOKS_GATE_QUIET": "off",
        "AGENTIHOOKS_GATE_ONE_PUSH": "off",
    }
    evaluate = entry.main

    def judge(names: list[str], stdin: io.StringIO) -> int:
        return evaluate(names, stdin=stdin, environ=environ, home=home)

    boundaries = (
        ("scripts.swarm_ledger.ledger_workspace.folder", folder),
        ("scripts.swarm_ledger.storage.read_ledger", dict[str, object]()),
        ("scripts.swarm_ledger.storage.read_ids", ()),
        ("scripts.gates.modes.swarm_gates", None),
        ("scripts.gates.lift._shared", None),
        ("scripts.gates.log.swarm_home", home),
        ("scripts.gates.build_landing.connect", SimpleNamespace(redis=None)),
        ("scripts.swarm.landing.blocker_window.held_push", None),
    )
    with ExitStack() as stack:
        for target, answer in boundaries:
            stack.enter_context(patch(target, return_value=answer))
        stack.enter_context(patch.dict(os.environ, environ))
        stack.enter_context(patch("scripts.swarm.landing._check_shell_guards", side_effect=check_prepush))
        stack.enter_context(patch("scripts.swarm.landing.gate_entry.main", side_effect=judge))
        (root / "outside.txt").write_text("changed\n")
        _commit(root, "outside edit")
        landing.judge(root, SLUG)
        path = home / SLUG / "gates" / "log.jsonl"
        if not path.exists():
            return False
        first = path.read_text()
        rows = [json.loads(row) for row in first.splitlines()]
        named = len(rows) == 1 and rows[0]["kind"] == "observe" and "outside.txt" in rows[0]["reason"]
        (root / "outside.txt").write_text("base\n")
        (root / "inside.txt").write_text("changed\n")
        _commit(root, "inside edit")
        landing.judge(root, SLUG)
        return named and path.read_text() == first


def observes() -> bool:
    settings = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_COUNT": "0"}
    with TemporaryDirectory() as temporary, patch.dict(os.environ, settings):
        base = Path(temporary)
        root = base / "repo"
        root.mkdir()
        _git(root, "init", "-q", "-b", "scope-probe")
        _git(root, "config", "user.name", "feature check")
        _git(root, "config", "user.email", "feature-check@example.invalid")
        _git(root, "config", "core.hooksPath", os.devnull)
        for name in ("inside.txt", "outside.txt"):
            (root / name).write_text("base\n")
        _commit(root, "base")
        _git(root, "update-ref", "refs/remotes/origin/dev", "HEAD")
        folder = base / "plan"
        _plan(folder)
        return _probe(root, folder, base / "gates")
