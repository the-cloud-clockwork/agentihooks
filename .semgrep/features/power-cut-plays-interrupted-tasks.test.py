from typing import Any


class CountsAnyLaunchAfterTheCut:
    # ruleid: power-cut-plays-interrupted-tasks
    def misses(self, found: dict[str, Any]) -> list[str]:
        problems: list[str] = []
        for task, one in found.items():
            if one["successors_after_the_cut"] != 1:
                problems.append(f"task {task} had not one successor")
        return problems


class AsksForAnAgentAtTheCut:
    # ok: power-cut-plays-interrupted-tasks
    def misses(self, found: dict[str, Any]) -> list[str]:
        problems: list[str] = []
        for task, one in found.items():
            if not one["interrupted"]:
                problems.append(f"task {task} was held by no agent when the power was cut")
            if one["successors_after_the_cut"] != 1:
                problems.append(f"task {task} had not one successor")
        return problems
