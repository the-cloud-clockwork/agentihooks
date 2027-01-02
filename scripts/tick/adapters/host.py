"""Host port adapter: named host readings and background host jobs, each call admitted only while its deadline holds."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from scripts.tick import pool
from scripts.tick.deadline import Deadline
from scripts.tick.ports import Unsupported

if TYPE_CHECKING:
    from scripts.swarm.store import RedisStore

__all__ = ["JobHost", "local_host"]


@dataclass(frozen=True)
class JobHost:
    readers: Mapping[str, Callable[[], object]]
    jobs: Mapping[str, Callable[[Mapping[str, object]], object]]

    def read(self, name: str, *, deadline: Deadline) -> object:
        deadline.live()
        reader = self.readers.get(name)
        return Unsupported(name) if reader is None else reader()

    def run(self, request: Mapping[str, object], *, deadline: Deadline) -> object:
        deadline.live()
        name = str(request.get("job", ""))
        job = self.jobs.get(name)
        return Unsupported(name) if job is None else job(request)


def _health_gather(slug: str, request: Mapping[str, Any]) -> object:
    from scripts.swarm import status

    return status.gather_findings(
        request["store"],
        slug,
        request["config"],
        request["tasks"],
        request["events"],
        request["view"],
        request["stamps"],
    )


def _health_apply(slug: str, request: Mapping[str, Any]) -> object:
    from scripts.swarm import status

    return status.apply_findings(request["store"], slug, request["gathered"], request["found"])


def _github_repo(store: "RedisStore", slug: str) -> str:
    from scripts.swarm import release_wait
    from scripts.swarm.store import SwarmError

    try:
        return release_wait.repository(store.config(slug))
    except SwarmError:
        return ""


def _delivery_week(store: "RedisStore", slug: str, request: Mapping[str, Any]) -> object:
    from datetime import UTC, datetime

    from scripts.swarm import delivery_week

    now = datetime.fromtimestamp(int(request["now_ms"]) / 1000, UTC)
    return delivery_week.start(store.redis, now, repo=_github_repo(store, slug))


def _hold_expiry(store: "RedisStore", slug: str, request: Mapping[str, Any]) -> object:
    from scripts.swarm import hold_expiry

    return hold_expiry.start(store.redis, int(request["now_ms"]), repo=_github_repo(store, slug))


def local_host(store: "RedisStore", slug: str, environ: Mapping[str, str]) -> JobHost:
    """Wire the controller host sample and the refresh and snapshot jobs of one swarm."""
    from scripts import ttl
    from scripts.hive import rollout_halts
    from scripts.instruction_register import note_index_job
    from scripts.ledger_knowledge import warm_job
    from scripts.swarm import host_budget, refresh_job, snapshot_job, workflow_job

    return JobHost(
        {"sample": lambda: host_budget.controller_host(environ)},
        {
            "health gather": lambda request: _health_gather(slug, request),
            "health apply": lambda request: _health_apply(slug, request),
            "workflow": workflow_job.start,
            "knowledge": lambda request: pool.hand_over("knowledge", lambda: warm_job.start(slug, environ)),
            "note index": lambda request: pool.hand_over("note index", lambda: note_index_job.start(slug, environ)),
            "refresh": lambda request: refresh_job.start(store, slug),  # pyright: ignore[reportUnknownMemberType]
            "snapshot": lambda request: snapshot_job.start(store, slug, int(str(request["now_ms"])), environ),  # pyright: ignore[reportUnknownMemberType]
            "hive rollout halts": lambda request: rollout_halts.halted(store, slug, environ),
            "instruction expiry": lambda request: ttl.expire_local(int(str(request["now_ms"]))),
            "delivery week": lambda request: _delivery_week(store, slug, request),
            "hold expiry": lambda request: _hold_expiry(store, slug, request),
        },
    )
