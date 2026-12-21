"""Job service container primitives for protected recipes.

A service names one of the container shapes carried from today's public workflows: the job starts it beside its
steps, keyed under job.services by this exact name. Image, ports, env and health options are pinned to the one
carried shape; a service takes none of its fields from a caller or an expression, which is itself what keeps a
job-local test container away from the swarm's own Redis, Postgres or collector.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

OTEL_COLLECTOR = "otel-collector"
PGVECTOR = "pgvector"
REDIS = "redis"
NAMES = (OTEL_COLLECTOR, PGVECTOR, REDIS)
SHAPES: dict[str, dict[str, Any]] = {
    OTEL_COLLECTOR: {
        "image": "ghcr.io/open-telemetry/opentelemetry-collector-releases/opentelemetry-collector-contrib:0.96.0",
        "ports": ("4318:4318", "4317:4317"),
        "env": {},
        "options": "",
    },
    PGVECTOR: {
        "image": "pgvector/pgvector:0.8.0-pg16",
        "ports": ("5433:5432",),
        "env": {"POSTGRES_HOST_AUTH_METHOD": "trust", "POSTGRES_DB": "memory"},
        "options": "--health-cmd pg_isready --health-interval 2s --health-retries 30",
    },
    REDIS: {
        "image": "public.ecr.aws/docker/library/redis:7-alpine",
        "ports": ("6381:6379",),
        "env": {},
        "options": '--health-cmd "redis-cli ping" --health-interval 2s --health-retries 30',
    },
}


@dataclass(frozen=True)
class Service:
    name: str
    image: str
    ports: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict[str, str])
    options: str = ""

    def __post_init__(self) -> None:
        shape = SHAPES.get(self.name)
        if shape is None or (self.image, self.ports, dict(self.env), self.options) != (
            shape["image"],
            shape["ports"],
            shape["env"],
            shape["options"],
        ):
            raise ValueError(f"{self.name} is not the one carried shape for that service")

    def rendered(self) -> dict[str, Any]:
        rendered: dict[str, Any] = {"image": self.image}
        if self.ports:
            rendered["ports"] = list(self.ports)
        if self.env:
            rendered["env"] = dict(self.env)
        if self.options:
            rendered["options"] = self.options
        return rendered


def service(name: str) -> Service:
    """The one carried shape for name, with every field already pinned."""
    if name not in SHAPES:
        raise ValueError(f"{name} is not a carried service")
    shape = SHAPES[name]
    return Service(name, shape["image"], shape["ports"], shape["env"], shape["options"])


def check_services(services: tuple[Service, ...]) -> dict[str, dict[str, Any]]:
    """Render distinct carried services into the job.services mapping; refuse a duplicate name."""
    if len(services) != len({entry.name for entry in services}):
        raise ValueError("Job services must have distinct names")
    return {entry.name: entry.rendered() for entry in services}
