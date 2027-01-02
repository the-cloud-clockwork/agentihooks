import json
import socket
import sys
import time
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

from scripts.hive import placement, registry
from scripts.hive.launch import HiveLaunch, Selection, loaded_hives
from scripts.packaging.automation_drill import SILENT_SECONDS, WORKERS
from scripts.swarm import lease, master_move
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2.masters import MasterSeats

from .host import context, live_names, shorten_lease


def beat(client: Any) -> None:
    host = socket.gethostname()
    worker = host in WORKERS
    registry.update(
        client,
        host,
        [
            f"ui={'yes' if worker or host == 'workstation' else 'no'}",
            f"excluded={'master' if worker else ''}",
            f"max-agents={0 if host == 'automation' else 32}",
        ],
    )
    registry.beat(
        client,
        host,
        {
            "heartbeat_at": int(time.time() * 1000),
            "repos": ["/repo"],
            "slots": [{"harness": "claude", "account": "fixture", "kind": "subscription"}],
            "master_logins": [{"harness": "claude", "account": "fixture", "slot": 1, "week_left": 80.0}],
        },
    )


def occupy(store: RedisStore, config: SwarmConfig) -> dict[str, Any]:
    address = f"master@{config.slug}"
    name = store.next_name(config.slug, "master")
    old = store.execution_registry.occupants(config.slug).get(address)
    agent = store.start_execution(
        config.slug,
        AgentRecord(
            name,
            "master",
            "master",
            seat=address,
            hive=socket.gethostname(),
            harness="claude",
            route_kind="master-login",
            account="fixture",
            state="working",
        ),
        old.execution_id if old else "",
    )
    generation = store.seats.occupy(address, name, int(time.time() * 1000))
    return {"hive": agent.hive, "seat": agent.seat, "execution": agent.execution_id, "generation": generation}


def receipt(stage: str, selected: Any, hives: list[dict[str, Any]]) -> dict[str, Any]:
    if isinstance(selected, (placement.Choice, placement.MasterPlacement, Selection)):
        selected = selected.hive
    return {
        "stage": stage,
        "selected": [selected] if isinstance(selected, str) and selected else [],
        "reason": selected.reason if isinstance(selected, placement.Wait) else "",
        "workers": sorted(hive["id"] for hive in hives if hive["id"] in WORKERS and "master" in hive["excluded"]),
        "candidates": hives,
    }


def prove(store: RedisStore, config: SwarmConfig) -> dict[str, Any]:
    now = int(time.time() * 1000)
    front = store.execution_occupants(config.slug)[f"master@{config.slug}"]
    hives = loaded_hives(store)
    unlisted = replace(config, master_hives=[])
    stages = [
        receipt("recovery", master_move.target(store, config, front, now), hives),
        receipt("spare", master_move.refuge(store, config, front, now), hives),
        receipt("no-preference", master_move.target(store, unlisted, front, now), hives),
    ]
    for stage, preferred in (("headless", True), ("no-preference-headless", False)):
        candidates = [
            {**hive, "prefer": {"master": 1} if preferred and hive["id"] == "automation" else {}} for hive in hives
        ]
        choice = placement.choose("master", "claude", "fixture", "master-login", config.repo, candidates, now)
        stages.append(
            {
                **receipt(stage, choice, candidates),
                "fallback": choice.fallback if isinstance(choice, placement.Choice) else "",
            }
        )
    launcher = HiveLaunch(store, config.slug, lease.Lease("fixture", 1, now + 60_000), SimpleNamespace())
    for stage, forced in (("launch", False), ("forced", True)):
        selected = launcher._master_selection(config, None, hives, now, [], {"seat": front.seat, "forced": forced})
        stages.append(receipt(stage, selected, hives))
    unavailable = placement.place_master(
        "claude", "", config.repo, [hive for hive in hives if hive["id"] != "automation"], now, True
    )
    runtime = SimpleNamespace(live_names=live_names)
    moved = master_move.fail_over(config.slug, config, store, runtime, now)
    pending = master_move.pending(store, config.slug)
    if len(moved) != 1 or pending is None or pending["to"] != socket.gethostname():
        raise RuntimeError(f"automation: movement did not choose this hive once: {moved}, {pending}")
    successor = occupy(store, config)
    repeat = master_move.fail_over(config.slug, config, store, runtime, int(time.time() * 1000))
    successors = [
        {"hive": agent.hive, "seat": agent.seat, "execution": agent.execution_id}
        for agent in store.agents(config.slug)
        if agent.name != front.name and agent.lane == "master"
    ]
    return {
        "heartbeat_window_ms": registry.LIVE_MS,
        "workers": WORKERS,
        "stages": stages,
        "unavailable": receipt("unavailable", unavailable, hives),
        "successors": successors,
        "successor": successor,
        "repeat": repeat,
        "moved": moved,
        "fenced": master_move.superseded(store, config.slug, front.name),
        "scope": "isolated placement and execution registry; no live login or harness launch",
    }


def main() -> None:
    from .patience import late_answers

    shorten_lease()
    registry.LIVE_MS = SILENT_SECONDS * 1000
    with late_answers() as answers:
        client, store, _, base = context()
        config = replace(base, master_hives=["workstation", "automation"], master_move_grace=SILENT_SECONDS)
        beat(client)
        action = sys.argv[1]
        if action == "heartbeat":
            deadline = time.monotonic() + 600
            while time.monotonic() < deadline:
                beat(client)
                time.sleep(0.2)
            return
        result: dict[str, Any]
        if action == "seed":
            store.create(config)
            MasterSeats(client).set_count(config.slug, 1)
            result = occupy(store, config)
        elif action == "ready":
            result = {
                "ready": {hive["id"] for hive in registry.hives(client)} >= {*WORKERS, "automation", "workstation"}
            }
        else:
            result = prove(store, config)
        result["slowest_answer"] = round(answers.slowest, 1)
    print(json.dumps({"host": socket.gethostname(), "at": time.time(), **result}, sort_keys=True))


if __name__ == "__main__":
    main()
