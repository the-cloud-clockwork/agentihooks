"""Queue and replay under the profile a spawned Codex planner gets, inside the real Codex sandbox.

The planner-sandbox proof of proofs.yml runs this file on a hosted runner and fails on a skip.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from scripts.hive import daemon
from scripts.inbox import outbox
from scripts.inbox.store import InboxStore
from tests.inbox.records_process import served
from tests.swarm.test_runtime import _passed, _spawn_seen

REPO = Path(__file__).resolve().parents[2]
AWAY = "nats://127.0.0.1:1"
SEND = """
import sys
from scripts.inbox import outbox
from scripts.inbox.store import InboxStore
from tests.inbox.records_process import client
store = InboxStore(client(sys.argv[1]))
outbox.flush(store)
for text in sys.argv[2:]:
    outbox.post(store, outbox.Post("planner@sw", "bob", text))
"""


@pytest.fixture
def bus(tmp_path: Path) -> Iterator[tuple[str, InboxStore]]:
    with served(tmp_path) as (client, url):
        yield url, InboxStore(client)


def test_a_sandboxed_planner_queues_and_replays_while_its_repository_stays_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bus: tuple[str, InboxStore]
) -> None:
    codex = shutil.which("codex")
    if codex is None or subprocess.run([codex, "sandbox", "--", "true"], capture_output=True, check=False).returncode:
        pytest.skip("the Codex sandbox cannot start on this runner")
    url, store = bus
    state, checkout = tmp_path / "state", tmp_path / "repo"
    (checkout / ".git").mkdir(parents=True)
    (tmp_path / "codex").mkdir()
    state.mkdir()
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(state))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    monkeypatch.setattr(daemon, "local_checkout", lambda repo: str(checkout))
    passed = _passed(_spawn_seen(tmp_path, {"plan": {"agent": "codex"}}, lane="plan")["argv"])
    profile = next(arg for arg in passed if arg.startswith("permissions.planner="))
    env = {**os.environ, "PYTHONPATH": str(REPO), "PYTHONDONTWRITEBYTECODE": "1"}
    sandbox = [codex, "sandbox", "-c", profile, "-c", 'default_permissions="planner"', "-P", "planner", "--"]

    def run(*argv: str, inside: bool = True) -> subprocess.CompletedProcess[str]:
        command = [*(sandbox if inside else []), *argv]
        return subprocess.run(command, cwd=checkout, env=env, capture_output=True, text=True, check=False)

    def send(target: str, *texts: str, inside: bool = True) -> None:
        done = run(sys.executable, "-c", SEND, target, *texts, inside=inside)
        assert done.returncode == 0, done.stderr

    args = {"address": "bob", "text": "old", "ref": "", "fyi": False, "task": ""}
    old = json.dumps(outbox.record("post", "alice", args)) + "\n"
    (state / outbox.NAME).write_text(old)

    for refused in (checkout / "edited", state / "planted"):
        assert "Read-only file system" in run("touch", str(refused)).stderr
        assert not refused.exists()

    send(AWAY, "first", "second")
    send(AWAY, "third")
    assert [item.text for item in store.inbox("bob")] == []
    send(url, "fourth")
    send(url)
    assert [item.text for item in store.inbox("bob")] == ["first", "second", "third", "fourth"]
    assert (state / outbox.NAME).read_text() == old

    send(url, inside=False)
    send(url, inside=False)
    assert [item.text for item in store.inbox("bob")] == ["first", "second", "third", "fourth", "old"]
    assert not (state / outbox.NAME).exists()
