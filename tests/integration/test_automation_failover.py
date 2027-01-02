import copy
from typing import Any

import pytest

from scripts.packaging import failover_drill

STAGES = ("recovery", "spare", "no-preference", "headless", "no-preference-headless", "launch", "forced")


def evidence() -> dict[str, Any]:
    return {
        "isolation": {"workstation": "killed and disconnected", "writable_mounts": [], "shared": ["cluster", "nats"]},
        "workers": ["worker-one", "worker-two"],
        "stages": [
            {
                "stage": stage,
                "selected": ["automation"],
                "workers": ["worker-one", "worker-two"],
                "candidates": [
                    {
                        "id": host,
                        "excluded": ["master"] if host.startswith("worker-") else [],
                        "cap": 0 if host == "automation" else 32,
                    }
                    for host in ("workstation", "worker-one", "worker-two", "automation")
                ],
                "fallback": "no live UI hive takes master" if "headless" in stage else "",
            }
            for stage in STAGES
        ],
        "unavailable": {"selected": [], "reason": "no live hive takes master"},
        "successors": [{"hive": "automation", "seat": "master@proof-failover", "execution": "new"}],
        "repeat": [],
        "fenced": True,
        "moved": ["moved predecessor"],
    }


@pytest.mark.feature("automation-only-failover")
def test_automation_choices_are_required_in_every_fallback_stage() -> None:
    from scripts.packaging.automation_drill import validate

    assert validate(evidence())["automation"] == "passed"


@pytest.mark.feature("automation-only-failover")
@pytest.mark.parametrize(
    "fault",
    [
        "worker-one",
        "worker-two",
        "missing-stage",
        "duplicate-choice",
        "duplicate-execution",
        "repeat",
        "unavailable",
        "worker-rights",
        "worker-capacity",
        "headless-unreached",
        "unfenced",
    ],
)
def test_a_worker_or_duplicate_or_missing_stage_cannot_pass(fault: str) -> None:
    from scripts.packaging.automation_drill import validate
    from scripts.packaging.failover_evidence import EvidenceError

    record = copy.deepcopy(evidence())
    if fault == "worker-capacity":
        record["stages"][0]["candidates"][3]["cap"] = 32
    elif fault == "worker-rights":
        record["stages"][0]["candidates"][1]["excluded"] = []
    elif fault == "headless-unreached":
        record["stages"][3]["fallback"] = ""
    elif fault == "unfenced":
        record["fenced"] = False
    elif fault.startswith("worker-"):
        record["stages"][0]["selected"] = [fault]
    elif fault == "missing-stage":
        record["stages"].pop()
    elif fault == "duplicate-choice":
        record["stages"][0]["selected"].append("automation")
    elif fault == "duplicate-execution":
        record["successors"].append(record["successors"][0])
    elif fault == "repeat":
        record["repeat"] = ["moved again"]
    else:
        record["unavailable"]["selected"] = ["worker-one"]
    with pytest.raises(EvidenceError):
        validate(record)


@pytest.mark.feature("automation-only-failover")
def test_the_github_drill_runs_the_automation_proof() -> None:
    assert callable(getattr(failover_drill, "automation_proof", None))


@pytest.mark.feature("automation-only-failover")
@pytest.mark.parametrize("automation_cap", [32, 0])
def test_the_registry_selectors_move_one_front_door_to_automation(
    monkeypatch: pytest.MonkeyPatch, automation_cap: int
) -> None:
    import importlib
    import time
    from pathlib import Path

    from scripts.hive import registry
    from scripts.packaging.automation_drill import SILENT_SECONDS, validate
    from scripts.swarm.store import RedisStore, SwarmConfig
    from scripts.swarm_v2.masters import MasterSeats
    from tests.store_double import StoreDouble

    monkeypatch.syspath_prepend(str(Path(__file__).parent))
    fixture = importlib.import_module("workstation_failover.automation")
    monkeypatch.setattr(registry, "LIVE_MS", SILENT_SECONDS * 1000)
    store = RedisStore(StoreDouble())
    config = SwarmConfig(
        "proof-failover",
        "/repo",
        0,
        0,
        scratch=True,
        master_move_grace=SILENT_SECONDS,
        master_hives=["workstation", "automation"],
    )
    store.create(config)
    MasterSeats(store.redis).set_count(config.slug, 1)
    monkeypatch.setattr(fixture.socket, "gethostname", lambda: "workstation")
    fixture.beat(store.redis)
    fixture.occupy(store, config)
    for host in ("worker-one", "worker-two", "automation"):
        monkeypatch.setattr(fixture.socket, "gethostname", lambda host=host: host)
        fixture.beat(store.redis)
    registry.update(store.redis, "automation", [f"max-agents={automation_cap}"])
    registry.beat(store.redis, "workstation", {"heartbeat_at": int(time.time() * 1000) - SILENT_SECONDS * 1000 - 1000})
    record = fixture.prove(store, config)
    record["isolation"] = evidence()["isolation"]
    assert validate(record, automation_cap)["automation"] == "passed"
    assert [row["selected"] for row in record["stages"]] == [["automation"]] * len(STAGES)
    assert all(
        next(hive for hive in row["candidates"] if hive["id"] == "automation")["cap"] == automation_cap
        for row in record["stages"]
    )
