"""The base of a head whose event names none: a plant head grades against its merge base with dev, and the head of a gate
run on dev against the base that run names, or the dev revision main names as promoted when it names none."""

import subprocess
from dataclasses import replace
from typing import Protocol

from scripts.ci_gate_dispatch import PROMOTED
from scripts.ci_lab import git_auth
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.manifests import FetchLimited, FetchUnanswered
from scripts.ci_lab.waiting_heads import limit_of
from scripts.github_app import GitAuthRefused

UNREAD = (subprocess.SubprocessError, GitAuthRefused)


class Bases(Protocol):
    """What resolves the base of a head in the repository it belongs to."""

    def merge_base(self, repo: str, head: str) -> str:
        """Return the merge base of a head with the repository's dev branch head."""
        ...

    def gate_base(self, repo: str, head: str, named: str) -> str:
        """Return the promoted revision a gate run on a dev head compares with: the one the run named, if any."""
        ...


def promoted(message: str) -> str:
    """Return the dev revision a promotion's commit message names as graded."""
    found = PROMOTED.search(message)
    if found is None:
        raise ValueError("main names no graded dev revision")
    return found[1]


class BaseUnread(FetchUnanswered):
    """Git or the App token could not answer the base of a gate head, so a later read may."""


def _unresolved(request: GradeRequest, error: Exception) -> str:
    return f"cannot resolve the promoted base of gate head {request.head}: {git_auth.failure(error)}"


def resolved(request: GradeRequest, bases: Bases, actions: list[str]) -> GradeRequest | None:
    """Return a request with the base its head grades against, resolved before the head is held or keyed, or none after
    naming in the actions why a plant or gate head has none; a gate head whose base could not be read is named and keeps
    an empty base for `read_again`, and any other request keeps the base its event named."""
    if request.plant:
        try:
            return replace(request, base=bases.merge_base(request.repo, request.head))
        except (subprocess.SubprocessError, ValueError) as error:
            actions.append(f"cannot resolve the dev merge base of plant head {request.head}: {git_auth.failure(error)}")
            return None
    if request.gate:
        try:
            return replace(request, base=bases.gate_base(request.repo, request.head, request.named_base))
        except (subprocess.SubprocessError, ValueError) as error:
            if isinstance(error, GitAuthRefused) and error.limited_until is not None:
                raise FetchLimited(_unresolved(request, error), error.limited_until) from error
            actions.append(_unresolved(request, error))
            return replace(request, base="") if isinstance(error, UNREAD) else None
    return request


def waiting(
    request: GradeRequest, bases: Bases, actions: list[str], now_ms: int
) -> tuple[GradeRequest | None, dict[str, int]]:
    try:
        return resolved(request, bases, actions), {}
    except FetchLimited as error:
        actions.append(str(error))
        return replace(request, base=""), limit_of(error, now_ms)


def read_again(request: GradeRequest, bases: Bases) -> GradeRequest:
    """Return a request a start can expand: a gate head held with no base gets it now, or raises `BaseUnread` while it
    still cannot be read."""
    if request.base or not request.gate:
        return request
    try:
        return replace(request, base=bases.gate_base(request.repo, request.head, request.named_base))
    except UNREAD as error:
        if isinstance(error, GitAuthRefused) and error.limited_until is not None:
            raise FetchLimited(_unresolved(request, error), error.limited_until) from error
        raise BaseUnread(_unresolved(request, error)) from error
