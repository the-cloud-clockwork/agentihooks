"""Live check that a lab running a build overtaken two hours ago is no finding, one overtaken past its three hour step is
one, and it clears once the lab runs the published build, played by the installed code over a store held in memory."""

import json
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

SLUG = "probe"
URL = "https://lab:8800"
NAME = "ghcr.io/probe/lab"
OLD, NEW = f"sha256:{'a' * 64}", f"sha256:{'b' * 64}"
START = 1_800_000_000_000
MINUTE = 60_000


def told() -> bool:
    """Whether the finding is absent at two hours and at the limit, stands a minute later and is gone once the lab is
    level."""
    from scripts.ci_lab.capacity import Load, document
    from scripts.swarm import lab_capacity
    from scripts.swarm.health import lab_build
    from scripts.swarm_v2 import image_tag

    kept: dict[str, str] = {}

    def key(slug: str, name: str) -> str:
        return f"{slug}:{name}"

    store = SimpleNamespace(redis=SimpleNamespace(get=kept.get, set=kept.__setitem__), key=key)

    def standing(digest: str, minutes: int) -> int:
        now_ms = START + minutes * MINUTE
        load = Load({}, {}, slots_total=0, slots_busy=0, image=f"{NAME}@{digest}")
        reply = BytesIO(json.dumps(document(load)).encode())
        with (
            patch.object(lab_capacity, "urlopen", return_value=reply),
            patch.object(image_tag, "resolve", return_value=NEW),
        ):
            lab_capacity.capture(store, SLUG, URL, now_ms)
        return len(lab_build.findings(store, SLUG, now_ms))

    moments = ((OLD, 0), (OLD, 120), (OLD, 190), (OLD, 191), (NEW, 192))
    return [standing(digest, minutes) for digest, minutes in moments] == [0, 0, 0, 1, 0]
