import itertools
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.integration.swarm_node import container_case
from tests.integration.swarm_node import supervision_proof as proof


@pytest.fixture
def container(monkeypatch):
    observed = SimpleNamespace(
        elapsed=0.5,
        code=0,
        checkpoint="complete",
        running=False,
        pid=0,
        wait_error=None,
        results=True,
        calls=[],
        ticks=iter((1, 2)),
        beats=5,
        now=100,
        clock_step=0,
    )

    def docker(*args, timeout=30):
        observed.calls.append((args, timeout))
        if args[0] == "run":
            return "container"
        if args[0] == "exec":
            if "supervisor_pid" in args[-1]:
                return "1"
            tick = next(observed.ticks)
            if isinstance(tick, Exception):
                raise tick
            return json.dumps(
                tick if isinstance(tick, dict) else {f"heartbeat-{i}.json": tick for i in range(observed.beats)}
            )
        if args[0] == "wait":
            observed.now += observed.elapsed
            if observed.wait_error:
                raise observed.wait_error
            return str(observed.code)
        if args[0] == "cp":
            destination = Path(args[2])
            if args[1].endswith("launch.json"):
                destination.write_text(json.dumps({"quiesce_seconds": 2, "checkpoint_seconds": 2, "kill_seconds": 1}))
            elif observed.results:
                root = destination / "supervision" / "incarnation"
                root.mkdir(parents=True)
                (root / "result.json").write_text(json.dumps({"checkpoint_status": observed.checkpoint}))
        return ""

    monkeypatch.setattr(proof, "docker", docker)
    monkeypatch.setattr(proof, "ready", lambda _: {"root": "/home/worker/attempts/fixture/run/supervision/incarnation"})
    monkeypatch.setattr(
        proof, "state", lambda _: {"Running": observed.running, "Pid": observed.pid, "ExitCode": observed.code}
    )
    monkeypatch.setattr(proof.time, "sleep", lambda _: None)

    def monotonic():
        observed.now += observed.clock_step
        return observed.now

    monkeypatch.setattr(proof.time, "monotonic", monotonic)
    return observed


@pytest.mark.parametrize(
    "mode,kill,supervised,code",
    [("complete", False, True, 0), ("forced", False, True, 75), ("complete", True, False, 137)],
)
def test_delayed_host_observation_accepts_the_container_exit_event(container, tmp_path, mode, kill, supervised, code):
    container.elapsed = 20
    container.code = code
    container.results = not kill
    container.checkpoint = "complete" if mode == "complete" else "incomplete"

    result = proof.run_case("image", mode, tmp_path, kill=kill, supervised=supervised, viewer=False)

    assert result["elapsed_shutdown_seconds"] == 20
    assert result["supervision_budget_seconds"] == 8
    assert result["shutdown_wait_timeout_seconds"] == 20
    assert result["container_process_tree_gone"] is True
    assert (("wait", "container"), 20) in container.calls
    assert container.calls[-1][0] == ("rm", "--force", "container")


def test_a_wait_that_outlives_the_exit_reads_the_code_from_the_stopped_container(container, tmp_path):
    container.wait_error = subprocess.TimeoutExpired(["docker", "wait", "container"], 20)
    container.code = 75
    container.checkpoint = "incomplete"

    result = proof.run_case("image", "forced", tmp_path, viewer=False)

    assert result["exit_code"] == 75
    assert not list(tmp_path.glob("stalled-*"))
    assert container.calls[-1][0] == ("rm", "--force", "container")


def test_a_container_that_never_exits_still_fails_and_is_removed(container, tmp_path):
    container.wait_error = subprocess.TimeoutExpired(["docker", "wait", "container"], 20)
    container.running = True

    with pytest.raises(subprocess.TimeoutExpired):
        proof.run_case("image", "complete", tmp_path, viewer=False)

    assert (("wait", "container"), 20) in container.calls
    assert container.calls[-1][0] == ("rm", "--force", "container")
    attempt = "container:/home/worker/attempts/fixture"
    for args in (
        ("inspect", "--format", "{{json .State}}", "container"),
        ("top", "container", "-eo", "pid,ppid,stat,etime,args"),
        ("logs", "--timestamps", "--tail", "500", "container"),
    ):
        assert (args, 10) in container.calls
    copies = [(args[1], timeout) for args, timeout in container.calls if args[0] == "cp"]
    assert copies == [(f"{attempt}/launch.json", 10), (f"{attempt}/run/supervision", 10)]
    [evidence] = tmp_path.glob("stalled-*")
    assert sorted(path.name for path in evidence.iterdir()) == ["attempts", "logs.txt", "processes.txt", "state.json"]
    captured = evidence / "attempts" / "fixture"
    assert (captured / "launch.json").exists()
    assert (captured / "run" / "supervision" / "incarnation" / "result.json").exists()


def test_unavailable_stall_evidence_is_recorded_and_the_timeout_still_fails(container, tmp_path, monkeypatch):
    container.wait_error = subprocess.TimeoutExpired(["docker", "wait", "container"], 20)
    container.running = True
    docker = proof.docker

    def failing(*args, timeout=30):
        if args[0] in ("inspect", "top", "logs", "cp"):
            container.calls.append((args, timeout))
            raise subprocess.CalledProcessError(1, ["docker", *args])
        return docker(*args, timeout=timeout)

    monkeypatch.setattr(proof, "docker", failing)

    with pytest.raises(subprocess.TimeoutExpired):
        proof.run_case("image", "complete", tmp_path, viewer=False)

    [evidence] = tmp_path.glob("stalled-*")
    for name in ("state.json", "processes.txt", "logs.txt"):
        assert (evidence / name).read_text().startswith("unavailable: ")
    lines = (evidence / "unavailable.txt").read_text().splitlines()
    assert [line.split(": ")[0] for line in lines] == [
        "/home/worker/attempts/fixture/launch.json",
        "/home/worker/attempts/fixture/run/supervision",
    ]
    assert container.calls[-1][0] == ("rm", "--force", "container")


@pytest.mark.parametrize("error", [subprocess.CalledProcessError(1, "docker"), ValueError("bad json")])
def test_a_failed_heartbeat_read_is_retried(container, tmp_path, error):
    container.ticks = iter((error, 1, 2))

    result = proof.run_case("image", "complete", tmp_path, viewer=False)

    assert result["exit_code"] == 0
    assert container.calls[-1][0] == ("rm", "--force", "container")


@pytest.mark.parametrize("beats", [5, 4])
def test_heartbeats_never_accepted_fail_and_the_container_is_removed(container, tmp_path, beats):
    container.ticks = itertools.repeat(1)
    container.beats = beats
    container.clock_step = 1

    with pytest.raises(AssertionError, match="heartbeats not accepted"):
        proof.run_case("image", "complete", tmp_path, viewer=False)

    assert container.calls[-1][0] == ("rm", "--force", "container")


@pytest.mark.parametrize(
    "attribute,value", [("code", 75), ("checkpoint", "incomplete"), ("running", True), ("pid", 42), ("results", False)]
)
def test_incorrect_supervision_outcomes_still_fail(container, tmp_path, attribute, value):
    setattr(container, attribute, value)

    with pytest.raises(AssertionError):
        proof.run_case("image", "complete", tmp_path, viewer=False)

    assert container.calls[-1][0] == ("rm", "--force", "container")


def test_delayed_heartbeats_are_observed_before_termination(container, tmp_path):
    initial = {f"heartbeat-{i}.json": 1 for i in range(5)}
    partial = {key: 2 if key != "heartbeat-4.json" else 1 for key in initial}
    advanced = {key: 2 for key in initial}
    container.ticks = iter(({}, dict(list(initial.items())[:4]), initial, initial, partial, advanced))

    proof.run_case("image", "complete", tmp_path, viewer=False)

    samples = [args for args, _ in container.calls if args[0] == "exec"]
    assert len(samples) == 6
    assert (("kill", "--signal", "TERM", "container"), 30) in container.calls


@pytest.mark.parametrize("missing", [False, True])
def test_stalled_or_missing_heartbeat_fails_before_termination(container, tmp_path, missing):
    from itertools import chain, repeat

    initial = {f"heartbeat-{i}.json": 1 for i in range(5)}
    stalled = dict(initial)
    if missing:
        del stalled["heartbeat-4.json"]
    container.ticks = chain((initial,), repeat(stalled))
    container.clock_step = 1

    with pytest.raises(AssertionError):
        proof.run_case("image", "complete", tmp_path, viewer=False)

    assert not any(args[0] == "kill" for args, _ in container.calls)
    assert container.calls[-1][0] == ("rm", "--force", "container")


def test_a_readiness_timeout_names_the_last_snapshot_processes_and_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = itertools.count(0, 10)
    monkeypatch.setattr(proof.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(proof.time, "sleep", lambda _: None)
    monkeypatch.setattr(proof, "state", lambda _: {"Running": True})
    monkeypatch.setattr(proof, "snapshot", lambda _: {"root": "/r", "running": False, "grandchildren": 1})
    output = {"top": "1 0 Ss 00:31 supervisor", "logs": "exporter waiting"}
    monkeypatch.setattr(proof, "docker", lambda *args, timeout=30: output[args[0]])

    with pytest.raises(AssertionError) as raised:
        proof.ready("container")

    message = str(raised.value)
    assert message.startswith("container readiness timeout: last={'root': '/r', 'running': False, 'grandchildren': 1}")
    assert "1 0 Ss 00:31 supervisor" in message
    assert "exporter waiting" in message


def test_a_readiness_timeout_keeps_the_snapshot_error_and_unavailable_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = itertools.count(0, 10)
    monkeypatch.setattr(proof.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(proof.time, "sleep", lambda _: None)
    monkeypatch.setattr(proof, "state", lambda _: {"Running": True})

    def snapshot(_: str) -> dict:
        raise subprocess.CalledProcessError(1, "docker", output="no context.json")

    def docker(*args: str, timeout: float = 30) -> str:
        if args[0] == "top":
            raise subprocess.TimeoutExpired(["docker", *args], timeout, output=b"partial")
        raise subprocess.CalledProcessError(1, ["docker", *args], output="no such container")

    monkeypatch.setattr(proof, "snapshot", snapshot)
    monkeypatch.setattr(proof, "docker", docker)

    with pytest.raises(AssertionError) as raised:
        proof.ready("container")

    message = str(raised.value)
    assert "last='no context.json'" in message
    assert "processes:\nunavailable: " in message
    assert "partial" not in message
    assert "logs:\nno such container" in message


@pytest.mark.feature("worker-proof-checkpoint-budget")
@pytest.mark.parametrize("mode", ["complete", "natural"])
def test_a_case_that_must_checkpoint_has_ten_seconds_inside_the_proof_wait(mode):
    budget = container_case.checkpoint_seconds(mode)

    assert budget >= 10
    assert 2 + budget + 3 * 1 + 1 < proof.SHUTDOWN_WAIT_SECONDS


@pytest.mark.feature("worker-proof-checkpoint-budget")
def test_a_case_that_must_end_incomplete_keeps_its_short_budget():
    budgets = {mode: container_case.checkpoint_seconds(mode) for mode in ("late", "missing", "forced")}

    assert budgets == {"late": 0.8, "missing": 0.8, "forced": 3}
