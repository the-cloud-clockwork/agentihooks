import ast
import inspect
from pathlib import Path

import pytest
import yaml

from scripts.hive import spoke
from tests.test_compose_recovery_drill import (
    assert_claimable,
    assert_seat_fits,
    function,
    heredoc,
    spoke_reader,
    stand_in_parameters,
)

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = "scripts/packaging/compose-task-smoke.sh"
STARTED = "swarm python - <<'PY'\n"


def smoke():
    return (ROOT / SCRIPT).read_text()


def test_the_swarm_image_job_runs_the_compose_task_smoke_on_the_built_image():
    steps = yaml.safe_load((ROOT / ".github/workflows/swarm-smoke.yml").read_text())["jobs"]["smoke"]["steps"]
    parallel = next(step for step in steps if "scripts/packaging/swarm-smoke-parallel.sh" in step.get("run", ""))
    assert SCRIPT in parallel["run"].split()


def test_the_compose_task_smoke_starts_the_stack_with_nats_and_removes_it_with_its_volumes():
    script = smoke()
    assert "trap cleanup EXIT" in script
    assert "docker compose down --volumes" in script
    assert 'docker compose up --pull never "${build[@]}" --wait --wait-timeout 180 redis nats swarm' in script
    assert script.index("bash scripts/packaging/pull-runtime-image.sh mirror.gcr.io/library/nats:2.15.1-alpine") < (
        script.index("docker compose up")
    )
    assert 'left="$(docker ps --all --quiet --filter "$owned")$(docker volume ls --quiet --filter "$owned")"' in script
    assert 'left+="$(docker network ls --quiet --filter "$owned")"' in script


def test_the_compose_task_smoke_settles_one_task_to_done_through_the_hub_on_nats():
    script = smoke()
    assert "readiness.publish(bus" in script
    assert "agentihooks hub run --once" in script
    assert "execution_events.publish(bus" in script
    assert '["agentihooks", "swarm", slug, "done"' in script
    assert script.index("agentihooks hub run --once") < script.index("printf 'Compose task smoke passed")
    gate = (
        """if [[ $settled != '{"task": "done", "claim": null, "execution": "finished", "agent": false, """
        """"spoke": "exited"}' ]]; then\n"""
    )
    assert gate in script
    assert script.index(gate) < script.index("printf 'Compose task smoke passed")


@pytest.mark.feature("compose-smoke-spoke-seat")
def test_the_compose_task_smoke_spoke_reads_a_seat_that_fits_its_offer() -> None:
    body = heredoc(smoke(), STARTED)
    assert spoke_reader(body) == "free_seat"
    assert_seat_fits(function(body, "free_seat"))


@pytest.mark.feature("compose-smoke-launch-report")
def test_the_compose_task_smoke_stand_in_takes_the_launch_report_of_its_one_launch() -> None:
    script = smoke()
    protocol = list(inspect.signature(spoke.Tasks.launched).parameters)
    assert stand_in_parameters(heredoc(script, STARTED), "launched") == protocol
    gate = 'assert reported == [["t1", "claude"]]'
    assert script.index("outcomes.append(spoke.poll(1_000))") < script.index(gate)
    assert script.index(gate) < script.index("printf 'Compose task smoke passed")


@pytest.mark.feature("compose-smoke-seed-grading")
def test_the_compose_task_smoke_seeds_a_task_its_spoke_may_claim() -> None:
    call = next(
        node
        for node in ast.walk(ast.parse(heredoc(smoke(), STARTED)))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "create"
    )
    assert_claimable(ast.literal_eval(call.args[1]), 1)
