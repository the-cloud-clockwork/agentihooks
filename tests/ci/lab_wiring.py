from typing import Any


def legacy_lab_wiring(workflows: dict[str, dict[str, Any]], config: dict[str, Any]) -> None:
    """Point the unit shards back at the lab verdict job for fixtures that replace only that job."""
    jobs = workflows["test.yml"]["jobs"]
    jobs.pop("lab-authority", None)
    config["not_gates"].pop("test.yml/lab-authority", None)
    for gate in ("unit", "unit-selected"):
        jobs[gate]["needs"] = ["lab-verdict" if need == "lab-authority" else need for need in jobs[gate]["needs"]]
        jobs[gate]["if"] = jobs[gate]["if"].replace("needs.lab-authority.", "needs.lab-verdict.")
