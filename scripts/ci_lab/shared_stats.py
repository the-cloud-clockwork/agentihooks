"""Mutation stats records the lab's workers share through its object store."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from scripts.ci_lab.worker import Client

__all__ = ["Shared"]


@dataclass(frozen=True)
class Shared:
    """The records other workers made, reached through the signed URLs of the lease API."""

    client: Client
    seconds: float = 60.0

    def fetch(
        self, job: str, token: str, folder: Path, wanted: Sequence[Mapping[str, str]]
    ) -> list[Mapping[str, str]]:
        """Return the wanted records no object held."""
        return list(wanted)
