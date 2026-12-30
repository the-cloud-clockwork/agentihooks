import importlib
import json
import shlex
import subprocess
from collections.abc import Callable
from types import ModuleType
from typing import cast

import pytest

from hooks.context.kubectl_mutation_guard import _service_pod_programs
from scripts import pod_code
from scripts.cli_delegates import delegated_cli

POD = "agentihooks-swarm-hub-test"
PACKAGES = "Name: agentihooks\nVersion: 2.17.9999\nName: redis\nVersion: 7.1.0\n"
STAT = "1 (hub (work)) " + " ".join(["S", *(["0"] * 10), "12", "8", *(["0"] * 10)]) + "\n"
COUNTERS = STAT + "100 200 3\n400 500 6\n100000 100000\nusage_usec 100\nnr_throttled 2\n"


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> tuple[list[list[str]], dict[str, bytes | int]]:
    calls: list[list[str]] = []
    replies: dict[str, bytes | int] = {
        "versions": PACKAGES.encode(),
        "threads": b"1\n2\n",
        "counters": COUNTERS.encode(),
    }

    def run(command: list[str]) -> subprocess.CompletedProcess[bytes]:
        calls.append(command)
        if command[1] == "get":
            data = {
                "items": [
                    {
                        "metadata": {"name": POD},
                        "spec": {"containers": [{"name": "hub", "image": f"{pod_code.IMAGE}:test"}]},
                    }
                ]
                if not replies.get("empty")
                else []
            }
            return subprocess.CompletedProcess(command, 0, json.dumps(data).encode(), b"")
        program = command[command.index("--") + 1]
        key = {"find": "versions", "ls": "threads", "cat": "counters"}[program]
        return subprocess.CompletedProcess(
            command, int(replies.get("failed", 0)), cast(bytes, replies[key]), b"private failure detail"
        )

    monkeypatch.setattr(pod_code, "_run", run)
    return calls, replies


@pytest.fixture
def reader() -> ModuleType:
    return importlib.import_module("scripts.pod_read")


@pytest.mark.feature("service-pod-native-reads")
def test_versions_come_from_service_metadata_and_use_only_native_reads(
    reader: ModuleType, cluster: tuple[list[list[str]], dict[str, bytes | int]], capsys: pytest.CaptureFixture[str]
) -> None:
    calls, _ = cluster
    assert reader.main(["versions"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "pod": POD,
        "container": "hub",
        "versions": {"agentihooks": "2.17.9999", "redis": "7.1.0"},
    }
    assert all(not _service_pod_programs(shlex.join(command)) for command in calls)
    assert calls[-1][-7:] == ["-exec", "grep", "-h", "-E", "^(Name|Version):", "{}", "+"]


@pytest.mark.feature("service-pod-native-reads")
def test_threads_report_native_counters_without_assuming_the_host_clock(
    reader: ModuleType, cluster: tuple[list[list[str]], dict[str, bytes | int]], capsys: pytest.CaptureFixture[str]
) -> None:
    calls, _ = cluster
    assert reader.main(["threads", "--pid", "1"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data == {
        "pod": POD,
        "container": "hub",
        "pid": 1,
        "process_cpu_ticks": 20,
        "threads": {
            "1": {"ran_ns": 100, "runnable_wait_ns": 200, "timeslices": 3},
            "2": {"ran_ns": 400, "runnable_wait_ns": 500, "timeslices": 6},
        },
        "cgroup": {"cpu.max": "100000 100000", "cpu.stat": {"usage_usec": 100, "nr_throttled": 2}},
    }
    assert all(not _service_pod_programs(shlex.join(command)) for command in calls)
    assert calls[-1][-5:] == [
        "/proc/1/stat",
        "/proc/1/task/1/schedstat",
        "/proc/1/task/2/schedstat",
        "/sys/fs/cgroup/cpu.max",
        "/sys/fs/cgroup/cpu.stat",
    ]


@pytest.mark.feature("service-pod-native-reads")
@pytest.mark.parametrize(
    "listed",
    [
        b"",
        b"../environ\n",
        b"0\n",
        b"1\n1\n",
        b"12345678901234567890\n",
        b"\n".join(str(n).encode() for n in range(1, 258)),
    ],
)
def test_thread_names_and_fanout_are_bounded_before_reading_any_counters(
    reader: ModuleType,
    cluster: tuple[list[list[str]], dict[str, bytes | int]],
    capsys: pytest.CaptureFixture[str],
    listed: bytes,
) -> None:
    calls, replies = cluster
    replies["threads"] = listed
    assert reader.main(["threads"]) == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert "unread" in output.err
    assert all("cat" not in call for call in calls)


@pytest.mark.feature("service-pod-native-reads")
@pytest.mark.parametrize(
    ("mode", "key", "answer"),
    [
        ("versions", "versions", b""),
        ("versions", "versions", b"Name: x\nVersion: secret value\n"),
        ("threads", "counters", STAT.encode()),
        ("threads", "counters", COUNTERS.replace("100 200 3", "-1 200 3").encode()),
    ],
)
def test_malformed_or_vanished_reads_never_become_a_successful_empty_answer(
    reader: ModuleType,
    cluster: tuple[list[list[str]], dict[str, bytes | int]],
    capsys: pytest.CaptureFixture[str],
    mode: str,
    key: str,
    answer: bytes,
) -> None:
    _, replies = cluster
    replies[key] = answer
    assert reader.main([mode]) == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert "unread" in output.err
    assert "secret value" not in output.err


@pytest.mark.feature("service-pod-native-reads")
def test_failed_exec_is_unread_without_printing_remote_output(
    reader: ModuleType, cluster: tuple[list[list[str]], dict[str, bytes | int]], capsys: pytest.CaptureFixture[str]
) -> None:
    _, replies = cluster
    replies["failed"] = 1
    assert reader.main(["versions"]) == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert "unread" in output.err
    assert "private failure detail" not in output.err


@pytest.mark.feature("service-pod-native-reads")
def test_no_matching_service_container_is_not_a_pass(
    reader: ModuleType, cluster: tuple[list[list[str]], dict[str, bytes | int]], capsys: pytest.CaptureFixture[str]
) -> None:
    _, replies = cluster
    replies["empty"] = 1
    assert reader.main(["versions"]) == 2
    assert "no running container" in capsys.readouterr().err


@pytest.mark.feature("service-pod-native-reads")
def test_pod_and_namespace_selection_stays_with_the_existing_service_boundary(
    reader: ModuleType, cluster: tuple[list[list[str]], dict[str, bytes | int]], capsys: pytest.CaptureFixture[str]
) -> None:
    calls, _ = cluster
    assert reader.main(["versions", "--namespace", "swarm-quick", "--pod", POD]) == 0
    assert "swarm-quick" in calls[0]
    assert calls[1][2:8] == [POD, "-n", "swarm-quick", "-c", "hub", "--"]
    capsys.readouterr()
    calls.clear()
    assert reader.main(["versions", "--pod", "another-pod"]) == 2
    assert len(calls) == 1


@pytest.mark.feature("service-pod-native-reads")
@pytest.mark.parametrize("pid", ["0", "-1", "1/../../environ", "999999999999999999999"])
def test_invalid_pid_is_rejected_before_any_cluster_call(
    reader: ModuleType, cluster: tuple[list[list[str]], dict[str, bytes | int]], pid: str
) -> None:
    calls, _ = cluster
    with pytest.raises(SystemExit) as stopped:
        reader.main(["threads", "--pid", pid])
    assert stopped.value.code == 2
    assert calls == []


@pytest.mark.feature("service-pod-native-reads")
def test_the_public_cli_delegates_to_the_bounded_reader(reader: ModuleType) -> None:
    command: Callable[[list[str]], int] | None = delegated_cli(["pod-read"])
    assert command is reader.main
