from copy import deepcopy
from typing import Any

from scripts.packaging import automation_drill
from scripts.packaging.failover_evidence import EvidenceError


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
                    {"id": "workstation", "excluded": [], "cap": 32},
                    {"id": "worker-one", "excluded": ["master"], "cap": 32},
                    {"id": "worker-two", "excluded": ["master"], "cap": 32},
                    {"id": "automation", "excluded": [], "cap": 0},
                ],
                "fallback": "no live UI hive takes master" if "headless" in stage else "",
            }
            for stage in (
                "recovery",
                "spare",
                "no-preference",
                "headless",
                "no-preference-headless",
                "launch",
                "forced",
            )
        ],
        "unavailable": {"selected": [], "reason": "no live hive takes master"},
        "successors": [{"hive": "automation", "execution": "successor"}],
        "repeat": [],
        "fenced": True,
        "moved": ["moved predecessor"],
    }


def check() -> bool:
    record = evidence()
    try:
        if automation_drill.validate(record) != {"automation": "passed", "live_login": "unproven"}:
            return False
    except EvidenceError:
        return False
    for index in range(len(record["stages"])):
        for worker in record["workers"]:
            changed = deepcopy(record)
            changed["stages"][index]["selected"] = [worker]
            try:
                automation_drill.validate(changed)
            except EvidenceError:
                continue
            return False
    return True
