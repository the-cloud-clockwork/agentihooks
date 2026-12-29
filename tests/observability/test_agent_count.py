import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.compat import fcntl
from hooks.context import broadcast
from hooks.observability import agent_count, otel, presence
from hooks.proc import start_time

REPOSITORY = Path(__file__).resolve().parents[2]
HELPER = (
    "from hooks.observability import agent_count\n"
    "agent_count.PASS_S = 0.2\n"
    "agent_count.IDLE_S = 1\n"
    "agent_count.main()\n"
)
Sent = list[tuple[str, float, str]]


@pytest.fixture
def running(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict[str, Any]]:
    agents: dict[str, dict[str, Any]] = {}
    monkeypatch.setattr(broadcast, "running_agents", lambda: dict(agents))
    monkeypatch.setattr(presence, "hive_id", lambda environ: "rig-1")
    return agents


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, float, dict[str, str], bool]]:
    calls: list[tuple[str, float, dict[str, str], bool]] = []
    monkeypatch.setattr(
        otel, "record_gauge", lambda name, value, attrs, correlated=True: calls.append((name, value, attrs, correlated))
    )
    monkeypatch.setattr(otel, "flush_soon", lambda: calls.append(("flush", 0, {}, False)))
    return calls


def values(calls: list[tuple[str, float, dict[str, str], bool]]) -> list[tuple[str, float]]:
    found = [(attrs["session.id"], value) for name, value, attrs, _ in calls if name == agent_count.RUNNING]
    calls.clear()
    return found


@pytest.mark.feature("agent-class-count")
def test_a_running_agent_is_sent_as_one_under_its_class(running, sent) -> None:
    running["s1"] = {"agent_class": "publisher", "name": "publisher", "cwd": "/hub"}
    assert agent_count.Sender().send() == 1
    attributes = {
        "agent_class": "publisher",
        "session.id": "s1",
        "agent": "publisher",
        "swarm": "",
        "hive": "rig-1",
        "harness": "",
    }
    assert sent[0] == ("agentihooks.agent.running", 1, attributes, False)


@pytest.mark.feature("agent-class-count")
def test_an_idle_agent_is_sent_at_every_pass_and_an_ended_one_as_zero_once(running, sent) -> None:
    sender = agent_count.Sender()
    running.update(idle={"agent_class": "recorder"}, ends={"agent_class": "engineer"})
    sender.send()
    assert sorted(values(sent)) == [("ends", 1), ("idle", 1)]
    del running["ends"]
    sender.send()
    assert sorted(values(sent)) == [("ends", 0), ("idle", 1)]
    sender.send()
    assert values(sent) == [("idle", 1)]


@pytest.mark.feature("agent-class-count")
def test_only_a_pass_that_saw_an_agent_start_or_end_exports_at_once(running, sent) -> None:
    sender = agent_count.Sender()
    flushed = []
    for change in (lambda: running.update(s1={}), lambda: None, lambda: running.pop("s1"), lambda: None):
        change()
        sent.clear()
        sender.send()
        flushed.append(any(name == "flush" for name, *_ in sent))
    assert flushed == [True, False, True, False]


@pytest.mark.feature("agent-class-count")
def test_the_seat_a_session_holds_now_names_a_master_and_the_hook_event_names_the_rest(running, sent) -> None:
    seat = {"agent": "master@1-2", "swarm": "rig", "lane": "master", "harness": "codex"}
    presence.write_record(presence.seen_dir() / "s1.json", {"attributes": seat, "seen_s": 1.0})
    running["s1"] = {"agent_class": "slave", "name": "slave@1-1"}
    agent_count.Sender().send()
    _, _, attributes, _ = sent[0]
    assert attributes == {
        "agent_class": "master",
        "session.id": "s1",
        "agent": "master@1-2",
        "swarm": "rig",
        "hive": "rig-1",
        "harness": "codex",
    }


@pytest.mark.feature("agent-class-count")
def test_a_session_older_than_the_class_field_gets_its_class_from_its_lane_or_folder(
    running, sent, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_PROFILE", raising=False)
    (tmp_path / "command.yml").write_text("otel: {agent_class: recorder}")
    presence.write_record(presence.seen_dir() / "old-seat.json", {"attributes": {"lane": "eng"}, "seen_s": 1.0})
    running["old-seat"] = {"cwd": "/"}
    running["old-named"] = {"name": "ci@a1b2c3-0042", "cwd": "/"}
    running["old-package"] = {"cwd": str(tmp_path)}
    running["old-plain"] = {"cwd": "/"}
    agent_count.Sender().send()
    classes = {attrs["session.id"]: attrs["agent_class"] for name, _, attrs, _ in sent if name == agent_count.RUNNING}
    assert classes == {
        "old-seat": "engineer",
        "old-named": "ci",
        "old-package": "recorder",
        "old-plain": "unclassified",
    }


class Clock(SimpleNamespace):
    """Stands in for the time module: a sleep moves the clock and runs the next step of the test."""

    def __init__(self, *steps: Callable[[], object]) -> None:
        super().__init__(now=1_000.0, steps=list(steps))

    def time(self) -> float:
        return self.now

    monotonic = time

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if not self.steps:
            raise TimeoutError("the loop went on")
        self.steps.pop(0)()


def passes(monkeypatch: pytest.MonkeyPatch, clock: Clock, counts: Callable[[], int]) -> list[float]:
    at: list[float] = []

    def send(self: agent_count.Sender) -> int:
        at.append(clock.now)
        return counts()

    monkeypatch.setattr(agent_count, "time", clock)
    monkeypatch.setattr(agent_count.Sender, "send", send)
    return at


def nothing() -> None:
    return None


@pytest.mark.feature("agent-class-count")
def test_a_helper_ends_a_minute_after_the_last_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    left = [1, 1, 0, 0, 0, 0, 0, 0, 0]
    clock = Clock(*[nothing] * 8)
    at = passes(monkeypatch, clock, lambda: left.pop(0))
    agent_count.run(helper=True)
    assert at == [1_000.0 + 10 * step for step in range(8)]


@pytest.mark.feature("agent-class-count")
def test_a_helper_leaves_the_machine_to_a_hive_daemon_that_beats(monkeypatch: pytest.MonkeyPatch) -> None:
    beat = presence.seen_dir() / presence.BEAT
    clock = Clock(nothing, lambda: presence.write_record(beat, {"beat_s": 1_020.0}))
    at = passes(monkeypatch, clock, lambda: 1)
    agent_count.run(helper=True)
    assert at == [1_000.0, 1_010.0]


@pytest.mark.feature("agent-class-count")
def test_one_sender_serves_a_session_list(monkeypatch: pytest.MonkeyPatch) -> None:
    lock = agent_count.lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("w") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        clock = Clock(nothing, lambda: fcntl.flock(other, fcntl.LOCK_UN), nothing)
        at = passes(monkeypatch, clock, lambda: 1)
        agent_count.run(helper=True)
        assert at == []
        with pytest.raises(TimeoutError):
            agent_count.run()
    assert at == [1_020.0, 1_030.0]


@pytest.mark.feature("agent-class-count")
def test_a_pass_that_fails_is_logged_and_the_next_one_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: list[str] = []
    monkeypatch.setattr(agent_count, "log", lambda message, fields: logged.append(fields["error"]))
    answers = [False, True]

    def count() -> int:
        if answers.pop(0):
            return 1
        raise ValueError("unreadable list")

    at = passes(monkeypatch, Clock(nothing), count)
    with pytest.raises(TimeoutError):
        agent_count.run()
    assert at == [1_000.0, 1_010.0]
    assert logged == ["unreadable list"]


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch, running) -> list[tuple[list[str], dict[str, Any]]]:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    monkeypatch.setattr(agent_count.subprocess, "Popen", lambda argv, **options: calls.append((argv, options)))
    monkeypatch.setenv("AGENTIHOOKS_OTLP_ENDPOINT", "http://collector:4318")
    running["s1"] = {}
    return calls


@pytest.mark.feature("agent-class-count")
def test_a_machine_without_a_hive_daemon_gets_a_detached_sender_without_the_secrets_of_the_agent(
    started, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AH_CC_TOKEN_work", "secret")
    monkeypatch.setenv("AGENTIHOOKS_LAB_REMOTE_TOKEN", "secret")
    agent_count.ensure()
    [(argv, options)] = started
    assert argv == [sys.executable, "-P", "-m", "hooks.observability.agent_count"]
    assert options["start_new_session"] is True
    assert options["cwd"] == str(agent_count.lock_path().parent)
    assert options["env"]["AGENTIHOOKS_OTLP_ENDPOINT"] == "http://collector:4318"
    assert options["env"]["PYTHONPATH"] == str(REPOSITORY)
    assert "secret" not in options["env"].values()


@pytest.mark.feature("agent-class-count")
def test_no_sender_starts_without_a_collector(started, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_OTLP_ENDPOINT")
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    agent_count.ensure()
    assert started == []


@pytest.mark.feature("agent-class-count")
def test_no_sender_starts_beside_a_live_hive_daemon(started) -> None:
    presence.write_record(presence.seen_dir() / presence.BEAT, {"beat_s": time.time()})
    agent_count.ensure()
    assert started == []


@pytest.mark.feature("agent-class-count")
def test_no_second_sender_starts_while_one_holds_the_list(started) -> None:
    agent_count.lock_path().parent.mkdir(parents=True, exist_ok=True)
    with agent_count.lock_path().open("w") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        agent_count.ensure()
    assert started == []


@pytest.mark.feature("agent-class-count")
def test_no_sender_starts_while_no_agent_runs(started, running) -> None:
    running.clear()
    agent_count.ensure()
    assert started == []


@pytest.mark.feature("agent-class-count")
def test_a_sender_that_cannot_start_never_stops_a_hook(started, monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(argv: list[str], **options: Any) -> None:
        raise OSError("no more processes")

    logged: list[str] = []
    monkeypatch.setattr(agent_count.subprocess, "Popen", refused)
    monkeypatch.setattr(agent_count, "log", lambda message, fields: logged.append(fields["error"]))
    agent_count.ensure()
    assert logged == ["no more processes"]


@pytest.mark.feature("agent-class-count")
def test_every_hook_event_brings_a_missing_sender_back(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(agent_count, "ensure", lambda: calls.append("ensured"))
    monkeypatch.setattr(otel, "record_gauge", lambda name, value, attrs: None)
    presence.mark({"session_id": "s1"})
    assert calls == ["ensured"]


@pytest.fixture
def collector() -> Iterator[tuple[str, Sent]]:
    points: Sent = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if self.path == "/v1/metrics":
                from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest

                for resource in ExportMetricsServiceRequest.FromString(body).resource_metrics:
                    for metric in (metric for scope in resource.scope_metrics for metric in scope.metrics):
                        for point in metric.gauge.data_points:
                            attributes = {item.key: item.value.string_value for item in point.attributes}
                            points.append((metric.name, point.as_double, json.dumps(attributes, sort_keys=True)))
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return None

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", points
    server.shutdown()
    server.server_close()


def arrives(points: Sent, value: float) -> str:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        for name, found, attributes in list(points):
            if (name, found) == (agent_count.RUNNING, value):
                return attributes
        time.sleep(0.05)
    raise AssertionError(f"no point with value {value} arrived: {points}")


@pytest.mark.feature("agent-class-count")
def test_a_collector_hears_one_agent_start_and_then_its_kill_from_a_real_sender(
    collector: tuple[str, Sent], tmp_path: Path
) -> None:
    endpoint, points = collector
    agent = subprocess.Popen(["sleep", "300"])
    listed = {
        "pid": agent.pid,
        "pid_start": start_time(agent.pid),
        "status": "alive",
        "started_at": "2026-12-29T10:00:00Z",
        "process_namespace": broadcast._local_namespace(),
        "agent_class": "tax-runner",
        "name": "tax_runner",
    }
    (tmp_path / "active-sessions.json").write_text(json.dumps({"s1": listed}))
    environ = {
        **os.environ,
        "AGENTIHOOKS_HOME": str(tmp_path),
        "BROADCAST_FILE": str(tmp_path / "broadcast.json"),
        "AGENTIHOOKS_OTLP_ENDPOINT": endpoint,
        "AGENTIHOOKS_OTLP_PROTOCOL": "http/protobuf",
        "AGENTIHOOKS_HIVE_ID": "rig-1",
        "OTEL_HOOKS_ENABLED": "true",
    }
    sender = subprocess.Popen([sys.executable, "-c", HELPER], cwd=REPOSITORY, env=environ)
    try:
        assert json.loads(arrives(points, 1)) == {
            "agent_class": "tax-runner",
            "session.id": "s1",
            "agent": "tax_runner",
            "swarm": "",
            "hive": "rig-1",
            "harness": "",
        }
        agent.kill()
        agent.wait()
        assert json.loads(arrives(points, 0))["agent_class"] == "tax-runner"
        assert sender.wait(timeout=60) == 0
    finally:
        agent.kill()
        agent.wait()
        sender.kill()
        sender.wait()
