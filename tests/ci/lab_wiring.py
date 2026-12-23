from collections.abc import Callable
from copy import deepcopy
from typing import Any


def legacy_lab_wiring(workflows: dict[str, dict[str, Any]], config: dict[str, Any]) -> None:
    """Point every gate on the quick job back at the lab verdict job for fixtures that replace only that job."""
    jobs = workflows["test.yml"]["jobs"]
    jobs.pop("lab-authority", None)
    config["not_gates"].pop("test.yml/lab-authority", None)
    for job in jobs.values():
        if "lab-authority" in job.get("needs", []):
            job["needs"] = ["lab-verdict" if need == "lab-authority" else need for need in job["needs"]]
            job["if"] = job["if"].replace("needs.lab-authority.", "needs.lab-verdict.")


def legacy_lab_form(
    workflows: dict[str, Any], head: dict[str, Any], config: Any, actors: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], Any, dict[str, Any]]:
    """Return a repository form with every gate of the base and the head on the lab verdict job."""
    legacy_lab_wiring(workflows, config)
    head.update(deepcopy(workflows))
    return workflows, head, config, actors


def edited_lab_condition(job: dict[str, Any], edit: Callable[[str], str]) -> str:
    clause = "(github.event_name != 'merge_group' || needs.queue-order.result == 'success') && "
    condition = edit(job["if"].replace(clause, "", 1))
    if "queue-order" not in job["needs"]:
        return condition
    prefix = "${{ !cancelled() && "
    return prefix + clause + condition.removeprefix(prefix).removeprefix("${{ ")
