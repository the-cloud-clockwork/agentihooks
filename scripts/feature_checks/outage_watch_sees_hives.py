"""Live check that the installed outage watch of the hub names a hive, with its machine and boot, from the beat it left
in its swarm's own scope."""

import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

PROBE = "probe"
BOOT = {"machine": PROBE, "booted_s": 500, "boot_id": PROBE}


def names_the_hive_of_a_scoped_beat() -> bool:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.hive import boot_clock, presence, registry
    from scripts.hub import outages

    bus: Any = open_bus(BusConfig(scoped=True))
    try:
        with (
            patch.object(boot_clock, "read", return_value=(BOOT["machine"], BOOT["booted_s"])),
            patch.object(boot_clock, "boot_id", return_value=BOOT["boot_id"]),
        ):
            presence.beat(bus.for_swarm(PROBE), PROBE, 1)
        with (
            patch.object(boot_clock, "read", return_value=None),
            patch.object(registry, "hives", return_value=[{"id": PROBE}]),
            patch.object(outages, "event_slugs", return_value=[PROBE]),
        ):
            outages.Outages(bus, lambda: 1, store=cast(Any, SimpleNamespace(redis=None))).poll()
        index = bus.state(outages.BUCKET).get(outages.INDEX)
    finally:
        bus.close()
    return index is not None and json.loads(index.value)["boots"] == {PROBE: BOOT}
