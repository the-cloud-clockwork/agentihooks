"""Live check that the CI lab holds a head for one manifest search, however far behind its base the nearest manifest
lies, asked of the installed code over a made up chain."""

import json
from collections.abc import Sequence
from concurrent.futures import wait
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

REPO = "https://github.com/probe/probe"
CHAIN = [f"{number:040x}" for number in range(40)]
CALLS = 20
WAIT_S = 10.0


def held_once() -> bool:
    """Whether one search over the whole chain finds its last commit's manifest and the head is held only for it."""
    from scripts.ci_lab.manifests import Background, FetchPending
    from scripts.ci_lab.objects import LocalObjects
    from scripts.ci_lab.scheduler import StoredManifests

    packed = json.dumps({"commit": CHAIN[-1], "tests": {}, "files": [], "spans": []}).encode()
    released = Event()
    asked: list[Sequence[str]] = []

    def search(_slug: str, commits: Sequence[str]) -> tuple[str, bytes] | None:
        asked.append(commits)
        released.wait(WAIT_S)
        return (CHAIN[-1], packed) if CHAIN[-1] in commits else None

    background = Background(search)
    held = 0
    with TemporaryDirectory() as folder:
        stored = StoredManifests(LocalObjects(Path(folder)), background)
        for _ in range(CALLS):
            try:
                found = stored(REPO, CHAIN)
            except FetchPending:
                held += 1
                released.set()
                wait([future for _, future in background.fetches.values()], WAIT_S)
                continue
            return held == 1 and asked == [CHAIN] and found is not None and found["commit"] == CHAIN[-1]
    return False
