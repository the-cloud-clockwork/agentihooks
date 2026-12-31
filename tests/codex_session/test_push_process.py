import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.inbox.records_process import child_environ, served


@pytest.fixture
def records(tmp_path: Path) -> Iterator[tuple[Any, str]]:
    with served(tmp_path) as found:
        yield found


def serve_thread(ws, messages, thread_id):
    resumed = False
    for raw in ws:
        message = json.loads(raw)
        messages.append(message)
        method = message["method"]
        if "id" not in message:
            continue
        if method == "initialize":
            result = {}
        elif method == "thread/resume":
            resumed = True
            result = {"thread": {"id": thread_id, "turns": []}}
        elif method == "thread/read":
            result = {"thread": {"id": thread_id, "turns": []}}
        elif method == "turn/start" and resumed:
            result = {"turn": {"id": "inbox-turn"}}
        else:
            ws.send(json.dumps({"id": message["id"], "error": {"message": "thread was not resumed"}}))
            continue
        ws.send(json.dumps({"id": message["id"], "result": result}))


@pytest.mark.feature("owned-resource-provenance")
def test_served_execution_runs_a_pump_that_resumes_and_delivers_then_retires(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, records: tuple[Any, str]
) -> None:
    from websockets.sync.server import unix_serve

    from scripts import owned_launches
    from scripts.codex_session import serve, supervisor
    from scripts.codex_session.binding import BindingStore, TransportRecord
    from scripts.inbox.store import InboxStore
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

    slug, execution, recipient, thread_id = "pump-proof", "execution-1", "engineer@proof", "thread-bound"
    client, url = records
    swarm = RedisStore(client)
    swarm.create(SwarmConfig(slug, "agentihooks", 1, 0))
    agent = AgentRecord(recipient, "eng", "task", seat=f"eng-1@{slug}", execution_id=execution, generation=1)
    client.hset(swarm.key(slug, "executions"), execution, json.dumps(asdict(agent)))
    endpoint = str(tmp_path / "s")
    record = TransportRecord(execution, 1, agent.seat, recipient, "task", f"unix://{endpoint}", thread_id=thread_id)
    bindings = BindingStore(swarm)
    bindings.reserve(slug, record)
    inbox = InboxStore(client)
    item = inbox.send("sender", recipient, "Delivered by the separate pump")
    messages, pumps = [], []
    popen = subprocess.Popen
    child_env = dict(os.environ)
    child_env.update(
        child_environ(tmp_path / "home", url),
        AGENTIHOOKS_DEPLOYMENT="local",
        PYTHONPATH=str(Path(__file__).resolve().parents[2]),
    )
    spec = SimpleNamespace(slug=slug, cwd=str(tmp_path), environ=child_env)

    launch_ids: list[tuple[Path, str]] = []

    def spawn(command: list[str], **kwargs: Any) -> "subprocess.Popen[Any]":
        assert command == [
            sys.executable,
            "-m",
            "scripts.owned_exec",
            "--no-stdio",
            "--",
            sys.executable,
            "-P",
            "-m",
            "scripts.inbox.codex",
            slug,
            execution,
        ]
        env = kwargs["env"]
        assert kwargs == {"cwd": spec.cwd, "env": env}
        added = {"AGENTIHOOKS_OWNED_LAUNCH", "AGENTIHOOKS_OWNED_HOME", "AGENTIHOOKS_OWNED_PYTHONPATH", "PYTHONPATH"}
        assert {key: value for key, value in env.items() if key not in added} == {
            key: value for key, value in child_env.items() if key != "PYTHONPATH"
        }
        assert env["PYTHONPATH"] == os.pathsep.join((str(Path(__file__).resolve().parents[2]), child_env["PYTHONPATH"]))
        launch_ids.append((Path(env["AGENTIHOOKS_OWNED_HOME"]), env["AGENTIHOOKS_OWNED_LAUNCH"]))
        process = popen(command, **kwargs)
        pumps.append(process)
        return process

    class ServerProcess:
        returncode = None
        deadline = time.monotonic() + 15

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = -15

        def wait(self, timeout=None):
            assert len(pumps) == 1, "serve never launched the push pump"
            assert time.monotonic() < self.deadline, "push pump never delivered the item"
            deadline = time.monotonic() + (timeout or 10)
            while time.monotonic() < deadline:
                assert pumps[0].poll() is None, "push pump exited before delivery"
                if inbox.get(item.id).state == "delivered":
                    self.returncode = 0
                    return 0
                time.sleep(0.01)
            raise subprocess.TimeoutExpired("app-server", timeout)

    server_process = ServerProcess()
    started = SimpleNamespace(record=record, process=server_process)
    monkeypatch.setattr(serve, "prepare", lambda *args: spec)
    monkeypatch.setattr(serve, "connect", lambda environ: swarm)
    monkeypatch.setattr(supervisor, "launch", lambda *args: started)
    monkeypatch.setattr(supervisor, "finish", lambda *args: None)
    monkeypatch.setattr(subprocess, "Popen", spawn)
    monkeypatch.setattr(serve.signal, "signal", lambda *args: None)
    try:
        with unix_serve(lambda ws: serve_thread(ws, messages, thread_id), endpoint) as server:
            server_thread = threading.Thread(target=server.serve_forever, daemon=True)
            server_thread.start()
            try:
                assert (
                    serve.main(["serve", "--cwd", spec.cwd, "--profile", "engineer", "--seat", agent.seat], child_env)
                    == 0
                )
            finally:
                server.shutdown()
                server_thread.join(timeout=5)
        assert len(pumps) == 1
        assert pumps[0].poll() is not None
        [(launch_home, launch_id)] = launch_ids
        launch_record = next(value for value in owned_launches.read_records(launch_home) if value["id"] == launch_id)
        assert launch_record["identity"]["pid"] == pumps[0].pid
        assert launch_record["identity"]["start_time"] > 0
        assert "client_mode" not in launch_record and "stdio" not in launch_record
        resume = [message for message in messages if message.get("method") == "thread/resume"]
        assert [message["params"] for message in resume] == [{"threadId": thread_id}]
        [delivery] = [message for message in messages if message.get("method") == "turn/start"]
        assert delivery["params"]["threadId"] == thread_id
        assert item.text in delivery["params"]["input"][0]["text"]
        assert inbox.get(item.id).state == "delivered"
    finally:
        for process in pumps:
            supervisor.stop(process)
