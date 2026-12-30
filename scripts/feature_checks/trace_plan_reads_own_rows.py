"""Live check that the plan trace gives its verdict, cut and follow up while the whole ledger read fails. It runs the
trace command on a throwaway SQLite ledger in a child whose home is a temporary folder and that knows no ledger
database; no classifier and no message server is asked."""

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
SLUG, AGENT = "probe", "engineer@abcdef-0001"
OUTSIDE = ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_AGENT_NAME", "AGENTIHOOKS_SWARM_TASK")
TASK = {"title": "Probe", "phase": "p1", "lane": "eng", "description": "Build a probe."}
CONTENT = {"title": "Probe", "phases": [{"title": "Proof", "description": "Prove it."}], "tasks": [TASK, TASK]}
PLAN = "- a probe | probe | it proves the trace\n- a spare | spare | it proves the cut\n"


def _lost(self: Any, slug: str) -> dict[str, Any]:
    from scripts.swarm.ledger_client import LedgerUnreachable

    raise LedgerUnreachable(f"ledger {slug}: the whole read was lost")


def traced() -> bool:
    """Whether the trace command keeps one piece, files the other and has the intent judged on the task's phase."""
    from hooks.classifier import Answer, DecisionResult
    from scripts.gates import intent, plan_verdicts
    from scripts.swarm import cli, trace_plan
    from scripts.swarm.ledger_client import LedgerClient
    from scripts.swarm.store import SwarmError
    from scripts.swarm_ledger import ledger_workspace, storage

    stored: Any = storage.default()
    stored.create(SLUG, CONTENT, size="swarm")
    tasks: list[dict[str, Any]] = stored.export_document(SLUG)["tasks"]
    ids = [row["id"] for row in tasks]
    asked: list[dict[str, Any]] = []
    answers = {
        "piece_0": Answer(type="noul", noul=0.9),
        "piece_1": Answer(type="noul", noul=0.0),
        "size": Answer(type="score", score=1.0, confidence=0.9),
    }

    def decide(state: dict[str, Any], questions: dict[str, Any], **options: Any) -> DecisionResult:
        asked.append(state)
        return DecisionResult(answers, "probe")

    def judged(state: dict[str, Any]) -> dict[str, Any]:
        return {"verdict": intent.PASS, "reason": state["phase_intent"]}

    out, store, verdicts = io.StringIO(), MagicMock(), MagicMock()
    verdicts.redis.get.return_value = None
    store.config.return_value = SimpleNamespace(gates={})
    with (
        tempfile.TemporaryDirectory() as folder,
        patch.object(LedgerClient, "state", _lost),
        patch.object(cli, "_worker", return_value=SimpleNamespace(name=AGENT, task=ids[0])),
        patch.object(ledger_workspace, "folder", return_value=Path(folder)),
        patch.object(plan_verdicts, "_store", return_value=verdicts),
        patch.object(trace_plan, "decide", decide),
        patch.object(intent, "judged", judged),
        contextlib.redirect_stdout(out),
    ):
        (Path(folder) / trace_plan.PLAN).write_text(PLAN)
        try:
            cli.cmd_trace_plan(store, argparse.Namespace(slug=SLUG))
        except SwarmError:
            return False
        filed = [row["text"] for row in LedgerClient().listed(SLUG, "followups", ("text",))]
    report = json.loads(out.getvalue())
    return (
        (report["verdict"], report["kept"], report["cut"]) == (trace_plan.PASS, ["a probe"], ["a spare"])
        and report["intent"] == {"verdict": intent.PASS, "reason": "Prove it."}
        and asked[0]["task ids"] == ids
        and filed == ["Cut from the plan: a spare"]
    )


def holds() -> bool:
    from scripts.swarm_ledger.repository.postgres import URL

    with tempfile.TemporaryDirectory() as home:
        env = {key: value for key, value in os.environ.items() if key not in (URL, *OUTSIDE)}
        env |= {"HOME": home, "AGENTIHOOKS_HOME": f"{home}/.agentihooks", "LEDGER_DIR": f"{home}/ledger"}
        env["PYTHONPATH"] = str(ROOT)
        command = [sys.executable, "-m", "scripts.feature_checks.trace_plan_reads_own_rows"]
        try:
            child = subprocess.run(command, cwd=home, env=env, capture_output=True, timeout=SECONDS, check=False)
        except (OSError, subprocess.SubprocessError):
            return False
    return child.returncode == 0


if __name__ == "__main__":
    from scripts.swarm_ledger import composition

    composition.wire()
    raise SystemExit(not traced())
