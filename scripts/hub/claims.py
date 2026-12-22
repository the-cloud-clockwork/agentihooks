import json
import sys
from typing import TYPE_CHECKING, Any

from scripts.events.envelope import Envelope
from scripts.hub.registry import Reactor
from scripts.inbox.record_step import Script, step
from scripts.swarm import spawn_counts
from scripts.swarm.store import RedisStore, connect

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands

_COUNT = """
if redis.call('HSETNX', KEYS[1], ARGV[1], ARGV[2]) == 0 then
    return 0
end
if redis.call('HGET', KEYS[3], ARGV[2]) == ARGV[1] then
    redis.call('HDEL', KEYS[3], ARGV[2])
end
redis.call('HSETNX', KEYS[2], ARGV[2], ARGV[3])
return redis.call('HINCRBY', KEYS[2], ARGV[2], 1)
"""

RESUME_FIELDS = ("conversation_id", "overlays")


def count_life(client: Any, keys: tuple[str, ...], start: str, task: str, spent: int) -> int:
    """Count a start once and answer the task's lives with it, 0 for one counted before. keys are the counted starts,
    the lives by task and the pending start by task; spent is what the lives begin at."""
    counted, lives, pending = keys

    def body(commands: "Commands") -> int:
        if not commands.hsetnx(counted, start, task):
            return 0
        if commands.hget(pending, task) == start:
            commands.hdel(pending, task)
        commands.hsetnx(lives, task, spent)
        return commands.hincrby(lives, task, 1)

    return step(client, body, Script(_COUNT, keys, (start, task, spent)))


class Claims:
    def __init__(self, store: RedisStore | None = None):
        self.store = store

    def reactor(self) -> Reactor:
        return Reactor("claim-lives", "swarm.*.execution.started", self.handle, singleton=True)

    def handle(self, event: Envelope) -> None:
        data: dict[str, Any] = event.data
        if event.type != "execution.started" or event.entity != "execution" or not data.get("claim_key"):
            return
        self.store = self.store or connect()
        task: str = data["task"]
        name: str = data["name"]
        spawn_counts.record(self.store, event.swarm, data.get("harness"), name, data.get("launched_at") or event.time)
        legacy = self.store.redis.hget(self.store.key(event.swarm, "launches"), name)
        if legacy and json.loads(legacy)["state"] == "started":
            return
        if data.get("pane_id"):
            self.store.execution_registry.set_launch(
                event.swarm,
                event.key,
                {
                    "state": "working",
                    "pane_id": data["pane_id"],
                    "launched_at": data.get("launched_at") or event.time,
                    **{field: data[field] for field in RESUME_FIELDS if data.get(field)},
                },
                only_from="starting",
            )
        keys = tuple(
            self.store.key(event.swarm, part) for part in ("counted-executions", "started-lives", "pending-lives")
        )
        store: Any = self.store
        start = json.dumps([event.key, event.version])
        lives = count_life(store.redis, keys, start, task, self.store.claims(event.swarm, task))
        if lives:
            self.store.clear_failed_harness(event.swarm, task)
            if store.claimant(event.swarm, task) == name:
                store.redis.hdel(store.key(event.swarm, "launch-assignments"), task)
            print(
                f"hub: claim life swarm={event.swarm} task={task} execution={event.key} lives={lives}",
                file=sys.stderr,
            )
