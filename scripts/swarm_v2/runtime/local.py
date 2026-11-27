"""The local herdr runtime behind the runtime protocol: each operation runs the existing HerdrRuntime call."""

import subprocess
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from hooks.proc import Process, processes
from scripts.hive import reports
from scripts.swarm import live_binding
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.swarm.tick import SpawnError
from scripts.swarm_v2.runtime import process
from scripts.swarm_v2.runtime.base import (
    LOCAL,
    Capability,
    Outcome,
    Recovery,
    SpawnRequest,
    Status,
    Unqualified,
    foreign,
    legacy,
)

ENDED_NAMESPACE = "its process ended with a previous boot"


def _failed(operation: str, exc: SpawnError) -> Outcome:
    status = Status.AMBIGUOUS if isinstance(exc.__cause__, subprocess.TimeoutExpired) else Status(exc.status)
    value = {
        key: found
        for key, found in (
            ("pane_id", exc.pane_id),
            ("harness", exc.harness),
            ("failure_class", getattr(exc, "failure_class", "")),
        )
        if found
    }
    return Outcome(operation, status, LOCAL, value or None, detail=str(exc))


class LocalHerdrRuntime:
    backend = LOCAL
    capabilities = frozenset(
        {
            Capability.SPAWN,
            Capability.OBSERVE,
            Capability.COMMAND,
            Capability.TERMINATE,
            Capability.RECOVER,
            Capability.NATIVE_RESUME,
        }
    )

    def __init__(
        self,
        herdr: HerdrRuntime,
        namespace: Callable[[], str] = process.local_namespace,
        table: Callable[[], Mapping[int, Process]] = processes,
    ):
        self.herdr, self.namespace, self.table = herdr, namespace, table

    def spawn(self, request: SpawnRequest) -> Outcome:
        from scripts.hive.admitted_wait import CapacityRefusal

        try:
            placed = self.herdr.spawn(request.config, request.lane, request.name, request.task)
        except CapacityRefusal as failure:
            refused = failure
            tried: list[str] = []
            accounts = tuple(
                row.name for row in getattr(self.herdr, "_quota_accounts", ()) if row.harness == refused.harness
            )
            for _ in accounts:
                if not refused.account or refused.account in tried:
                    break
                tried.append(refused.account)
                task = {**request.task, "capacity_excluded": tuple(tried)}
                try:
                    placed = self.herdr.spawn(request.config, request.lane, request.name, task)
                except CapacityRefusal as next_refusal:
                    refused = next_refusal
                    continue
                except SpawnError as exc:
                    return _failed("spawn", exc)
                return Outcome("spawn", Status.OK, LOCAL, placed)
            return _failed("spawn", refused)
        except SpawnError as exc:
            return _failed("spawn", exc)
        return Outcome("spawn", Status.OK, LOCAL, placed)

    def admit(self, store: RedisStore, slug: str, agent: AgentRecord) -> AgentRecord:
        pid = agent.profile_decision.get("validation", {}).get("pid")
        target = process.launch_target(pid, self.namespace(), self.table())
        return store.start_execution(slug, replace(agent, runtime_target=target))

    def observe(self, agent: AgentRecord) -> Outcome:
        refused = foreign(self, "observe", agent)
        if refused:
            return refused
        observed = self.herdr.observe(agent)
        status = Status.AMBIGUOUS if observed.state == "unknown" else Status.OK
        return Outcome("observe", status, LOCAL, observed)

    def command(self, agent: AgentRecord, text: str) -> Outcome:
        refused = foreign(self, "command", agent)
        if refused:
            return refused
        failed = self.herdr.nudge(agent, text)
        if failed:
            return Outcome("command", Status.REFUSED, LOCAL, detail=failed)
        return Outcome("command", Status.OK, LOCAL, "accepted")

    def drain(self, agent: AgentRecord) -> Outcome:
        return Outcome("drain", Status.UNSUPPORTED, LOCAL, detail="local herdr has no drain")

    def terminate(self, agent: AgentRecord, homes: tuple = ()) -> Outcome:
        refused = foreign(self, "terminate", agent)
        if refused:
            return refused
        if legacy(agent) or reports.host(agent) or live_binding.managed(agent):
            retired = self.herdr.retire(agent, homes=homes)
        elif not agent.runtime_target.get("pid") and not agent.runtime_target.get("pid_start"):
            retired = self.herdr.retire_pane(agent, homes)
        else:
            namespace = self.namespace()
            ended_boot = process.previous_boot(agent.runtime_target.get("process_namespace", ""), namespace)
            pid = process.resolve(agent, namespace, {} if ended_boot else self.table())
            if pid is Unqualified.FOREIGN_NAMESPACE and ended_boot:
                reopened = process.reopened_process(agent)
                if reopened is None:
                    return Outcome("terminate", Status.OK, LOCAL, detail=ENDED_NAMESPACE)
                pid, start = reopened.pid, reopened.start_time
            else:
                if isinstance(pid, Unqualified):
                    return Outcome("terminate", Status.REFUSED, LOCAL, pid, pid.value)
                start = agent.runtime_target["pid_start"]
            retired = self.herdr.retire_process(agent, pid, homes, start)
        if retired:
            return Outcome("terminate", Status.OK, LOCAL)
        refusal = self.herdr.refusal(agent)
        return Outcome("terminate", Status.REFUSED, LOCAL, refusal, refusal["refusal"])

    def find(self, name: str) -> Outcome:
        return Outcome("find", Status.OK, LOCAL, name if name in self.herdr.live_names() else None)

    def reap(self, name: str) -> Outcome:
        if self.herdr.reap_name(name):
            return Outcome("reap", Status.OK, LOCAL)
        return Outcome("reap", Status.REFUSED, LOCAL, detail=f"a process carrying {name} still runs")

    def recover(self, agent: AgentRecord, mode: Recovery, config: Any, text: str) -> Outcome:
        refused = foreign(self, "recover", agent)
        if refused:
            return refused
        if mode is Recovery.REATTACH:
            placed = self.herdr.recover(agent.name)
            status = Status.OK if placed.pane_id else Status.UNAVAILABLE
            return Outcome("recover", status, LOCAL, placed)
        try:
            placed = self.herdr.resume(config, agent, text)
        except SpawnError as exc:
            return _failed("recover", exc)
        return Outcome("recover", Status.OK, LOCAL, placed)
