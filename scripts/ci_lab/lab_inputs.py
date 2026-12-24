"""The files a repository must carry for the CI lab to expand a head of it."""

from collections.abc import Container

from scripts.ci_lab.delivery import DELIVERY
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.static_gates import REGISTRY, WORKFLOW
from scripts.ci_lab.units import Priority


class MissingLabInputs(ValueError):
    """A repository whose grader revision lacks a file the lab expands its heads from."""


def require(request: GradeRequest, grader: str, tree: Container[str]) -> None:
    """Raise MissingLabInputs naming each input the grader revision's tree lacks. A promotion or backfill grade reads
    no delivery.yaml there, so it needs none."""
    inputs = [WORKFLOW.as_posix(), REGISTRY.as_posix()]
    if request.tier < Priority.PROMOTION:
        inputs.append(DELIVERY)
    missing = [path for path in inputs if path not in tree]
    if missing:
        raise MissingLabInputs(f"{request.repo} lacks lab inputs at {grader}: {', '.join(missing)}")
