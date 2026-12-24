from typing import Any

import pytest

from scripts import ci_branch_lanes, ci_runner_classes, ci_runner_trust
from scripts.ci_executor import Recipe, RunStep, candidate_contract, is_candidate, recipe, render_job, render_steps
from scripts.ci_executor.services import (
    OTEL_COLLECTOR,
    PGVECTOR,
    REDIS,
    Service,
    check_services,
    service,
)
from tests.test_ci_runner_trust import POLICY

pytestmark = pytest.mark.unit

SHAPES: dict[str, dict[str, Any]] = {
    OTEL_COLLECTOR: {
        "image": "ghcr.io/open-telemetry/opentelemetry-collector-releases/opentelemetry-collector-contrib:0.96.0",
        "ports": ["4318:4318", "4317:4317"],
    },
    PGVECTOR: {
        "image": "pgvector/pgvector:0.8.0-pg16",
        "ports": ["5433:5432"],
        "env": {"POSTGRES_HOST_AUTH_METHOD": "trust", "POSTGRES_DB": "memory"},
        "options": "--health-cmd pg_isready --health-interval 2s --health-retries 30",
    },
    REDIS: {
        "image": "public.ecr.aws/docker/library/redis:7-alpine",
        "ports": ["6381:6379"],
        "options": '--health-cmd "redis-cli ping" --health-interval 2s --health-retries 30',
    },
}


@pytest.mark.feature("protected-execution-service-containers")
@pytest.mark.parametrize("name", sorted(SHAPES))
def test_the_three_carried_services_render_with_their_pinned_shape(name: str) -> None:
    assert service(name).rendered() == SHAPES[name]


@pytest.mark.feature("protected-execution-service-containers")
def test_an_uncarried_service_name_is_refused() -> None:
    with pytest.raises(ValueError, match="carried service"):
        service("mongo")
    with pytest.raises(ValueError, match="carried shape"):
        Service("mongo", "mongo:7")


@pytest.mark.feature("protected-execution-service-containers")
@pytest.mark.parametrize(
    "field,value",
    [
        ("image", "public.ecr.aws/docker/library/redis:8-alpine"),
        ("ports", ("6379:6379",)),
        ("env", {"MAXMEMORY": "256mb"}),
        ("options", "--health-cmd true"),
    ],
)
def test_a_service_field_cannot_drift_from_its_carried_shape(field: str, value: object) -> None:
    carried = service(REDIS)
    fields = {
        "name": carried.name,
        "image": carried.image,
        "ports": carried.ports,
        "env": carried.env,
        "options": carried.options,
    }
    fields[field] = value
    with pytest.raises(ValueError, match="carried shape"):
        Service(**fields)


@pytest.mark.feature("protected-execution-service-containers")
def test_check_services_refuses_duplicate_names() -> None:
    with pytest.raises(ValueError, match="distinct names"):
        check_services((service(REDIS), service(REDIS)))


@pytest.mark.feature("protected-execution-service-containers")
def test_check_services_renders_every_declared_service_by_name() -> None:
    assert check_services((service(OTEL_COLLECTOR), service(REDIS))) == {
        OTEL_COLLECTOR: SHAPES[OTEL_COLLECTOR],
        REDIS: SHAPES[REDIS],
    }


@pytest.mark.feature("protected-execution-service-containers")
def test_services_recipe_carries_all_three_containers_and_reads_them_back() -> None:
    job = render_job(recipe("services"))
    assert job["services"] == {name: SHAPES[name] for name in SHAPES}
    readback = next(step for step in job["steps"] if step.get("id") == "services")
    assert readback["env"] == {
        "OTEL_ID": "${{ job.services.otel-collector.id }}",
        "PGVECTOR_ID": "${{ job.services.pgvector.id }}",
        "REDIS_ID": "${{ job.services.redis.id }}",
    }
    assert job["outputs"]["service_otel"] == "${{ steps.services.outputs.service_otel }}"
    assert job["outputs"]["service_pgvector"] == "${{ steps.services.outputs.service_pgvector }}"
    assert job["outputs"]["service_redis"] == "${{ steps.services.outputs.service_redis }}"


@pytest.mark.feature("protected-execution-service-containers")
def test_a_job_service_reference_must_name_a_declared_service() -> None:
    recipe_without_services = Recipe("reviewed", (RunStep("true", {"ID": "${{ job.services.redis.id }}"}),))
    with pytest.raises(ValueError, match="Unsupported value expression"):
        render_steps(recipe_without_services)


@pytest.mark.feature("protected-execution-service-containers")
def test_a_job_service_reference_is_refused_in_a_step_condition() -> None:
    from scripts.ci_executor import StepState

    conditioned = Recipe(
        "reviewed",
        (RunStep("true", state=StepState("gate", "job.services.redis.id")),),
        services=(service(REDIS),),
    )
    with pytest.raises(ValueError, match="Unsupported operand"):
        render_steps(conditioned)


@pytest.mark.feature("protected-execution-service-containers")
def test_a_job_service_reference_is_refused_in_job_level_env() -> None:
    job_env = Recipe(
        "reviewed", (RunStep("true"),), env={"ID": "${{ job.services.redis.id }}"}, services=(service(REDIS),)
    )
    with pytest.raises(ValueError, match="Unsupported value expression"):
        render_job(job_env)


@pytest.mark.feature("protected-execution-service-containers")
def test_a_job_service_reference_must_be_a_whole_expression() -> None:
    decorated = Recipe(
        "reviewed",
        (RunStep("true", {"ID": "container-${{ job.services.redis.id }}"}),),
        services=(service(REDIS),),
    )
    with pytest.raises(ValueError, match="Unsupported value expression"):
        render_steps(decorated)


@pytest.mark.feature("protected-execution-service-containers")
def test_a_job_service_port_reference_is_accepted_when_declared() -> None:
    with_port = Recipe(
        "reviewed",
        (RunStep("true", {"PORT": "${{ job.services.redis.ports.6379 }}"}),),
        services=(service(REDIS),),
    )
    step = render_steps(with_port)[-1]
    assert step["env"]["PORT"] == "${{ job.services.redis.ports.6379 }}"


@pytest.mark.feature("protected-execution-service-containers")
def test_a_job_service_port_reference_is_refused_outside_its_declared_ports() -> None:
    undeclared_port = Recipe(
        "reviewed",
        (RunStep("true", {"PORT": "${{ job.services.redis.ports.1234 }}"}),),
        services=(service(REDIS),),
    )
    with pytest.raises(ValueError, match="Unsupported value expression"):
        render_steps(undeclared_port)


@pytest.mark.feature("protected-execution-service-containers")
def test_services_recipe_plants_are_red() -> None:
    contract = candidate_contract()
    job = contract["jobs"]["execute_services"]
    job["services"]["redis"]["ports"] = ["6379:6379"]
    table = {
        f"{ci_runner_trust.EXECUTOR_FILE}/{name}": "light" if name == "admission" else "admitted"
        for name in contract["jobs"]
    }
    assert not is_candidate(contract)
    assert ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: contract})
    assert ci_runner_classes.check({ci_runner_trust.EXECUTOR_FILE: contract}, table, POLICY)
    assert not ci_branch_lanes.protected_executor(contract)
    with pytest.raises(ValueError, match="carried shape"):
        Service(REDIS, **{k: v for k, v in job["services"]["redis"].items() if k != "ports"}, ports=("6379:6379",))
