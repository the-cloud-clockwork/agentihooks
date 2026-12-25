from pathlib import Path
from typing import Any

import pytest

from hooks.context.kubectl_mutation_guard import check_kubectl_mutation
from hooks.hook_manager import BlockAction
from hooks.observability import otel
from scripts.gates import log

NAME = "engineer@abc123-0001"
HUB = "agentihooks-swarm-hub-0"
IN_HUB = f"kubectl -n agentihooks-swarm exec {HUB}"


@pytest.fixture(autouse=True)
def events(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[tuple[str, dict[str, Any]]]:
    seen: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(log, "swarm_home", lambda: tmp_path)
    monkeypatch.setattr(otel, "emit_event", lambda name, attributes: seen.append((name, attributes)))
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "rig")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", NAME)
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "t7")
    return seen


def _run(command: str) -> None:
    check_kubectl_mutation({"session_id": "s1", "tool_name": "Bash", "tool_input": {"command": command}})


def _reason(program: str, namespace: str = "agentihooks-swarm", pod: str = HUB) -> str:
    return (
        f"{program} started through kubectl exec in {namespace}/{pod}, inside the memory limit of that service; "
        "run it in a separate pod or job with its own memory limit"
    )


@pytest.mark.feature("service-pod-program-logged")
def test_a_program_leaves_one_observe_row_and_one_event_and_is_allowed(
    events: list[tuple[str, dict[str, Any]]],
) -> None:
    _run(f"{IN_HUB} -c hub -- python3 -c 'import gc; print(len(gc.get_objects()))'")
    (row,) = log.recent("rig")
    assert {key: value for key, value in row.items() if key != "at"} == {
        "gate": "service-pod-program",
        "kind": "observe",
        "agent": NAME,
        "task": "t7",
        "tool": "Bash",
        "reason": _reason("python3"),
    }
    assert events == [
        (
            "agentihooks.guardrail.kubectl_mutation_detected",
            {
                "session.id": "s1",
                "rule": "service-pod-program",
                "namespace": "agentihooks-swarm",
                "pod": HUB,
                "program": "python3",
                "action": "observe",
                "reason": _reason("python3"),
            },
        )
    ]


@pytest.mark.feature("service-pod-program-logged")
@pytest.mark.parametrize(
    ("command", "program"),
    [
        (f"{IN_HUB} -- env A=1 /opt/venv/bin/python -m scripts.x", "python"),
        (f"{IN_HUB} -i -- python - <<'EOF'\nimport os\nEOF", "python"),
        (f"{IN_HUB} -- sh -c 'ls /tmp; python3.12 x.py'", "python3.12"),
        (f"{IN_HUB} -it -- bash", "bash"),
        (f"{IN_HUB} -- /app/diagnose.sh", "diagnose.sh"),
        (f"X=$({IN_HUB} -- python x.py)", "python"),
        (f"kubectl --context=home exec --namespace=agentihooks-swarm -c hub {HUB} -- python x.py", "python"),
        (f"timeout 60 kubectl --context home exec -n agentihooks-swarm pod/{HUB} -- python x.py", "python"),
    ],
)
def test_each_way_to_start_a_program_is_logged_once(command: str, program: str) -> None:
    _run(command)
    assert [row["reason"] for row in log.recent("rig")] == [_reason(program)]


@pytest.mark.feature("service-pod-program-logged")
@pytest.mark.parametrize(
    ("command", "namespace"),
    [
        (f"kubectl exec -n agentihooks {HUB} -- python x.py", "agentihooks"),
        (f"kubectl exec {HUB} -- python x.py", "the current namespace"),
    ],
)
def test_a_service_is_known_by_the_quick_start_namespace_or_by_its_pod_name(command: str, namespace: str) -> None:
    _run(command)
    assert [row["reason"] for row in log.recent("rig")] == [_reason("python", namespace)]


@pytest.mark.feature("service-pod-program-logged")
@pytest.mark.parametrize(
    "command",
    [
        f"{IN_HUB} -- ls /tmp",
        f"{IN_HUB} -- cat /app/x.py",
        f"{IN_HUB} -- sh -c 'ls /tmp | head -5'",
        f"kubectl -n agentihooks-swarm logs {HUB}",
        f"kubectl -n agentihooks-swarm logs {HUB} | python3 -m json.tool",
        f'git commit -m "{IN_HUB} -- python x.py"',
        f"{IN_HUB}",
        f"echo '{IN_HUB} -- python",
    ],
)
def test_a_plain_read_leaves_nothing(command: str, events: list[tuple[str, dict[str, Any]]]) -> None:
    _run(command)
    assert (log.recent("rig"), events) == ([], [])


@pytest.mark.feature("service-pod-program-logged")
@pytest.mark.parametrize(
    "command",
    [
        f"kubectl -n ci-lab exec {HUB} -- python x.py",
        "kubectl exec web-0 -- python x.py",
    ],
)
def test_a_program_in_another_namespace_leaves_nothing(command: str, events: list[tuple[str, dict[str, Any]]]) -> None:
    _run(command)
    assert (log.recent("rig"), events) == ([], [])


@pytest.mark.feature("service-pod-program-logged")
def test_a_refused_write_is_still_refused_and_leaves_no_row() -> None:
    with pytest.raises(BlockAction, match="exec-shell-c:redirect-to-fs-path"):
        _run(f"{IN_HUB} -- sh -c 'python x.py > /etc/config'")
    assert log.recent("rig") == []


@pytest.mark.feature("service-pod-program-logged")
def test_outside_a_swarm_only_the_event_is_left(
    monkeypatch: pytest.MonkeyPatch, events: list[tuple[str, dict[str, Any]]]
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM")
    _run(f"{IN_HUB} -- python x.py")
    assert log.recent("rig") == []
    assert [attributes["program"] for _, attributes in events] == ["python"]


@pytest.mark.feature("service-pod-program-logged")
def test_a_log_that_cannot_be_written_never_stops_the_call(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def full(*args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(log, "append", full)
    _run(f"{IN_HUB} -- python x.py")
    assert "service pod program not logged: disk full" in capsys.readouterr().err
