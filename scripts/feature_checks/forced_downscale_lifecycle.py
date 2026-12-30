import subprocess
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch


class Ledger:
    def __init__(self, rows: dict[str, Any]) -> None:
        self.rows = rows

    def update_task(
        self, _slug: str, task: str, fields: dict[str, Any], *, if_state: Any, if_match: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        current = self.rows[task]
        if current["state"] not in if_state:
            return current
        if any(current.get(key) != value for key, value in (if_match or {}).items()):
            return current
        current.update(fields)
        return dict(current)


class Runtime:
    def __init__(self, store: Any, slug: str, retired: list[str]) -> None:
        self.store, self.slug, self.retired = store, slug, retired

    def retire(self, agent: Any, *, homes: Any) -> bool:
        from scripts.handoff import transfers

        transfer = transfers.latest_for_seat(self.store, self.slug, agent.task, agent.seat)
        if not self.store.handoff(self.slug, agent.task) or not transfer:
            return False
        self.retired.append(agent.name)
        return True


def holds() -> bool:
    from scripts.inbox.store import InboxStore
    from scripts.swarm import downscale, fresh_proof, master_retire, naming
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

    owner = naming.build("engineer", "123456", 1)
    slug: str = cast(Any, naming).proof_slug(
        {"AGENTIHOOKS_AGENT_NAME": owner, "AGENTIHOOKS_SWARM_TASK": "forced-downscale-lifecycle"}
    )
    with TemporaryDirectory() as repo:
        subprocess.run(["git", "init", "--quiet", repo], check=True, capture_output=True, timeout=5)
        store: Any = RedisStore(fresh_proof.memory_client())
        store.create(SwarmConfig(slug, repo, 2, 0, max_agents=1))
        agents: list[Any] = []
        rows: dict[str, Any] = {}
        for number in (1, 2):
            seat = f"{naming.seat_label('eng', number)}@{slug}"
            agent = store.start_execution(
                slug,
                AgentRecord(store.next_name(slug, "eng"), "eng", f"task-{number}", seat=seat, started_at=number),
            )
            store.seats.occupy(seat, agent.name, number)
            store.claim(slug, agent.task, agent.name, 3_600_000)
            agents.append(agent)
            rows[agent.task] = {
                "id": agent.task,
                "state": "claimed",
                "claimed_by": agent.name,
                "claim_generation": store.claim_generation(slug, agent.task),
                "rank": "normal",
                "lane": "eng",
            }
        doc = {"tasks": list(rows.values())}
        retired: list[str] = []

        ledger, runtime = Ledger(rows), Runtime(store, slug, retired)

        def run(at: int) -> None:
            with patch("scripts.inbox.record_bell.publish", return_value=None):
                downscale.run(store, slug, doc, at, ledger, runtime)

        now = 1_800_000_000_000
        downscale.start(store, slug, 1, now)
        run(now)
        pending = downscale.requests(store, slug)
        if len(pending) != 1:
            return False
        name, request = next(iter(pending.items()))
        agent = next(agent for agent in agents if agent.name == name)
        item = InboxStore(store.redis, world=request.get("world"), keep_seat=True).get(request["item"])
        if "hand" not in item.text.lower() or master_retire.reason(store, slug, name) != downscale.REASON:
            return False
        run(now + downscale.WAIT_MS - 1)
        if retired:
            return False
        run(now + downscale.WAIT_MS)
        ended = store.execution(slug, agent.execution_id)
        return (
            retired == [name]
            and ended is not None
            and ended.state == "ended"
            and not store.seats.occupant(agent.seat).occupant
            and rows[agent.task]["state"] == "open"
            and store.handoff_envelope(slug, agent.task)["recovery"]["source"] == "none"
            and not downscale.requests(store, slug)
            and len(store.agents(slug)) == 1
        )
