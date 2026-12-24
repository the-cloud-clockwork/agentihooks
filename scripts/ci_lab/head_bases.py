"""The base of a head whose event names none: a plant head grades against its merge base with dev, and the head of a gate
run on dev against the dev revision main names as promoted, the base the gate run itself compares with."""

import subprocess
from dataclasses import replace
from typing import Protocol

from scripts.ci_gate_dispatch import PROMOTED
from scripts.ci_lab import git_auth
from scripts.ci_lab.intake import GradeRequest


class Bases(Protocol):
    """What resolves the base of a head in the repository it belongs to."""

    def merge_base(self, repo: str, head: str) -> str:
        """Return the merge base of a head with the repository's dev branch head."""
        ...

    def gate_base(self, repo: str, head: str) -> str:
        """Return the promoted revision a gate run on a dev head compares with."""
        ...


def promoted(message: str) -> str:
    """Return the dev revision a promotion's commit message names as graded."""
    found = PROMOTED.search(message)
    if found is None:
        raise ValueError("main names no graded dev revision")
    return found[1]


def resolved(request: GradeRequest, bases: Bases, actions: list[str]) -> GradeRequest | None:
    """Return a request with the base its head grades against, resolved before the head is held or keyed, or none after
    naming in the actions why a plant or gate head has none; any other request keeps the base its event named."""
    if request.plant:
        try:
            return replace(request, base=bases.merge_base(request.repo, request.head))
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            actions.append(f"cannot resolve the dev merge base of plant head {request.head}: {git_auth.failure(error)}")
            return None
    if request.gate:
        try:
            return replace(request, base=bases.gate_base(request.repo, request.head))
        except (subprocess.SubprocessError, ValueError) as error:
            actions.append(f"cannot resolve the promoted base of gate head {request.head}: {git_auth.failure(error)}")
            return None
    return request
