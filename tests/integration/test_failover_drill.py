import json
import os
import signal
import subprocess
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.packaging import failover_drill as drill
from scripts.packaging.failover_evidence import EvidenceError, crons, inventory

RUNNING = ("inspect", "--format", "{{.State.Running}}")
LONG = "a" + "b" * 3000


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return 5000.0

    def sleep(self, seconds: float) -> None:
        self.now = round(self.now + seconds, 3)


class Follower:
    def __init__(self) -> None:
        self.stuck = False
        self.ends: list[str] = []

    def wait(self, timeout: float) -> int:
        self.ends.append(f"wait {timeout}")
        if self.stuck:
            raise subprocess.TimeoutExpired("docker", timeout)
        return 0

    def kill(self) -> None:
        self.ends.append("kill")
        self.stuck = False


class Docker:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.options: list[dict[str, Any]] = []
        self.answer: Callable[[tuple[str, ...]], tuple[int, str, str] | str] = lambda args: ""
        self.after: Callable[[], None] = lambda: None
        self.followed: list[tuple[list[str], str, Any, int]] = []
        self.follower = Follower()

    def follow(self, command: list[str], stdout: Any, stderr: Any) -> Follower:
        self.followed.append((command, stdout.name, stderr, len(self.calls)))
        return self.follower

    def run(self, command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        args = tuple(command[1:]) if command[0] == "docker" else tuple(command)
        self.calls.append(args)
        self.options.append(options)
        self.after()
        found = self.answer(args)
        code, out, err = (0, found, "") if isinstance(found, str) else found
        return subprocess.CompletedProcess(command, code, out, err)


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> Iterator[Docker]:
    fake = Docker()
    monkeypatch.setattr(drill.subprocess, "run", fake.run)
    monkeypatch.setattr(drill.subprocess, "Popen", fake.follow)
    monkeypatch.setattr(drill, "FOLLOWED", [])
    drill.HALTED.clear()
    yield fake
    drill.HALTED.clear()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(drill, "time", fake)
    return fake


@pytest.fixture
def named(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(drill.uuid, "uuid4", lambda: SimpleNamespace(hex="0123456789abcdef"))
    return "0123456789ab"


def options(check: bool) -> dict[str, Any]:
    return {"check": check, "text": True, "capture_output": True, "timeout": 180}


def host_command(host: str, action: str, mode: str, fault: str = "") -> tuple[str, ...]:
    return (
        "run",
        mode,
        "--network",
        "net",
        "--hostname",
        host,
        "--read-only",
        "--tmpfs",
        "/tmp",
        "--label",
        "agentihooks.failover=net",
        "-e",
        "AGENTIHOOKS_BUS=nats",
        "-e",
        "AGENTIHOOKS_BUS_URL=nats://nats:4225",
        "-e",
        "AGENTIHOOKS_SWARM_STORE=records",
        "-e",
        "AGENTIHOOKS_SWARM_STORE_CREATE=1",
        "-e",
        f"FAILOVER_FAULT={fault}",
        "--entrypoint",
        "python",
        "image",
        "-m",
        "workstation_failover.host",
        action,
    )


@pytest.mark.feature("workstation-failover-independent-drill")
def test_docker_runs_a_bounded_captured_command(docker: Docker) -> None:
    assert drill.docker("ps").returncode == 0
    drill.docker("rm", "one", check=False)
    assert docker.calls == [("ps",), ("rm", "one")]
    assert docker.options == [options(True), options(False)]


@pytest.mark.feature("workstation-failover-independent-drill")
def test_docker_refuses_new_work_once_halted(docker: Docker) -> None:
    drill.HALTED.set()
    with pytest.raises(SystemExit) as stopped:
        drill.docker("ps")
    assert stopped.value.code == 143
    assert docker.calls == []


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_host_call_runs_one_isolated_container(docker: Docker) -> None:
    docker.answer = lambda args: '{"host": "vm"}'
    assert drill.Drill("net", "image", 3).call("vm", "seed") == {"host": "vm"}
    assert docker.calls == [host_command("vm", "seed", "--rm")]
    assert docker.options == [options(False)]
    drill.Drill("net", "image", 3, "stale-lease").call("vm", "seed")
    assert docker.calls[1] == host_command("vm", "seed", "--rm", "stale-lease")


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_failed_host_call_reports_the_end_of_its_error(docker: Docker) -> None:
    docker.answer = lambda args: (1, "", LONG)
    with pytest.raises(RuntimeError) as failed:
        drill.Drill("net", "image", 3).call("vm", "seed")
    assert str(failed.value) == "vm seed: " + "b" * 3000


@pytest.mark.feature("workstation-failover-independent-drill")
def test_started_hosts_are_remembered_and_stopped_off_the_network(docker: Docker) -> None:
    docker.answer = lambda args: " one\n" if args[0] == "run" else ""
    subject = drill.Drill("net", "image", 3)
    assert subject.start("vm") == "one"
    assert subject.start("workstation", "hold") == "one"
    assert subject.containers == ["one", "one"]
    subject.stop("one")
    assert docker.calls == [
        host_command("vm", "heartbeat", "-d"),
        host_command("workstation", "hold", "-d"),
        ("kill", "one"),
        ("network", "disconnect", "net", "one"),
    ]
    assert docker.options == [options(True), options(True), options(False), options(True)]


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_host_that_cannot_be_killed_is_reported_with_its_last_output(docker: Docker) -> None:
    answers = {"kill": (1, "", "is not running\n"), "logs": (0, "", LONG)}
    docker.answer = lambda args: answers[args[0]]
    with pytest.raises(RuntimeError) as failed:
        drill.Drill("net", "image", 3).stop("one")
    assert str(failed.value) == "cannot kill one: is not running; it said: " + "b" * 3000
    assert docker.calls == [("kill", "one"), ("logs", "--tail", "50", "one")]
    assert docker.options == [options(False)] * 2


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_original_container_returns_to_the_network(docker: Docker) -> None:
    subject = drill.Drill("net", "image", 3)
    docker.answer = lambda args: '{"stale_lease": "refused"}' if args[0] == "exec" else ""
    assert subject.restart("one", "return") == {"stale_lease": "refused"}
    assert docker.calls == [
        ("network", "connect", "net", "one"),
        ("start", "one"),
        ("exec", "one", "python", "-m", "workstation_failover.host", "return"),
    ]
    assert docker.options == [options(True), options(True), options(False)]
    docker.answer = lambda args: (1, "", LONG) if args[0] == "exec" else ""
    with pytest.raises(RuntimeError) as failed:
        subject.restart("one", "return")
    assert str(failed.value) == "returning return: " + "b" * 3000


def mount(source: str, kind: str = "volume", writable: bool = True) -> dict[str, Any]:
    return {"Source": source, "Type": kind, "RW": writable}


def inspected(
    identifier: str, running: bool, networks: list[str], mounts: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    return {
        "Id": identifier,
        "State": {"Running": running},
        "NetworkSettings": {"Networks": dict.fromkeys(networks, {})},
        "Mounts": mounts or [],
    }


@pytest.mark.parametrize(
    ("running", "networks", "state"),
    [
        (True, ["net"], "reachable"),
        (False, [], "killed and disconnected"),
        (True, [], "running True, connected False"),
        (False, ["net"], "running False, connected True"),
    ],
)
@pytest.mark.feature("workstation-failover-independent-drill")
def test_isolation_is_read_from_the_containers(docker: Docker, running: bool, networks: list[str], state: str) -> None:
    hosts = [
        inspected("vm", True, ["net"], [mount("own"), mount("both"), mount("read", "bind", False)]),
        inspected("station", running, networks, [mount("both"), mount("home", "bind")]),
    ]
    docker.answer = lambda args: json.dumps(hosts) if args[0] == "inspect" else "nats\ncluster\n"
    subject = drill.Drill("net", "image", 3)
    subject.containers = ["vm", "station"]
    assert subject.isolation("station") == {
        "shared": ["cluster", "nats"],
        "writable_mounts": ["both", "home"],
        "workstation": state,
    }
    assert docker.calls == [
        ("inspect", "vm", "station"),
        (
            "ps",
            "--filter",
            "label=agentihooks.failover=net",
            "--filter",
            "label=agentihooks.failover.service",
            "--format",
            '{{.Label "agentihooks.failover.service"}}',
        ),
    ]


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_holder_is_awaited_until_it_owns_the_lease(docker: Docker, clock: Clock) -> None:
    answers = iter(['{"holder": null}', '{"holder": {"pid": 7}}'])
    docker.answer = lambda args: "one" if args[1] == "-d" else next(answers)
    assert drill.Drill("net", "image", 3).holder() == ("one", {"pid": 7})
    assert docker.calls == [
        host_command("workstation", "hold", "-d"),
        host_command("vm", "ready", "--rm"),
        host_command("vm", "ready", "--rm"),
    ]
    assert clock.now == 100.1


def slow_looks(docker: Docker, clock: Clock, seconds: list[float], last: str) -> None:
    pending = list(seconds)

    def answer(args: tuple[str, ...]) -> str:
        if args[1] == "-d":
            return "one"
        clock.sleep(pending.pop(0))
        return '{"holder": null}' if pending else last

    docker.answer = answer


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_holder_without_a_lease_is_refused_at_the_deadline(docker: Docker, clock: Clock) -> None:
    slow_looks(docker, clock, [20.0] * 5, '{"holder": null}')
    with pytest.raises(RuntimeError) as refused:
        drill.Drill("net", "image", 3).holder()
    assert str(refused.value) == (
        "scheduler holder never acquired its lease in 5 looks: "
        "vm ready 20.0s, vm ready 20.0s, vm ready 20.0s, vm ready 20.0s, vm ready 20.0s"
    )
    assert clock.now == 200.4


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize("seconds", [[16.5, 2.0], [14.9, 4.0, 3.0], [100.0, 40.0, 5.0]])
def test_slow_looks_do_not_end_the_wait_for_the_holder(docker: Docker, clock: Clock, seconds: list[float]) -> None:
    slow_looks(docker, clock, seconds, '{"holder": {"pid": 7}}')
    subject = drill.Drill("net", "image", 3)
    assert subject.holder() == ("one", {"pid": 7})
    assert subject.steps == [f"vm ready {look:.1f}s" for look in seconds]


@pytest.mark.feature("workstation-failover-independent-drill")
def test_three_looks_are_taken_even_past_the_deadline(docker: Docker, clock: Clock) -> None:
    slow_looks(docker, clock, [100.0, 40.0, 5.0], '{"holder": null}')
    with pytest.raises(RuntimeError, match="in 3 looks: vm ready 100.0s, vm ready 40.0s, vm ready 5.0s$"):
        drill.Drill("net", "image", 3).holder()


class World:
    """Answer the drill's docker commands as healthy hosts would, one second a command."""

    def __init__(self, docker: Docker, clock: Clock) -> None:
        self.docker, self.clock = docker, clock
        self.states: dict[str, bool] = {}
        self.connected: set[str] = set()
        docker.answer = self.answer
        docker.after = lambda: clock.sleep(1)

    def host(self, host: str, action: str) -> dict[str, Any]:
        masters = [{"seat": seat, "name": f"{seat} on {host}"} for seat in ("master", "master-2")]
        lease = {"dispatch_token": "new", "current_token": "new", "holder": host, "seat": "master@proof-failover"}
        token = {**lease, "masters": masters, "due_wait": 0.0}
        replies: dict[str, dict[str, Any]] = {
            "seed": {"lease_seconds": 30},
            "ready": {"holder": {"pid": 7}},
            "drain": {"orders": ["first", "second"]},
            "graceful": {"receipts": ["first", "second"], "host_reachable": True},
            "resume": token,
            "recover": token,
            "dispatch": token,
            "receive": {
                "receipts": [
                    {
                        "duty": duty,
                        "receipt": f"{duty} reply",
                        "delivery": f"{duty} due:slot:1",
                        "payload_sha256": "sum",
                    }
                    for duty in crons()
                ],
                "replies": [{"seat": seat, "receipt": "reply", "probe": "probe"} for seat in ("master", "master-2")],
            },
            "services": {name: {"receipt": f"{name} answered"} for name in ("bus", "herdr", "ledger")},
            "return": {"fenced": ["first", "second"], "stale_lease": "refused"},
        }
        return {"at": 1.0, "host": host, **replies[action]}

    def answer(self, args: tuple[str, ...]) -> str:
        if args[:2] == ("run", "-d"):
            name = f"{args[args.index('--hostname') + 1]}-{args[-1]}"
            self.states[name] = True
            self.connected.add(name)
            return f"{name}\n"
        if args[:2] == ("run", "--rm") or args[0] == "exec":
            host = "workstation" if args[0] == "exec" else args[args.index("--hostname") + 1]
            return json.dumps(self.host(host, args[-1]))
        if args[0] in ("kill", "stop", "start"):
            self.states[args[-1]] = args[0] == "start"
        if args[:2] == ("network", "disconnect"):
            self.connected.discard(args[-1])
        if args[:3] == RUNNING:
            return f"{str(self.states[args[3]]).lower()}\n"
        if args[0] == "inspect":
            return json.dumps(
                [inspected(name, self.states[name], ["net"] if name in self.connected else []) for name in args[1:]]
            )
        return "cluster\nnats\n" if args[0] == "ps" else ""

    def trace(self) -> list[str]:
        steps: list[str] = []
        for args in self.docker.calls:
            if args[0] == "run":
                steps.append(f"{args[1]} {args[args.index('--hostname') + 1]} {args[-1]}")
            elif args[0] == "exec":
                steps.append(f"exec {args[1]} {args[-1]}")
            elif args[0] == "ps" or args[0] == "inspect" and args[:3] != RUNNING:
                steps.append(args[0])
            else:
                steps.append(" ".join(args))
        return steps


STARTED = [
    "-d workstation heartbeat",
    "-d vm heartbeat",
    "-d fallback heartbeat",
    "--rm workstation seed",
    "-d workstation hold",
    "--rm vm ready",
]
HOLDER_STOPPED = ["kill workstation-hold", "network disconnect net workstation-hold"]
STATION_STOPPED = ["kill workstation-heartbeat", "network disconnect net workstation-heartbeat"]
HOLDER_STATE = "inspect --format {{.State.Running}} workstation-hold"
STEPS: dict[str, tuple[list[str], list[float]]] = {
    "silence": (
        [*HOLDER_STOPPED, *STATION_STOPPED, "--rm vm recover", "--rm vm receive", "inspect", "ps", HOLDER_STATE],
        [6.2],
    ),
    "drain": (
        [
            "--rm vm drain",
            "--rm workstation graceful",
            "stop --time 5 workstation-hold",
            "--rm vm resume",
            "inspect --format {{.State.Running}} workstation-heartbeat",
            "--rm vm receive",
            "inspect",
            "ps",
            HOLDER_STATE,
        ],
        [5.0],
    ),
    "scheduler-death": (
        [*HOLDER_STOPPED, "--rm vm dispatch", "--rm vm receive", "inspect", "ps", HOLDER_STATE],
        [3.0],
    ),
    "fallback": (
        [
            *HOLDER_STOPPED,
            *STATION_STOPPED,
            "--rm vm recover",
            "--rm vm receive",
            "kill vm-heartbeat",
            "network disconnect net vm-heartbeat",
            "--rm fallback recover",
            "--rm fallback receive",
            "inspect",
            "ps",
            HOLDER_STATE,
        ],
        [6.2, 4.2],
    ),
    "stale-return": (
        [
            *HOLDER_STOPPED,
            *STATION_STOPPED,
            "--rm vm recover",
            "--rm vm receive",
            "inspect",
            "ps",
            "network connect net workstation-heartbeat",
            "start workstation-heartbeat",
            "exec workstation-heartbeat return",
            HOLDER_STATE,
        ],
        [6.2],
    ),
}


@pytest.mark.parametrize("scenario", list(STEPS))
@pytest.mark.feature("workstation-failover-independent-drill")
def test_each_scenario_takes_its_own_steps_and_keeps_what_it_saw(docker: Docker, clock: Clock, scenario: str) -> None:
    world = World(docker, clock)
    observed = drill.Drill("net", "image", 3).exercise(scenario)
    steps, phases = STEPS[scenario]
    assert world.trace() == [*STARTED, *steps]
    assert observed.pop("phases") == pytest.approx(phases)
    assert observed.pop("due_waits") == [0.0] * len(phases)
    target = "fallback" if scenario == "fallback" else "vm"
    recovery = {"drain": "resume", "scheduler-death": "dispatch"}.get(scenario, "recover")
    assert observed == {
        "target": target,
        "isolation": {
            "shared": ["cluster", "nats"],
            "writable_mounts": [],
            "workstation": "reachable" if scenario in ("drain", "scheduler-death") else "killed and disconnected",
        },
        "seeded": world.host("workstation", "seed"),
        "recovered": world.host(target, recovery),
        "received": world.host(target, "receive"),
        "drain": {
            **world.host("vm", "drain"),
            **world.host("workstation", "graceful"),
            "source_reachable": True,
        }
        if scenario == "drain"
        else {},
        "return": world.host("workstation", "return") if scenario == "stale-return" else {},
        "death": {"container": "workstation-hold", "lease": {"pid": 7}, "running": False},
    }


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_dead_source_and_a_living_holder_are_reported_as_seen(docker: Docker, clock: Clock) -> None:
    world = World(docker, clock)
    seen = {"workstation-heartbeat": "false\n", "workstation-hold": "true\n"}
    docker.answer = lambda args: seen[args[3]] if args[:3] == RUNNING else world.answer(args)
    observed = drill.Drill("net", "image", 3).exercise("drain")
    assert observed["drain"]["source_reachable"] is False
    assert observed["death"]["running"] is True


def expected_rows(world: World, host: str) -> list[dict[str, Any]]:
    rows = {
        duty: {
            "duty": duty,
            "host": host,
            "source": "fixture",
            "status": "unproven",
            "command": "independent container contract",
            "output": "live activation observation required",
            "at": 5000.0,
            "details": {},
        }
        for duty in inventory()
    }

    def passed(duty: str, output: str, details: dict[str, Any]) -> None:
        rows[duty].update(status="passed", source="observed", output=output, details=details)

    recovered, received = world.host(host, "recover"), world.host(host, "receive")
    passed("scheduler", "lease holder dispatched pending occurrences", recovered)
    for receipt in received["receipts"]:
        details = {
            **receipt,
            "occurrence": f"{receipt['duty']} due",
            "disposition": "isolated equivalent occurrence; live duty execution remains required",
        }
        passed(f"cron:{receipt['duty']}", "independent host read payload and replied through inbox", details)
    for duty in ("payloads", "service:inbox"):
        passed(duty, "independent payload replies retained", {"receipt": received["receipts"]})
    for name in ("bus", "herdr", "ledger"):
        passed(f"service:{name}", "independent service answered", {"receipt": f"{name} answered"})
    for master in recovered["masters"]:
        rows[f"master:{master['seat']}"]["details"] = master
    return list(rows.values())


@pytest.mark.feature("workstation-failover-independent-drill")
def test_evidence_passes_only_what_the_hosts_answered(docker: Docker, clock: Clock) -> None:
    world = World(docker, clock)
    observed = {
        "target": "vm",
        "recovered": world.host("vm", "recover"),
        "received": world.host("vm", "receive"),
        "seeded": {"lease_seconds": 30},
        "phases": [2.0, 7.0, 3.0],
        "due_waits": [0.0, 0.0, 0.0],
        "drain": {"drain": 1},
        "return": {"return": 1},
        "death": {"death": 1},
        "isolation": {"isolation": 1},
    }
    record = drill.Drill("net", "image", 3).evidence("fallback", observed)
    assert record == {
        "scenario": "fallback",
        "lease_seconds": 30,
        "launch_seconds": 45,
        "elapsed": 7.0,
        "phases": [2.0, 7.0, 3.0],
        "due_waits": [0.0, 0.0, 0.0],
        "rows": expected_rows(world, "vm"),
        "drain": {"drain": 1},
        "return": {"return": 1},
        "death": {"death": 1},
        "seat_replies": observed["received"]["replies"],
        "isolation": {"isolation": 1},
    }
    assert world.trace() == ["--rm vm services"]
    planted = drill.Drill("net", "image", 3, "fixture-live").evidence("fallback", observed)
    brain = next(row for row in planted["rows"] if row["duty"] == "service:brain")
    assert (brain["status"], brain["source"]) == ("passed", "fixture")
    assert (brain["output"], brain["details"]) == ("fixture answer offered as live", {"receipt": "fixture-only"})
    short = drill.Drill("net", "image", 3, "missing-duty").evidence("fallback", observed)
    assert {duty for duty in inventory()} - {row["duty"] for row in short["rows"]} == {"cron:progress-email"}


@pytest.mark.parametrize("scenario", list(STEPS))
@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_healthy_run_is_graded_and_leaves_no_container(docker: Docker, clock: Clock, scenario: str) -> None:
    world = World(docker, clock)
    result = drill.Drill("net", "image", 3).run(scenario)
    unproven = ["login", "master:master", "master:master-2", "merge", "remote-control"]
    assert result["scenario"] == scenario
    assert result["grade"] == {
        "accepted": False,
        "unproven": [*unproven, "service:brain", "service:serena"],
        "rows": 17,
        "budget": 75.0,
    }
    started = ["workstation-heartbeat", "vm-heartbeat", "fallback-heartbeat", "workstation-hold"]
    assert world.trace()[-4:] == [f"rm -f -v {name}" for name in started]
    assert docker.options[-4:] == [options(False)] * 4


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_failed_run_still_removes_its_containers(docker: Docker, clock: Clock) -> None:
    world = World(docker, clock)
    docker.answer = lambda args: (1, "", "refused") if args[-1] == "seed" else world.answer(args)
    with pytest.raises(RuntimeError, match="(?m)^workstation seed: refused$"):
        drill.Drill("net", "image", 3).run("silence")
    assert world.trace()[-3:] == [
        "rm -f -v workstation-heartbeat",
        "rm -f -v vm-heartbeat",
        "rm -f -v fallback-heartbeat",
    ]


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_failed_receive_keeps_dispatch_state_and_step_times(docker: Docker, clock: Clock) -> None:
    world = World(docker, clock)
    docker.answer = lambda args: (
        (1, "", "missing payload receipt: observed 1 of 4") if args[-1] == "receive" else world.answer(args)
    )
    with pytest.raises(RuntimeError, match="missing payload receipt: observed 1 of 4") as failed:
        drill.Drill("net", "image", 3).run("silence")
    kept = json.loads(failed.value.__notes__[0])
    assert kept["dispatches"] == [{"host": "vm", "action": "recover", "result": world.host("vm", "recover")}]
    assert kept["steps"] == [
        "workstation seed 1.0s",
        "vm ready 1.0s",
        "vm recover 1.0s",
        "vm receive 1.0s",
    ]


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_recovery_over_its_budget_names_its_time_and_every_step(docker: Docker, clock: Clock) -> None:
    world = World(docker, clock)

    def answer(args: tuple[str, ...]) -> tuple[int, str, str] | str:
        if args[-1] == "resume":
            clock.sleep(80)
        return world.answer(args)

    docker.answer = answer
    with pytest.raises(EvidenceError) as refused:
        drill.Drill("net", "image", 3).run("drain")
    assert str(refused.value).startswith("recovery exceeded budget; phases 85.0s; steps workstation seed 1.0s, ")
    assert "vm drain 1.0s, workstation graceful 1.0s, vm resume 81.0s, vm receive 1.0s" in str(refused.value)


def late_answers(world: World, seconds: dict[str, float]) -> Callable[[tuple[str, ...]], tuple[int, str, str] | str]:
    def answer(args: tuple[str, ...]) -> tuple[int, str, str] | str:
        said = world.answer(args)
        if args[-1] not in seconds or args[:2] == ("run", "-d"):
            return said
        return json.dumps({**json.loads(said), "slowest_answer": seconds[args[-1]]})

    return answer


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_case_names_its_slowest_answer_and_the_step_that_waited(docker: Docker, clock: Clock) -> None:
    world = World(docker, clock)
    docker.answer = late_answers(world, {"seed": 0.2, "recover": 11.0, "receive": 3.0, "services": 0.1, "return": 1.5})
    result = drill.Drill("net", "image", 3).run("stale-return")
    assert result["slowest_answer"] == {"seconds": 11.0, "step": "vm recover"}
    assert result["grade"]["rows"] == 17
    assert "slowest_answer" not in json.dumps([result["rows"], result["return"]])


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_returning_host_is_measured_too(docker: Docker, clock: Clock) -> None:
    docker.answer = late_answers(World(docker, clock), {"recover": 2.0, "return": 9.0})
    result = drill.Drill("net", "image", 3).run("stale-return")
    assert result["slowest_answer"] == {"seconds": 9.0, "step": "returning return"}


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_late_answer_that_breaks_the_budget_is_named_and_still_red(docker: Docker, clock: Clock) -> None:
    late = late_answers(World(docker, clock), {"resume": 14.2})

    def answer(args: tuple[str, ...]) -> tuple[int, str, str] | str:
        if args[-1] == "resume":
            clock.sleep(80)
        return late(args)

    docker.answer = answer
    with pytest.raises(EvidenceError, match="^recovery exceeded budget; ") as refused:
        drill.Drill("net", "image", 3).run("drain")
    assert str(refused.value).endswith("; slowest answer 14.2s in vm resume; counted 85.0s")
    assert json.loads(refused.value.__notes__[0])["slowest_answer"] == {"seconds": 14.2, "step": "vm resume"}


def slow_recovery(
    docker: Docker, clock: Clock, seconds: float, due_wait: Any, host: str = "fallback", action: str = "recover"
) -> None:
    world = World(docker, clock)

    def answer(args: tuple[str, ...]) -> str:
        found = world.answer(args)
        if args[-1] != action or host not in args:
            return found
        clock.sleep(seconds)
        return json.dumps({**json.loads(found), "due_wait": due_wait})

    docker.answer = answer


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_wait_for_the_due_minute_is_no_recovery_time(docker: Docker, clock: Clock) -> None:
    slow_recovery(docker, clock, 74, 52)
    result = drill.Drill("net", "image", 3).run("fallback")
    assert result["phases"] == pytest.approx([6.2, 78.2])
    assert result["due_waits"] == [0.0, 52]
    assert result["elapsed"] == pytest.approx(26.2)
    assert result["grade"]["budget"] == 75.0


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_recovery_that_is_slow_by_itself_still_fails(docker: Docker, clock: Clock) -> None:
    slow_recovery(docker, clock, 130, 55)
    with pytest.raises(EvidenceError) as refused:
        drill.Drill("net", "image", 3).run("fallback")
    assert str(refused.value).startswith("recovery exceeded budget; phases 6.2s, 134.2s; steps workstation seed 1.0s, ")
    assert str(refused.value).endswith("; waited for a due minute 0.0s, 55.0s; counted 79.2s")


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize("due_wait", [None, "52", True, -0.1, 60.1, float("nan")])
def test_a_wait_that_cannot_be_true_fails_the_drill(docker: Docker, clock: Clock, due_wait: Any) -> None:
    slow_recovery(docker, clock, 1, due_wait)
    with pytest.raises(EvidenceError, match="^impossible wait for a due minute: "):
        drill.Drill("net", "image", 3).run("fallback")


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_single_recovery_is_measured_without_its_wait_too(docker: Docker, clock: Clock) -> None:
    slow_recovery(docker, clock, 130, 60, "vm", "dispatch")
    result = drill.Drill("net", "image", 3).run("scheduler-death")
    assert (result["due_waits"], result["elapsed"]) == ([60], pytest.approx(73))
    slow_recovery(docker, clock, 133, 60, "vm", "dispatch")
    with pytest.raises(EvidenceError, match="(?m)^recovery exceeded budget; .*; counted 76.0s$"):
        drill.Drill("net", "image", 3).run("scheduler-death")


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize("due_wait", [None, 61, 6])
def test_a_wait_longer_than_its_recovery_fails_the_drill(docker: Docker, clock: Clock, due_wait: Any) -> None:
    slow_recovery(docker, clock, 2, due_wait, "vm", "dispatch")
    with pytest.raises(
        EvidenceError, match=f"(?m)^impossible wait for a due minute: {due_wait} in a recovery of 5.0s$"
    ):
        drill.Drill("net", "image", 3).run("scheduler-death")


class Subject:
    """Stand in for the drill and record how it was built and run."""

    seen: list[tuple[Any, ...]] = []
    failure: Exception | None = None

    def __init__(self, *args: Any) -> None:
        self.args = args

    def run(self, scenario: str) -> dict[str, Any]:
        self.seen.append((*self.args, scenario))
        if self.failure is not None:
            raise self.failure
        return {"scenario": scenario, "grade": {"rows": 17}}

    def start(self, host: str) -> None:
        self.seen.append((*self.args, "start", host))


@pytest.fixture
def subject(monkeypatch: pytest.MonkeyPatch) -> type[Subject]:
    monkeypatch.setattr(Subject, "seen", [])
    monkeypatch.setattr(Subject, "failure", None)
    monkeypatch.setattr(drill, "Drill", Subject)
    return Subject


@pytest.mark.parametrize(
    ("fault", "error"),
    [
        ("local-path", RuntimeError("missing /workstation/payload.py here")),
        ("stale-lease", RuntimeError("so scheduler lost its dispatch lock now")),
        ("missing-receipt", RuntimeError("one missing payload receipt left")),
        ("fixture-live", EvidenceError("brain: fixture cannot prove live behavior")),
        ("missing-duty", EvidenceError("missing, duplicate or unknown inventory row; phases 1.0s")),
    ],
)
@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_planted_fault_is_red_only_for_its_own_reason(
    subject: type[Subject], monkeypatch: pytest.MonkeyPatch, fault: str, error: Exception
) -> None:
    monkeypatch.setattr(subject, "failure", error)
    assert drill.fault_run("net", "image", 6, fault) == {"fault": fault, "result": "red", "reason": str(error)}
    assert subject.seen == [("net", "image", 6, fault, "scheduler-death")]
    monkeypatch.setattr(subject, "failure", RuntimeError("another cause"))
    with pytest.raises(RuntimeError, match="^another cause$"):
        drill.fault_run("net", "image", 6, fault)
    monkeypatch.setattr(subject, "failure", None)
    with pytest.raises(RuntimeError, match=f"^{fault} planted fault unexpectedly passed$"):
        drill.fault_run("net", "image", 6, fault)


@pytest.mark.feature("workstation-failover-independent-drill")
def test_cleanup_removes_only_what_carries_the_label(docker: Docker) -> None:
    docker.answer = lambda args: "one\ntwo\n" if args[1] == "ls" else ""
    drill.cleanup_resources("net")
    label = ("--filter", "label=agentihooks.failover=net")
    listing = {"text": True, "capture_output": True, "timeout": 20}
    removal = {"check": False, "capture_output": True, "timeout": 30}
    assert docker.calls == [
        ("container", "ls", "-q", "-a", *label),
        ("container", "rm", "-f", "-v", "one", "two"),
        ("network", "ls", "-q", *label),
        ("network", "rm", "one", "two"),
    ]
    assert docker.options == [listing, removal, listing, removal]
    docker.calls.clear()
    docker.answer = lambda args: ""
    drill.cleanup_resources("net")
    assert [call[1] for call in docker.calls] == ["ls", "ls"]


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_signal_halts_the_drill_and_cleans_up(docker: Docker, monkeypatch: pytest.MonkeyPatch) -> None:
    handlers: dict[int, Callable[[int, Any], None]] = {}
    cleaned: list[str] = []
    monkeypatch.setattr(drill.signal, "signal", handlers.__setitem__)
    monkeypatch.setattr(drill, "cleanup_resources", cleaned.append)
    drill.install_cleanup("net")
    assert set(handlers) == {signal.SIGTERM, signal.SIGINT}
    for number, code in ((signal.SIGTERM, 143), (signal.SIGINT, 130)):
        drill.HALTED.clear()
        with pytest.raises(SystemExit) as stopped:
            handlers[number](number, None)
        assert stopped.value.code == code
        assert drill.HALTED.is_set()
    assert cleaned == ["net", "net"]


COMMON = ("run", "-d", "--network", "net", "--label", "agentihooks.failover=net", "--label")
ONCE = ("run", "--rm", "--network", "net", "--label", "agentihooks.failover=net", "--entrypoint")
NATS = (
    *COMMON,
    *("agentihooks.failover.service=nats", "--network-alias", "nats"),
    *("--entrypoint", "sh", "mirror.gcr.io/library/nats:2.15.4-alpine", "-c"),
    'for port in $(seq 4222 4232); do nats-server --jetstream --port "$port" --store_dir "/tmp/$port" & done; wait',
)
CLUSTER = (
    *COMMON,
    *("agentihooks.failover.service=cluster", "--network-alias", "cluster", "--hostname", "cluster"),
    *("--tmpfs", "/data:mode=1777", "--tmpfs", "/tmp"),
    *("-e", "AGENTIHOOKS_DEPLOYMENT=local", "-e", "LEDGER_DIR=/data", "-e", "LEDGER_HOST=0.0.0.0"),
    *("-e", "LEDGER_PORT=8765", "-e", "SWARM_RELOAD=0", "-e", "SWARM_ALLOWED_HOSTS=cluster:8765"),
    *("-e", "AGENTIHOOKS_BUS=nats", "-e", "AGENTIHOOKS_BUS_URL=nats://nats:4222"),
    *("-e", "AGENTIHOOKS_SWARM_STORE=records", "-e", "AGENTIHOOKS_SWARM_STORE_CREATE=1"),
    *("--entrypoint", "python", "image", "-m", "workstation_failover.services"),
)
STATE = (*RUNNING, "cluster-id")
HEALTH = "import urllib.request; urllib.request.urlopen('http://cluster:8765/healthz', timeout=2).read()"
PROBE = (*ONCE, "python", "image", "-c", HEALTH)
LOGS = ("logs", "cluster-id")


def services(docker: Docker, probes: list[int], running: str = "true\n") -> None:
    codes = iter(probes)

    def answer(args: tuple[str, ...]) -> tuple[int, str, str] | str:
        if args == PROBE:
            return next(codes), "", ""
        return {NATS: "nats-id\n", CLUSTER: "cluster-id\n", STATE: running, LOGS: (0, LONG, "c" + "d" * 3000)}.get(
            args, ""
        )

    docker.answer = answer


@pytest.mark.feature("workstation-failover-independent-drill")
def test_services_start_and_are_awaited_until_both_answer(docker: Docker, clock: Clock, tmp_path: Path) -> None:
    services(docker, [1, 0])
    drill.start_services("net", "image", tmp_path)
    assert docker.calls == [NATS, CLUSTER, *([STATE, PROBE] * 2)]
    assert docker.options == [options(True)] * 2 + [options(True), options(False)] * 2
    assert clock.now == 100.2


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_message_server_log_is_kept_from_its_start(docker: Docker, clock: Clock, tmp_path: Path) -> None:
    services(docker, [], "false\n")
    with pytest.raises(RuntimeError, match="^isolated cluster exited"):
        drill.start_services("net", "image", tmp_path)
    command = ["docker", "logs", "--follow", "--timestamps", "nats-id"]
    kept = tmp_path / "message-server.log"
    assert docker.followed == [(command, str(kept), subprocess.STDOUT, 1)]
    assert kept.is_file()


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize(("stuck", "ends"), [(False, ["wait 10"]), (True, ["wait 10", "kill", "wait 10"])])
def test_cleanup_ends_the_server_and_reads_its_log_out_first(
    docker: Docker, tmp_path: Path, capsys: pytest.CaptureFixture[str], stuck: bool, ends: list[str]
) -> None:
    docker.follower.stuck = stuck
    drill.follow_log("nats-id", tmp_path / "message-server.log")
    drill.cleanup_resources("net")
    assert [call[:2] for call in docker.calls] == [("kill", "nats-id"), ("container", "ls"), ("network", "ls")]
    assert docker.options[0] == {"check": False, "capture_output": True, "timeout": 10}
    assert docker.follower.ends == ends
    assert ("may miss its last lines" in capsys.readouterr().err) is stuck
    drill.cleanup_resources("net")
    assert docker.follower.ends == ends


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize("halted", [False, True])
def test_cleanup_redacts_the_final_server_log_and_keeps_errors(
    docker: Docker, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, halted: bool
) -> None:
    from hooks.secrets import scan

    monkeypatch.setenv("SECRETS_MODE", "off")
    kept = tmp_path / "message-server.log"
    drill.follow_log("nats-id", kept)
    fake_token = "ghp_" + "A" * 36
    fake_strict = "xoxb-" + "1234567890-abcdef"
    fake_generic = "supersecretpassword"
    lines = (
        "2026-12-28T07:00:00Z server error: connection refused\n"
        "recovery took 2.5 seconds\n"
        f"{fake_token}\n{fake_strict}\n"
        f"password: {fake_generic}\n"
        "REDIS_PASSWORD=x\n"
    )

    def ended(timeout: float) -> int:
        kept.write_text(lines)
        return 0

    monkeypatch.setattr(docker.follower, "wait", ended)
    if halted:
        drill.HALTED.set()
    drill.cleanup_resources("net")
    text = kept.read_text()
    assert text.startswith("2026-12-28T07:00:00Z server error: connection refused\nrecovery took 2.5 seconds\n")
    assert not scan(text, mode="strict")
    assert not scan(text, mode="memory")
    assert fake_token not in text
    assert fake_strict not in text
    assert fake_generic not in text
    assert "REDIS_PASSWORD=x" not in text


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize("failure", ["read", "redact", "write"])
def test_failed_log_redaction_drops_raw_evidence_and_finishes_cleanup(
    docker: Docker, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: str
) -> None:
    kept = tmp_path / "message-server.log"
    drill.follow_log("nats-id", kept)
    fake_token = "ghp_" + "B" * 36
    kept.write_text(fake_token)

    def fail(*args: object, **kwargs: object) -> str:
        raise RuntimeError(fake_token)

    if failure == "redact":
        monkeypatch.setattr("hooks.secrets.redact", fail)
    else:
        monkeypatch.setattr(Path, f"{failure}_text", fail)
    drill.cleanup_resources("net")
    assert not kept.exists()
    output = capsys.readouterr()
    assert "message server log removed" in output.err
    assert fake_token not in output.out + output.err
    assert [call[:2] for call in docker.calls] == [("kill", "nats-id"), ("container", "ls"), ("network", "ls")]


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize("stage", ["wait", "write"])
def test_a_signal_during_log_cleanup_keeps_only_redacted_evidence(
    docker: Docker, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    handlers: dict[int, Callable[[int, Any], None]] = {}
    monkeypatch.setattr(drill.signal, "signal", handlers.__setitem__)
    drill.install_cleanup("net")
    kept = tmp_path / "message-server.log"
    drill.follow_log("nats-id", kept)
    fake_token = "ghp_" + "C" * 36
    error = "2026-12-28T07:00:00Z server error: connection refused\n"
    kept.write_text(error + fake_token)
    interrupted = False
    write_text = Path.write_text

    def interrupt() -> None:
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            handlers[signal.SIGTERM](signal.SIGTERM, None)

    def ended(timeout: float) -> int:
        if stage == "wait":
            interrupt()
        return 0

    def write(path: Path, text: str, *args: Any, **kwargs: Any) -> int:
        if stage == "write":
            interrupt()
        return write_text(path, text, *args, **kwargs)

    monkeypatch.setattr(docker.follower, "wait", ended)
    monkeypatch.setattr(Path, "write_text", write)
    with pytest.raises(SystemExit) as stopped:
        drill.cleanup_resources("net")
    assert stopped.value.code == 143
    assert kept.read_text().startswith(error)
    assert fake_token not in kept.read_text()
    assert not drill.FOLLOWED
    assert ("container", "ls", "-q", "-a", "--filter", "label=agentihooks.failover=net") in docker.calls


@pytest.mark.feature("workstation-failover-independent-drill")
def test_failed_log_redaction_truncates_if_removal_fails(
    docker: Docker, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    kept = tmp_path / "message-server.log"
    drill.follow_log("nats-id", kept)
    fake_token = "ghp_" + "D" * 36
    kept.write_text(fake_token)

    def fail_redaction(*args: object, **kwargs: object) -> str:
        raise RuntimeError(fake_token)

    def fail_removal(*args: object, **kwargs: object) -> None:
        raise OSError("planted removal failure")

    monkeypatch.setattr("hooks.secrets.redact", fail_redaction)
    monkeypatch.setattr(Path, "unlink", fail_removal)
    drill.cleanup_resources("net")
    assert kept.read_bytes() == b""
    output = capsys.readouterr()
    assert "message server log removed" in output.err
    assert fake_token not in output.out + output.err
    assert not drill.FOLLOWED
    assert [call[:2] for call in docker.calls] == [("kill", "nats-id"), ("container", "ls"), ("network", "ls")]


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_message_server_that_never_starts_leaves_an_empty_log(docker: Docker, tmp_path: Path) -> None:
    def refused(args: tuple[str, ...]) -> str:
        raise subprocess.CalledProcessError(125, "docker")

    docker.answer = refused
    with pytest.raises(subprocess.CalledProcessError):
        drill.start_services("net", "image", tmp_path)
    assert (tmp_path / "message-server.log").read_text() == ""


FAKE_DOCKER = """#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
until_removed() { for _ in {1..400}; do [[ -e removed ]] && return; sleep 0.05; done; }
case "$*" in
  "logs --follow"*)
    echo "first line"
    for _ in {1..400}; do
      [[ -e removed ]] && exit
      if [[ -e killed ]]; then
        sleep 0.3
        [[ -e removed ]] || echo "last line"
        exit
      fi
      sleep 0.05
    done ;;
  "kill server") touch killed ;;
  "container ls"*) echo server ;;
  "container rm"*) touch removed ;;
  inspect*) echo true ;;
  *service=nats*) echo server ;;
  *workstation_failover.services*) echo cluster ;;
  *workstation_failover.host*)
    if [[ "$ENDING" == signal ]]; then
      mkdir signalled 2>/dev/null && kill -TERM "$PPID"
      until_removed
    fi
    exit 1 ;;
esac
"""


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize(("ending", "code"), [("failure", 1), ("signal", 143)])
def test_a_run_that_ends_early_keeps_the_server_log_to_its_last_line(tmp_path: Path, ending: str, code: int) -> None:
    root = Path(__file__).resolve().parents[2]
    commands, output = tmp_path / "bin", tmp_path / "evidence"
    commands.mkdir()
    (commands / "docker").write_text(FAKE_DOCKER)
    (commands / "docker").chmod(0o755)
    result = subprocess.run(
        [drill.sys.executable, "-m", "scripts.packaging.failover_drill", "--output", str(output)],
        cwd=root.parent if root.name == "mutants" else root,
        env={
            "PATH": f"{commands}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "SWARM_SMOKE_IMAGE": "image",
            "ENDING": ending,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == code, result.stderr
    assert (output / "message-server.log").read_text().splitlines() == ["first line", "last line"]
    readings = (output / "machine-load.jsonl").read_text().splitlines()
    assert "loadavg" in json.loads(readings[0])


class Seconds:
    def __init__(self, rounds: int) -> None:
        self.left = rounds
        self.waits: list[float] = []

    def wait(self, seconds: float) -> bool:
        self.waits.append(seconds)
        self.left -= 1
        return self.left == 0


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_machine_load_is_read_every_second_until_stopped(
    clock: Clock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    system = tmp_path / "proc"
    (system / "pressure").mkdir(parents=True)
    (system / "loadavg").write_text("9.50 4.00 2.00 3/900 77\n")
    (system / "pressure/io").write_text("some avg10=61.00\nfull avg10=40.00\n")
    (system / "pressure/cpu").write_text("some avg10=2.00\n")
    monkeypatch.setattr(drill, "SYSTEM", system)
    stopped = Seconds(2)
    drill.watch_load(tmp_path / "machine-load.jsonl", stopped.wait)
    reading = {
        "at": 5000.0,
        "loadavg": "9.50 4.00 2.00 3/900 77",
        "pressure/cpu": "some avg10=2.00",
        "pressure/io": "some avg10=61.00\nfull avg10=40.00",
        "pressure/memory": "unreadable: No such file or directory",
    }
    kept = (tmp_path / "machine-load.jsonl").read_text().splitlines()
    assert [json.loads(line) for line in kept] == [reading, reading]
    assert stopped.waits == [1, 1]


@pytest.mark.feature("workstation-failover-independent-drill")
def test_an_exited_cluster_ends_the_wait_with_its_logs(docker: Docker, clock: Clock, tmp_path: Path) -> None:
    services(docker, [], "false\n")
    with pytest.raises(RuntimeError) as failed:
        drill.start_services("net", "image", tmp_path)
    assert str(failed.value) == f"isolated cluster exited: {'b' * 3000} {'d' * 3000}"
    assert docker.calls[-1] == LOGS
    assert docker.options[-1] == options(False)


@pytest.mark.feature("workstation-failover-independent-drill")
def test_silent_services_are_refused_at_the_deadline(docker: Docker, clock: Clock, tmp_path: Path) -> None:
    services(docker, [1] * 200)
    with pytest.raises(RuntimeError) as failed:
        drill.start_services("net", "image", tmp_path)
    assert str(failed.value) == f"isolated services did not become ready: {'b' * 3000} {'d' * 3000}"
    assert clock.now == 130.0
    assert docker.calls[-1] == LOGS
    assert docker.options[-1] == options(False)


class Pool:
    sizes: list[int] = []

    def __init__(self, max_workers: int) -> None:
        self.sizes.append(max_workers)

    def __enter__(self) -> "Pool":
        return self

    def __exit__(self, *raised: object) -> None:
        return None

    def submit(self, call: Callable[..., Any], *args: Any) -> SimpleNamespace:
        return SimpleNamespace(result=lambda: call(*args))


CLEAN = ["silence", "drain", "scheduler-death", "fallback", "stale-return"]
FAULTS = ["local-path", "stale-lease", "missing-receipt", "fixture-live", "missing-duty"]


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_suite_runs_every_case_in_parallel_and_keeps_its_evidence(
    subject: type[Subject], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    planted: list[tuple[Any, ...]] = []
    monkeypatch.setattr(Pool, "sizes", [])
    monkeypatch.setattr(drill, "ThreadPoolExecutor", Pool)
    monkeypatch.setattr(drill, "fault_run", lambda *args: planted.append(args) or {"result": "red", "fault": args[3]})
    drill.suite("net", "image", tmp_path)
    assert Pool.sizes == [10]
    assert subject.seen == [("net", "image", index, name) for index, name in enumerate(CLEAN, 1)]
    assert planted == [("net", "image", index, fault) for index, fault in enumerate(FAULTS, 6)]
    assert sorted(path.name for path in tmp_path.glob("*.json")) == sorted(f"{case}.json" for case in CLEAN + FAULTS)
    kept = '{\n  "result": "red",\n  "fault": "stale-lease"\n}\n'
    assert (tmp_path / "stale-lease.json").read_text() == kept
    lines = [f'{{"case": "{case}", "result": {{"rows": 17}}}}' for case in CLEAN]
    lines += [f'{{"case": "{fault}", "result": {{"fault": "{fault}", "result": "red"}}}}' for fault in FAULTS]
    assert capsys.readouterr().out.splitlines() == lines


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_suite_reports_every_failed_case_after_all_have_run(
    subject: type[Subject], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(drill, "ThreadPoolExecutor", Pool)
    monkeypatch.setattr(subject, "failure", RuntimeError("broken"))
    monkeypatch.setattr(drill, "fault_run", lambda *args: {"result": "red"})
    with pytest.raises(RuntimeError) as failed:
        drill.suite("net", "image", tmp_path)
    assert str(failed.value) == "\n".join(f"{case}: broken" for case in CLEAN)
    assert json.loads((tmp_path / "silence.json").read_text()) == {"error": "broken"}
    assert len(list(tmp_path.glob("*.json"))) == 10


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_suite_retains_failure_diagnostics_in_its_artifact(
    subject: type[Subject], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    error = RuntimeError("missing payload receipt: observed 1 of 4")
    note = json.dumps({"steps": ["fallback receive 1.0s"], "dispatches": [{"fired": 1}]})
    error.add_note(note)
    monkeypatch.setattr(subject, "failure", error)
    monkeypatch.setattr(drill, "ThreadPoolExecutor", Pool)
    monkeypatch.setattr(drill, "fault_run", lambda *args: {"result": "red"})
    with pytest.raises(RuntimeError, match="missing payload receipt: observed 1 of 4"):
        drill.suite("net", "image", tmp_path)
    kept = json.loads((tmp_path / "fallback.json").read_text())
    assert kept == {"error": str(error), "diagnostics": [note]}


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_interruption_proof_kills_a_real_run_and_finds_nothing_left(
    docker: Docker, named: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("FAILOVER_MARKER", "kept")
    docker.answer = lambda args: (143, "", "") if args[0] == drill.sys.executable else ""
    drill.cleanup_proof("image", tmp_path)
    name = f"failover-interrupt-{named}"
    label = ("--filter", f"label=agentihooks.failover={name}")
    python = (drill.sys.executable, "-m", "scripts.packaging.failover_drill")
    listings = [("container", "ls", "-q", "-a", *label), ("network", "ls", "-q", *label)]
    assert docker.calls == [(*python, "--output", str(tmp_path), "--interrupt-proof"), *listings, *listings]
    assert docker.options[0] == {
        "env": {**os.environ, "FAILOVER_DRILL_NAME": name},
        "text": True,
        "capture_output": True,
        "timeout": 45,
    }
    proof = (tmp_path / "interruption.json").read_text()
    assert proof == '{"signal": "SIGTERM", "exit": 143, "remaining": 0}\n'


@pytest.mark.parametrize("kind", ["container", "network"])
@pytest.mark.feature("workstation-failover-independent-drill")
def test_an_interruption_that_leaks_is_refused_and_cleaned(docker: Docker, tmp_path: Path, kind: str) -> None:
    docker.answer = lambda args: (143, "", "") if args[0] == drill.sys.executable else "left\n" * (args[0] == kind)
    with pytest.raises(RuntimeError, match=f"^interruption leaked a {kind}$"):
        drill.cleanup_proof("image", tmp_path)
    assert any(call[:2] == (kind, "rm") and call[-1] == "left" for call in docker.calls)
    assert list(tmp_path.glob("*.json")) == []


@pytest.mark.feature("workstation-failover-independent-drill")
def test_an_interruption_with_the_wrong_exit_is_refused(docker: Docker, tmp_path: Path) -> None:
    docker.answer = lambda args: (1, "", "a" + "b" * 2000) if args[0] == drill.sys.executable else ""
    with pytest.raises(RuntimeError) as failed:
        drill.cleanup_proof("image", tmp_path)
    assert str(failed.value) == "interruption proof exited 1: " + "b" * 2000
    assert [call[:2] for call in docker.calls[1:]] == [("container", "ls"), ("network", "ls")]


@pytest.fixture
def stages(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    seen: list[tuple[Any, ...]] = []
    for stage in (
        "install_cleanup",
        "start_services",
        "suite",
        "automation_proof",
        "cleanup_resources",
        "cleanup_proof",
    ):
        monkeypatch.setattr(drill, stage, lambda *args, stage=stage: seen.append((stage, *args)))
    monkeypatch.setenv("SWARM_SMOKE_IMAGE", "image")
    monkeypatch.delenv("FAILOVER_DRILL_NAME", raising=False)
    return seen


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_command_runs_the_drill_then_its_interruption_proof(
    docker: Docker, named: str, stages: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output, name = tmp_path / "deep" / "evidence", f"failover-{named}"
    monkeypatch.setattr("sys.argv", ["failover_drill", "--output", str(output)])
    drill.main()
    assert output.is_dir()
    assert docker.calls == [
        ("network", "create", "--internal", "--label", f"agentihooks.failover={name}", name),
    ]
    assert stages == [
        ("install_cleanup", name),
        ("start_services", name, "image", output),
        ("suite", name, "image", output),
        ("automation_proof", name, "image", output),
        ("cleanup_resources", name),
        ("cleanup_proof", "image", output),
    ]
    stages.clear()
    monkeypatch.setenv("FAILOVER_DRILL_NAME", "given")
    drill.main()
    assert stages[0] == ("install_cleanup", "given")


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_failed_suite_is_cleaned_and_skips_the_interruption_proof(
    docker: Docker, named: str, stages: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def broken(*args: Any) -> None:
        raise RuntimeError("broken")

    monkeypatch.setattr(drill, "suite", broken)
    monkeypatch.setattr("sys.argv", ["failover_drill", "--output", str(tmp_path)])
    with pytest.raises(RuntimeError, match="^broken$"):
        drill.main()
    assert stages[-1] == ("cleanup_resources", f"failover-{named}")
    readings = (tmp_path / "machine-load.jsonl").read_text().splitlines()
    assert "loadavg" in json.loads(readings[0])
    assert not [thread for thread in threading.enumerate() if thread.name == "machine-load"]


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_interrupted_command_starts_one_host_and_signals_itself(
    docker: Docker,
    subject: type[Subject],
    stages: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    signals: list[tuple[int, int]] = []
    monkeypatch.setattr(drill.os, "kill", lambda *args: signals.append(args))
    monkeypatch.setenv("FAILOVER_DRILL_NAME", "given")
    monkeypatch.setattr("sys.argv", ["failover_drill", "--output", str(tmp_path), "--interrupt-proof"])
    drill.main()
    assert subject.seen == [("given", "image", 0, "start", "workstation")]
    assert signals == [(os.getpid(), signal.SIGTERM)]
    assert stages == [("install_cleanup", "given"), ("cleanup_resources", "given")]


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_command_requires_an_output_folder(
    docker: Docker, stages: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.argv", ["failover_drill"])
    with pytest.raises(SystemExit) as refused:
        drill.main()
    assert refused.value.code == 2
    assert stages == []


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_command_starts_with_the_standard_library_alone(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [drill.sys.executable, "-S", "-m", "scripts.packaging.failover_drill", "--help"],
        cwd=root.parent if root.name == "mutants" else root,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert (result.returncode, result.stderr) == (0, "")
    assert "--output" in result.stdout
