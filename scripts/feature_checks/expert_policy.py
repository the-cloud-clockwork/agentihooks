import json
from dataclasses import asdict
from typing import Any

from scripts.swarm import expert_launch, expert_lineage
from scripts.swarm.execution import TERMINAL_STATES


def main(store: Any = None) -> int:
    if store is None:
        from scripts.swarm.store import RedisStore, redis_client

        store = RedisStore(redis_client())
    policy = expert_launch.policy()
    failed = False
    for slug in sorted(store.slugs()):
        rows = expert_lineage.running(store, slug)
        agents = [
            agent
            for agent in store.agents(slug)
            if agent.lane == expert_launch.LANE and agent.state not in TERMINAL_STATES
        ]
        print(
            json.dumps(
                {
                    "swarm": slug,
                    **asdict(policy),
                    "places_taken": len(rows),
                    "lineages": [{"id": row.id, "effort": row.effort, "problem": row.title} for row in rows],
                    "experts": [{"name": agent.name, "effort": agent.effort} for agent in agents],
                }
            )
        )
        failed |= len(rows) > policy.cap
        running = {row.id: row for row in rows}
        failed |= any(
            agent.task not in running
            or agent.effort != running[agent.task].effort
            or not expert_launch.on_pin(agent.harness, agent.model, agent.effort)
            for agent in agents
        )
    return int(failed)


def check() -> bool:
    return main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
