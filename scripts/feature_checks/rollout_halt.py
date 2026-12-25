"""Live check that a halted rollout lease is told to the swarm of every hive its holder release runs, asked of the
installed halt reader over one expired lease and scratch hives held in memory."""

from typing import Any
from unittest.mock import MagicMock, patch

SLUG = "probe"
HOLDER = "hives/fleet"


def _halts(made: dict[str, str]) -> list[dict[str, str]]:
    """What the probe swarm is told of a lease the release fleet let expire, with one hive for each name it was made
    under, serving the swarm beside that name."""
    from scripts.hive import registry, rollout_halts
    from scripts.hive.rollout import micro_time

    spec = {"holderIdentity": HOLDER, "leaseDurationSeconds": 1, "renewTime": micro_time(0.0)}
    hives: list[dict[str, Any]] = [
        {"id": f"{number:016x}", "name": f"hive-{number}", "made_as": name, "master_swarms": [slug]}
        for number, (name, slug) in enumerate(made.items())
    ]
    with (
        patch.object(registry, "hives", return_value=hives),
        patch.object(rollout_halts, "_lease", return_value={"spec": spec}),
    ):
        return rollout_halts.halted(MagicMock(), SLUG, {rollout_halts.ENV: "probe/lease"})


def listed() -> bool:
    """Whether the lease is told for a hive made under the release and for a second one of it, and not for a hive that
    only shares its first letters or its namespace."""
    told = [{"namespace": "probe", "name": "lease", "holder": HOLDER}]
    own = _halts({"fleet": SLUG})
    second = _halts({"fleet": "other", "fleet-blue": SLUG})
    others = _halts({"fleet": "other", "fleetblue": SLUG, "hives": SLUG})
    return own == told and second == told and not others
