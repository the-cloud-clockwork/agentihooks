"""The talk budget through the real ledger server, the real ledger hook and the ledger CLI, each its own process."""

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm.keyspace import ROOT as KEY_ROOT
from tests.inbox.records_process import answered, child_environ, served

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts" / "swarm_ledger"
sys.path.insert(0, str(SCRIPTS))
from scripts.swarm_ledger import ledger_core as core  # noqa: E402
from scripts.swarm_ledger import new_ledger  # noqa: E402
from tests.swarm_ledger import legacy_page  # noqa: E402

SLUG, ENG, SID = "talkexec-2026-01-01", "engineer@abcdef-0001", "sid-talk"
BUDGET = 10


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ledger_port: int) -> Iterator[Any]:
    with served(tmp_path) as (client, url):
        yield from _rig(tmp_path, monkeypatch, ledger_port, client, url)


def _rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ledger_port: int, client: Any, url: str) -> Iterator[Any]:
    from tests.scheduler.process_service import start_scheduler, stop_scheduler

    client.hset(
        f"{KEY_ROOT}:swarm:{SLUG}:config",
        mapping={"slug": SLUG, "repo": "/repo", "max_eng": 1, "max_ci": 0, "state": "running", "gates": "{}"},
    )
    ledgers = tmp_path / "ledgers"
    ledgers.mkdir()
    monkeypatch.setattr(core, "LEDGER_DIR", ledgers)
    content = {"title": "Demo", "overview": "o", "sources": [], "phases": [{"title": "one", "description": "d"}]}
    html_path, _ = legacy_page.paths(SLUG, core)
    html_path.write_text(legacy_page.render(new_ledger.build_doc(content), SLUG, 8765), encoding="utf-8")
    core.sync(SLUG)
    home = tmp_path / "home" / ".agentihooks"
    env = {
        **os.environ,
        "HOME": str(tmp_path / "home"),
        "PYTHONPATH": str(ROOT),
        "LEDGER_DIR": str(ledgers),
        "CONDITIONS_TRUSTED_OWNERS": "*",
        "LEDGER_PORT": str(ledger_port),
        "LEDGER_AUTOSTART": "1",
        **child_environ(home, url),
        "AGENTIHOOKS_SWARM": SLUG,
        "AGENTIHOOKS_AGENT_NAME": ENG,
    }

    def cli(*argv):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "ledger.py"), "--slug", SLUG, "--as", ENG, *argv],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )

    def hook(command, stdout=""):
        payload = {
            "session_id": SID,
            "hook_event_name": "PostToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "tool_response": {"stdout": stdout},
        }
        argv = [sys.executable, str(SCRIPTS / "ledger_hook.py")]
        given = {"input": json.dumps(payload), "capture_output": True, "text": True, "timeout": 60}
        return answered(home, lambda: subprocess.run(argv, env=env, **given))

    def mode(chosen):
        client.hset(f"{KEY_ROOT}:swarm:{SLUG}:config", "gates", json.dumps({"talk": chosen}))

    def rows():
        path = tmp_path / "home" / ".agentihooks" / "swarm" / SLUG / "gates" / "log.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    scheduler = start_scheduler(env)
    rig = type("Rig", (), {})()
    rig.cli, rig.hook, rig.mode, rig.rows, rig.redis = cli, hook, mode, rows, client
    try:
        joined = cli("join")
        assert joined.returncode == 0, joined.stderr
        bound = hook(f"agentihooks ledger --slug {SLUG} --as {ENG} join", joined.stdout)
        assert bound.returncode == 0, bound.stderr
        yield rig
    finally:
        subprocess.run([sys.executable, str(SCRIPTS / "ledger_server.py"), "--stop"], env=env, timeout=30)
        stop_scheduler(scheduler, client)


def spend_budget(rig: Any) -> None:
    from scripts.gates.progress import Progress

    marks = Progress(rig.redis, SLUG)
    marks.outcome(ENG, "pull request opened", 1)
    marks.wrote(ENG, 1)
    for _ in range(BUDGET):
        marks.talk(ENG)


@pytest.mark.feature("log-only-gates-removed")
def test_a_write_past_the_budget_lands_and_is_counted_until_a_push_lands(rig: Any) -> None:
    rig.mode("enforce")
    spend_budget(rig)
    passed = rig.cli("followup", "add", "one more line")
    assert passed.returncode == 0, passed.stderr
    assert json.loads(passed.stdout) == {"followup": "add"}
    assert rig.rows() == []
    key = f"{KEY_ROOT}:swarm:{SLUG}:progress:{ENG}"
    counted = rig.redis.hgetall(key)
    assert counted.get("talk") == str(BUDGET + 1)
    pushed = rig.hook("git push -u origin feature")
    assert pushed.returncode == 0, pushed.stderr
    after = rig.redis.hgetall(key)
    assert int(after.pop("outcome_at")) > int(counted.pop("outcome_at"))
    assert after == {**counted, "outcome": "pushed", "talk": "0"}
